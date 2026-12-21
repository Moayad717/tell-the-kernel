/* pinwheel_ctl.c - the userspace controller for .
 *
 * Follows a running MoE model's routing log (llama.cpp --log-experts, the
 * controller/expert-log.patch format), keeps a live probability per expert
 * (decayed count of use), and pins the most likely experts into memory up to
 * a budget, through /dev/pinwheel-pin.
 *
 * Two modes, the two sides of the comparison (experiments/hardware-evaluation/plans/olmoe-arms.md):
 *   --mode plain  Plain pins. The kernel never takes them back.
 *   --mode group  Each expert slice is a registered group, its probability is
 *                 written into the shared probability channel every token, and
 *                 its pins are group-bound, so the kernel's memory-pressure
 *                 shrinker may give the least likely ones back. The controller
 *                 learns about every such release through PINWHEEL_RELEASED and
 *                 does not re-pin that expert for --cooldown tokens, otherwise
 *                 it would fight the shrinker (a re-pin of an evicted expert
 *                 reads it from disk again).
 * The pinning policy is identical in both modes. Only the valve differs.
 *
 * --backoff (group mode only, off by default) additionally lets a release
 * shrink the budget: the budget drops to what is still pinned, then grows
 * back by --regrow-mib per token that has no release, up to --budget-mib.
 * Without it a released expert is simply replaced by the next most likely
 * one, so the pinned total stays the same and the kernel's request for memory
 * is undone a token later (predicted by simulator/arms_olmoe.py before it was
 * added). This is a separate arm, not a change to the plain/group pair.
 *
 * --valve-unit pages (group mode only, default groups) asks the module to
 * count what it holds in pages, so the kernel asks for some back on every
 * reclaim pass and not only when reclaim stalls (measured with
 * controller/valve_pressure_test.c, see research-log.md). The setting is
 * device-wide and is set, either way, at every start in group mode.
 *
 * An expert is three slices (down, gate, up) at three different file
 * offsets, so each slice is its own kernel group, registered consecutively
 * with the same probability so they tend to be given back together, and the
 * controller finishes the job itself when it sees any slice released.
 *
 * The controller pins through its OWN read-only shared mapping of the model
 * file. That pins the same page-cache pages llama.cpp's mapping uses. It must
 * run inside the model's cgroup: pinning a page that is not resident reads it
 * in, and that read is charged to the cgroup of whoever faults it.
 *
 * The per-file pin cap in the module (256 MiB) is smaller than the budgets
 * used here, so pins are spread over several open files, each kept under the
 * cap. The module's device-wide cap (1 GiB) still bounds the total.
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdatomic.h>
#include <signal.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <ctype.h>
#include <time.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/ioctl.h>

/* ---- the module's wire format (must match controller/rust_pinwheel_pin.rs) ---- */
struct pin_range { uint64_t uaddr, len; };
struct group_range { uint64_t group_id, uaddr, len; };
#define MAX_GROUPS 4096
struct released_map { uint64_t bits[MAX_GROUPS / 64]; };
#define PINWHEEL_PIN _IOW('P', 1, struct pin_range)
#define PINWHEEL_UNPIN _IOW('P', 2, struct pin_range)
#define PINWHEEL_REGISTER_GROUP _IOW('P', 3, struct group_range)
#define PINWHEEL_UNREGISTER_GROUP _IOW('P', 4, struct group_range)
#define PINWHEEL_RELEASED _IOR('P', 5, struct released_map)
#define PINWHEEL_VALVE _IOW('P', 6, uint64_t)
#define PROB_SHIFT 48
#define CHANNEL_BYTES (8 * 4096)
#define KERNEL_FILE_CAP_PAGES 65536 /* the module's per-file cap, 256 MiB */
#define FD_CAP_PAGES (KERNEL_FILE_CAP_PAGES - 4096) /* keep 16 MiB of headroom per file */
#define MAX_FDS 16
#define SLICES 3

struct expert {
    int layer, eid;
    uint64_t off[SLICES], len[SLICES];
    int nsl;
    long slot[SLICES];
    uint64_t bytes, pages;
    double count;
    int pinned;
    int fdi;
    long cooldown_until; /* decode token index before which it is not re-pinned */
};

struct pfd { int fd; uint64_t pages; };

/* ---- settings ---- */
static const char *dev_path = "/dev/pinwheel-pin";
static const char *model_path, *map_path, *routing_path, *stats_path, *events_path, *summary_path, *pinned_out_path;
static int group_mode, backoff;
static uint64_t valve_pages; /* 0: the shrinker counts groups, 1: pages */
static double regrow_mib = 4, min_budget_mib = 0;
static double budget_mib = 465, decay = 0.9, margin = 0.5, min_count = 0.5;
static long cooldown = 16, max_swaps = 16, idle_exit_s = 0;

/* ---- state ---- */
static struct expert *ex; static int n_ex, estride, max_layer;
static struct pfd pfds[MAX_FDS]; static int n_fds;
static long *slot2expert; /* slot -> expert index, -1 if none */
static unsigned char *model_base;
static _Atomic uint64_t *chan;
static uint64_t pinned_bytes, budget_bytes;
static uint64_t budget_now; /* equals budget_bytes unless --backoff */
static long cur_token = -1;
static FILE *stats_f, *events_f;
static volatile sig_atomic_t stop_flag;

/* per-token and total counters */
static long t_pins, t_unpins, t_rel; static double t_pin_ms;
static long tot_pins, tot_unpins, tot_rel, tot_pin_fail, tot_tokens, tot_rebalances;
static double tot_pin_ms, max_pinned_mib;

static void on_signal(int s) { (void) s; stop_flag = 1; }
static double now_ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }
static void event(const char *what, struct expert *e) {
    if (events_f) fprintf(events_f, "%ld,%s,%d,%d,%.3f\n", cur_token, what, e->layer, e->eid, e->count);
}
static void die(const char *m) { perror(m); exit(1); }

static uint64_t pages_of(uint64_t off, uint64_t len) { return ((off + len + 4095) >> 12) - (off >> 12); }

static int open_pfd(void) {
    if (n_fds >= MAX_FDS) return -1;
    int fd = open(dev_path, O_RDWR);
    if (fd < 0) { perror("open device"); return -1; }
    pfds[n_fds].fd = fd; pfds[n_fds].pages = 0;
    return n_fds++;
}

static int pick_fd(uint64_t need_pages) {
    for (int i = 0; i < n_fds; i++) if (pfds[i].pages + need_pages <= FD_CAP_PAGES) return i;
    return open_pfd();
}

/* ---- map loading ---- */
static void load_map(void) {
    FILE *f = fopen(map_path, "r");
    if (!f) die("open map");
    char line[512];
    int cap = 0;
    struct row { int layer, eid; uint64_t off, len; } *rows = NULL; int nrows = 0;
    int max_eid = 0; max_layer = 0;
    if (!fgets(line, sizeof line, f)) die("empty map");
    while (fgets(line, sizeof line, f)) {
        char model[256], tensor[64]; int layer, eid; unsigned long long off, len;
        if (sscanf(line, "%255[^,],%d,%d,%llu,%llu,%63s", model, &layer, &eid, &off, &len, tensor) != 6) continue;
        if (nrows == cap) { cap = cap ? cap * 2 : 4096; rows = realloc(rows, cap * sizeof *rows); }
        rows[nrows++] = (struct row){ layer, eid, off, len };
        if (eid > max_eid) max_eid = eid;
        if (layer > max_layer) max_layer = layer;
    }
    fclose(f);
    estride = max_eid + 1;
    n_ex = (max_layer + 1) * estride;
    ex = calloc(n_ex, sizeof *ex);
    for (int i = 0; i < n_ex; i++) { ex[i].layer = i / estride; ex[i].eid = i % estride; ex[i].fdi = -1; for (int s = 0; s < SLICES; s++) ex[i].slot[s] = -1; }
    for (int i = 0; i < nrows; i++) {
        struct expert *e = &ex[rows[i].layer * estride + rows[i].eid];
        if (e->nsl >= SLICES) { fprintf(stderr, "map has more than %d slices for layer %d expert %d\n", SLICES, e->layer, e->eid); exit(1); }
        e->off[e->nsl] = rows[i].off; e->len[e->nsl] = rows[i].len; e->nsl++;
        e->bytes += rows[i].len; e->pages += pages_of(rows[i].off, rows[i].len);
    }
    free(rows);
}

/* ---- pin primitives ---- */
static int do_pin(int fd, uint64_t off, uint64_t len) {
    struct pin_range r = { (uint64_t) (uintptr_t) (model_base + off), len };
    return ioctl(fd, PINWHEEL_PIN, &r) < 0 ? -errno : 0;
}
static int do_unpin(int fd, uint64_t off, uint64_t len) {
    struct pin_range r = { (uint64_t) (uintptr_t) (model_base + off), len };
    return ioctl(fd, PINWHEEL_UNPIN, &r) < 0 ? -errno : 0;
}

static int pin_expert(struct expert *e) {
    if (e->nsl == 0) return -ENOENT;
    int fi = pick_fd(e->pages);
    if (fi < 0) return -EMFILE;
    double t0 = now_ms();
    int done = 0, rc = 0;
    for (; done < e->nsl; done++) {
        rc = do_pin(pfds[fi].fd, e->off[done], e->len[done]);
        if (rc) break;
    }
    if (rc) {
        for (int s = 0; s < done; s++) do_unpin(pfds[fi].fd, e->off[s], e->len[s]);
        tot_pin_fail++;
        return rc;
    }
    double dt = now_ms() - t0;
    t_pin_ms += dt; tot_pin_ms += dt;
    e->pinned = 1; e->fdi = fi; pfds[fi].pages += e->pages;
    pinned_bytes += e->bytes; t_pins++; tot_pins++;
    event("pin", e);
    return 0;
}

static void unpin_expert(struct expert *e, const char *why) {
    if (!e->pinned) return;
    for (int s = 0; s < e->nsl; s++) do_unpin(pfds[e->fdi].fd, e->off[s], e->len[s]); /* ENOENT after a kernel release is fine */
    pfds[e->fdi].pages -= e->pages;
    pinned_bytes -= e->bytes; e->pinned = 0; e->fdi = -1;
    t_unpins++; tot_unpins++;
    event(why, e);
}

/* ---- the policy ---- */
static int cmp_idx(const void *a, const void *b) {
    double ca = ex[*(const int *) a].count, cb = ex[*(const int *) b].count;
    return (ca < cb) - (ca > cb); /* descending */
}

static void write_probabilities(void) {
    if (!group_mode) return;
    double cap = 1.0 / (1.0 - decay);
    for (int i = 0; i < n_ex; i++) {
        struct expert *e = &ex[i];
        uint64_t p = 0;
        if (e->count > 0) { double x = e->count / cap; if (x > 1) x = 1; p = (uint64_t) (x * 65535.0); if (p == 0) p = 1; }
        for (int s = 0; s < e->nsl; s++) if (e->slot[s] >= 0) atomic_store_explicit(&chan[e->slot[s]], p << PROB_SHIFT, memory_order_relaxed);
    }
}

static void collect_released(void) {
    if (!group_mode) return;
    for (int fi = 0; fi < n_fds; fi++) {
        struct released_map m;
        long n = ioctl(pfds[fi].fd, PINWHEEL_RELEASED, &m);
        if (n <= 0) continue;
        for (int w = 0; w < MAX_GROUPS / 64; w++) {
            uint64_t bits = m.bits[w];
            while (bits) {
                int b = __builtin_ctzll(bits); bits &= bits - 1;
                long ei = slot2expert[w * 64 + b];
                if (ei < 0) continue;
                struct expert *e = &ex[ei];
                if (!e->pinned) continue;
                /* the kernel gave one slice back: give the rest back too, partial protection is no use */
                event("released", e);
                unpin_expert(e, "unpin_after_release");
                e->cooldown_until = cur_token + cooldown;
                t_rel++; tot_rel++;
            }
        }
    }
}

static void rebalance(void) {
    tot_rebalances++;
    int *idx = malloc(n_ex * sizeof *idx); int n = 0;
    for (int i = 0; i < n_ex; i++) if (ex[i].count >= min_count && ex[i].nsl) idx[n++] = i;
    qsort(idx, n, sizeof *idx, cmp_idx);
    long swaps = 0;
    for (int k = 0; k < n && swaps < max_swaps; k++) {
        struct expert *e = &ex[idx[k]];
        if (e->pinned || e->cooldown_until > cur_token) continue;
        if (pinned_bytes + e->bytes > budget_now) {
            struct expert *w = NULL; /* weakest pinned expert */
            for (int i = 0; i < n_ex; i++) if (ex[i].pinned && (!w || ex[i].count < w->count)) w = &ex[i];
            if (!w || e->count <= w->count + margin) break; /* sorted: nobody further down beats the weakest either */
            unpin_expert(w, "unpin_swap");
            if (pinned_bytes + e->bytes > budget_now) continue;
        }
        if (pin_expert(e) == 0) swaps++;
        else e->cooldown_until = cur_token + cooldown; /* do not hammer a range that failed */
    }
    free(idx);
}

/* AIMD-like: give up exactly what the kernel took, win it back slowly */
static void adjust_budget(void) {
    if (!backoff) return;
    if (t_rel > 0) {
        uint64_t floor = (uint64_t) (min_budget_mib * 1048576.0);
        uint64_t left = pinned_bytes > floor ? pinned_bytes : floor;
        if (left < budget_now) budget_now = left;
    } else {
        budget_now += (uint64_t) (regrow_mib * 1048576.0);
        if (budget_now > budget_bytes) budget_now = budget_bytes;
    }
}

static void end_of_token(void) {
    collect_released();
    adjust_budget();
    write_probabilities();
    rebalance();
    double mib = pinned_bytes / 1048576.0;
    if (mib > max_pinned_mib) max_pinned_mib = mib;
    int np = 0; for (int i = 0; i < n_ex; i++) np += ex[i].pinned;
    if (stats_f) { fprintf(stats_f, "%ld,%d,%.1f,%ld,%ld,%ld,%.2f,%.1f\n", cur_token, np, mib, t_pins, t_unpins, t_rel, t_pin_ms, budget_now / 1048576.0); fflush(stats_f); }
    t_pins = t_unpins = t_rel = 0; t_pin_ms = 0;
    tot_tokens++;
}

/* ---- routing log ---- */
static int started_decode;
static void clamp_counts(void) { double cap = 1.0 / (1.0 - decay); for (int i = 0; i < n_ex; i++) if (ex[i].count > cap) ex[i].count = cap; }

static void handle_row(long tok, int layer, char *ids, const char *phase) {
    if (!strcmp(phase, "warmup") || tok < 0) return;
    if (layer < 0 || layer > max_layer) return;
    if (!strcmp(phase, "decode")) {
        if (!started_decode) { started_decode = 1; clamp_counts(); cur_token = tok; end_of_token(); }
        if (tok != cur_token) {
            end_of_token(); /* the token that just finished */
            cur_token = tok;
            for (int i = 0; i < n_ex; i++) ex[i].count *= decay;
        }
    }
    for (char *p = ids; *p;) {
        char *end; long id = strtol(p, &end, 10);
        if (end == p) break;
        if (id >= 0 && id < estride) ex[layer * estride + id].count += 1.0;
        p = end;
    }
}

static void handle_line(char *line) {
    /* timestamp_ns,ubatch,token_index,layer,expert_ids,phase */
    char *f[6]; int nf = 0; char *p = line;
    f[nf++] = p;
    while (*p && nf < 6) { if (*p == ',') { *p = 0; f[nf++] = p + 1; } p++; }
    if (nf < 6) return;
    char *nl = strpbrk(f[5], "\r\n"); if (nl) *nl = 0;
    if (!isdigit((unsigned char) f[0][0])) return; /* header */
    handle_row(strtol(f[2], NULL, 10), (int) strtol(f[3], NULL, 10), f[4], f[5]);
}

static void usage(void) {
    fprintf(stderr,
        "usage: pinwheel_ctl --model FILE --map expert_map.csv --routing experts.csv --mode plain|group\n"
        "         --budget-mib N [--backoff] [--valve-unit groups|pages] [--regrow-mib 4] [--min-budget-mib 0] [--decay 0.9] [--margin 0.5] [--min-count 0.5] [--cooldown 16]\n"
        "         [--max-swaps 16] [--pinned-out FILE] [--stats FILE] [--events FILE] [--summary FILE] [--idle-exit-s S] [--dev PATH]\n");
    exit(2);
}

int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i]; const char *v = i + 1 < argc ? argv[i + 1] : NULL;
        #define OPT(name, field, conv) if (!strcmp(a, name)) { if (!v) usage(); field = conv; i++; continue; }
        OPT("--model", model_path, v) OPT("--map", map_path, v) OPT("--routing", routing_path, v)
        OPT("--pinned-out", pinned_out_path, v) OPT("--stats", stats_path, v) OPT("--events", events_path, v) OPT("--summary", summary_path, v) OPT("--dev", dev_path, v)
        OPT("--budget-mib", budget_mib, atof(v)) OPT("--decay", decay, atof(v)) OPT("--margin", margin, atof(v))
        OPT("--min-count", min_count, atof(v)) OPT("--cooldown", cooldown, atol(v)) OPT("--max-swaps", max_swaps, atol(v))
        OPT("--idle-exit-s", idle_exit_s, atol(v))
        OPT("--regrow-mib", regrow_mib, atof(v)) OPT("--min-budget-mib", min_budget_mib, atof(v))
        if (!strcmp(a, "--backoff")) { backoff = 1; continue; }
        if (!strcmp(a, "--valve-unit") && v) { valve_pages = !strcmp(v, "pages"); if (!valve_pages && strcmp(v, "groups")) usage(); i++; continue; }
        if (!strcmp(a, "--mode") && v) { group_mode = !strcmp(v, "group"); if (strcmp(v, "group") && strcmp(v, "plain")) usage(); i++; continue; }
        usage();
    }
    if (!model_path || !map_path || !routing_path || decay <= 0 || decay >= 1) usage();
    if (backoff && !group_mode) { fprintf(stderr, "--backoff needs --mode group: plain pins are never released\n"); return 2; }
    if (valve_pages && !group_mode) { fprintf(stderr, "--valve-unit pages needs --mode group\n"); return 2; }
    budget_now = budget_bytes = (uint64_t) (budget_mib * 1048576.0);

    struct sigaction sa = { .sa_handler = on_signal }; sigaction(SIGTERM, &sa, NULL); sigaction(SIGINT, &sa, NULL);

    load_map();
    int mfd = open(model_path, O_RDONLY); if (mfd < 0) die("open model");
    struct stat st; if (fstat(mfd, &st)) die("fstat");
    model_base = mmap(NULL, st.st_size, PROT_READ, MAP_SHARED, mfd, 0);
    if (model_base == MAP_FAILED) die("mmap model");
    for (int i = 0; i < n_ex; i++) for (int s = 0; s < ex[i].nsl; s++)
        if (ex[i].off[s] + ex[i].len[s] > (uint64_t) st.st_size) { fprintf(stderr, "map range past end of model file\n"); return 1; }

    if (open_pfd() < 0) return 1;
    slot2expert = malloc(MAX_GROUPS * sizeof *slot2expert);
    for (int i = 0; i < MAX_GROUPS; i++) slot2expert[i] = -1;
    int n_groups = 0;
    if (group_mode) {
        if (ioctl(pfds[0].fd, PINWHEEL_VALVE, &valve_pages)) die("set valve unit");
        chan = mmap(NULL, CHANNEL_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, pfds[0].fd, 0);
        if (chan == MAP_FAILED) die("mmap probability channel");
        for (int i = 0; i < n_ex; i++) for (int s = 0; s < ex[i].nsl; s++) {
            struct group_range g = { (uint64_t) i * 4 + s, (uint64_t) (uintptr_t) (model_base + ex[i].off[s]), ex[i].len[s] };
            long slot = ioctl(pfds[0].fd, PINWHEEL_REGISTER_GROUP, &g);
            if (slot < 0) { fprintf(stderr, "register group failed for layer %d expert %d: %s\n", ex[i].layer, ex[i].eid, strerror(errno)); return 1; }
            ex[i].slot[s] = slot; slot2expert[slot] = i; n_groups++;
            atomic_store_explicit(&chan[slot], 0, memory_order_relaxed);
        }
    }
    if (stats_path) { stats_f = fopen(stats_path, "w"); if (stats_f) fprintf(stats_f, "token,pinned_experts,pinned_mib,pins,unpins,released,pin_ms,budget_mib\n"); }
    if (events_path) { events_f = fopen(events_path, "w"); if (events_f) fprintf(events_f, "token,event,layer,expert,count\n"); }
    fprintf(stderr, "pinwheel_ctl: mode=%s budget=%.0f MiB experts=%d groups=%d decay=%.2f cooldown=%ld backoff=%d valve=%s\n",
            group_mode ? "group" : "plain", budget_mib, n_ex, n_groups, decay, cooldown, backoff, valve_pages ? "pages" : "groups");

    int rfd = -1;
    for (int w = 0; w < 600 && !stop_flag; w++) { rfd = open(routing_path, O_RDONLY); if (rfd >= 0) break; usleep(100000); }
    if (rfd < 0) { fprintf(stderr, "routing log never appeared\n"); return 1; }

    char buf[65536 + 1]; size_t have = 0; double last_data = now_ms();
    while (!stop_flag) {
        ssize_t n = read(rfd, buf + have, sizeof buf - 1 - have);
        if (n > 0) {
            have += n; buf[have] = 0; last_data = now_ms();
            char *s = buf, *nlp;
            while ((nlp = memchr(s, '\n', buf + have - s))) { *nlp = 0; handle_line(s); s = nlp + 1; }
            have = buf + have - s; memmove(buf, s, have);
            if (have > sizeof buf - 2) have = 0; /* absurdly long line, drop it */
        } else {
            if (idle_exit_s > 0 && started_decode && now_ms() - last_data > idle_exit_s * 1000.0) break;
            usleep(2000);
        }
    }

    if (pinned_out_path) {
        FILE *po = fopen(pinned_out_path, "w");
        if (po) { fprintf(po, "layer,expert,count\n"); for (int i = 0; i < n_ex; i++) if (ex[i].pinned) fprintf(po, "%d,%d,%.3f\n", ex[i].layer, ex[i].eid, ex[i].count); fclose(po); }
    }
    /* leave the device clean: release pins (closing the files would too) and unregister every group */
    for (int i = 0; i < n_ex; i++) unpin_expert(&ex[i], "unpin_exit");
    if (group_mode) for (int i = 0; i < n_ex; i++) for (int s = 0; s < ex[i].nsl; s++) {
        struct group_range g = { (uint64_t) i * 4 + s, 0, 0 };
        ioctl(pfds[0].fd, PINWHEEL_UNREGISTER_GROUP, &g);
    }
    FILE *sm = summary_path ? fopen(summary_path, "w") : NULL;
    for (int pass = 0; pass < 2; pass++) {
        FILE *o = pass ? sm : stderr; if (!o) continue;
        fprintf(o, "valve_unit: %s\nbackoff: %d\n", valve_pages ? "pages" : "groups", backoff);
        fprintf(o, "mode: %s\nbudget_mib: %.0f\ntokens: %ld\nrebalances: %ld\npins: %ld\nunpins: %ld\nreleased_by_kernel: %ld\npin_failures: %ld\n"
                   "pin_time_ms_total: %.1f\nmax_pinned_mib: %.1f\nfiles_used: %d\n",
                group_mode ? "group" : "plain", budget_mib, tot_tokens, tot_rebalances, tot_pins, tot_unpins, tot_rel, tot_pin_fail, tot_pin_ms, max_pinned_mib, n_fds);
        if (o == sm) fclose(sm);
    }
    return 0;
}
