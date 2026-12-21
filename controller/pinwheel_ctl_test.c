/* pinwheel_ctl_test.c - end-to-end test of controller/pinwheel_ctl.c against
 * the real kernel module, with no model and no llama.cpp.
 *
 * It builds a small synthetic "model" (a file), an expert map for it in the
 * same CSV format as experiments/page-traces/results/maps/expert_map_olmoe.csv (3
 * slices per expert), and feeds the controller a routing log in the same
 * format as llama.cpp's --log-experts, token by token, with a hot set of
 * experts that SHIFTS halfway so the controller has to follow the drift.
 *
 *   A. plain mode:  learns the hot set, respects the budget, follows the drift.
 *   B. group mode:  same, with every slice registered as a kernel group.
 *   C. group mode under a real cgroup limit: the kernel's shrinker gives
 *      pins back, the controller learns about it through PINWHEEL_RELEASED
 *      and does not re-pin those experts during its cooldown.
 *   D. plain mode under the same cgroup limit: no release at all, since plain
 *      pins are not the shrinker's to give back (the whole difference between
 *      the two sides of the comparison).
 *   E. group mode with --backoff: a release also lowers the budget.
 *   F. the same with the valve counting pages (--valve-unit pages).
 *
 * Needs a kernel with CONFIG_MEMCG for C, D and E (they are skipped otherwise).
 * Usage: pinwheel_ctl_test /path/to/pinwheel_ctl
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>

#define LAYERS 4
#define EXPERTS 16
#define SLICE_BYTES (512 * 1024)
#define TOP_K 4
#define HOT_PER_LAYER 6
#define PREFILL_TOKENS 8
#define DECODE_TOKENS 120
#define DRIFT_AT 60 /* decode token index at which the hot set moves */
#define BUDGET_MIB 40

static int failures;
#define CHECK(cond, ...) do { if (cond) { printf("  ok:   "); } else { printf("  FAIL: "); failures++; } printf(__VA_ARGS__); printf("\n"); } while (0)

static const char *DIR = "/tmp_ctl";
static char model[256], map[256], routing[256];

static void make_model_and_map(void) {
    snprintf(model, sizeof model, "%s/model.bin", DIR);
    snprintf(map, sizeof map, "%s/map.csv", DIR);
    mkdir(DIR, 0755);
    int fd = open(model, O_CREAT | O_TRUNC | O_RDWR, 0644);
    size_t total = (size_t) LAYERS * EXPERTS * 3 * SLICE_BYTES;
    if (fd < 0 || ftruncate(fd, total)) { perror("model"); exit(1); }
    /* write real bytes so every page exists in memory (a tmpfs file) */
    char *buf = malloc(1 << 20); memset(buf, 0x5A, 1 << 20);
    for (size_t o = 0; o < total; o += 1 << 20) if (write(fd, buf, (total - o) < (1 << 20) ? total - o : 1 << 20) < 0) { perror("write model"); exit(1); }
    free(buf); close(fd);
    FILE *m = fopen(map, "w");
    fprintf(m, "model,layer,expert_id,file_offset,length,tensor\n");
    const char *names[3] = { "down", "gate", "up" };
    /* three tensors, each a stack of experts, like a real MoE file: slices of one expert are NOT adjacent */
    for (int s = 0; s < 3; s++) for (int l = 0; l < LAYERS; l++) for (int e = 0; e < EXPERTS; e++) {
        unsigned long off = ((unsigned long) (s * LAYERS + l) * EXPERTS + e) * SLICE_BYTES;
        fprintf(m, "synth.gguf,%d,%d,%lu,%d,%s\n", l, e, off, SLICE_BYTES, names[s]);
    }
    fclose(m);
}

static int is_hot(int phase_b, int e) { return phase_b ? (e >= 8 && e < 8 + HOT_PER_LAYER) : (e < HOT_PER_LAYER); }

static void write_row(FILE *f, long tok, int ubatch, int layer, const int *ids, const char *phase) {
    fprintf(f, "%d,%d,%ld,%d,", 1000 + (int) tok, ubatch, tok, layer);
    for (int k = 0; k < TOP_K; k++) fprintf(f, k ? " %d" : "%d", ids[k]);
    fprintf(f, ",%s\n", phase);
}

static void pick(unsigned *seed, int phase_b, int *ids) {
    for (int k = 0; k < TOP_K; k++) {
        int e, dup;
        do {
            if (rand_r(seed) % 100 < 90) { int idx = rand_r(seed) % HOT_PER_LAYER; e = phase_b ? 8 + idx : idx; }
            else e = rand_r(seed) % EXPERTS;
            dup = 0; for (int j = 0; j < k; j++) if (ids[j] == e) dup = 1;
        } while (dup);
        ids[k] = e;
    }
}

/* Feeds the whole routing log. `on_token` is called with the decode token index before each decode token. */
static void feed(const char *path, int interval_ms, void (*on_token)(int)) {
    FILE *f = fopen(path, "w");
    setvbuf(f, NULL, _IOLBF, 0);
    fprintf(f, "timestamp_ns,ubatch,token_index,layer,expert_ids,phase\n");
    unsigned seed = 12345; int ids[TOP_K];
    for (int l = 0; l < LAYERS; l++) { pick(&seed, 0, ids); write_row(f, -1, 0, l, ids, "warmup"); }
    for (int l = 0; l < LAYERS; l++) for (int t = 0; t < PREFILL_TOKENS; t++) { pick(&seed, 0, ids); write_row(f, t, 1, l, ids, "prefill"); }
    fflush(f);
    for (int t = 0; t < DECODE_TOKENS; t++) {
        if (on_token) on_token(t);
        for (int l = 0; l < LAYERS; l++) { pick(&seed, t >= DRIFT_AT, ids); write_row(f, PREFILL_TOKENS + t, 2 + t, l, ids, "decode"); }
        fflush(f);
        usleep(interval_ms * 1000);
    }
    fclose(f);
}

/* ---- helpers to run the controller ---- */
static const char *extra_flag; /* one extra controller flag, or NULL */
static const char *valve_unit = "groups";
static pid_t start_ctl(const char *ctl, const char *mode, int budget, int cooldown, const char *tag, const char *cgroup_procs) {
    pid_t pid = fork();
    if (pid == 0) {
        if (cgroup_procs) { int cg = open(cgroup_procs, O_WRONLY); char me[32]; int n = snprintf(me, sizeof me, "%d", getpid()); if (cg < 0 || write(cg, me, n) != n) { perror("join cgroup"); _exit(9); } close(cg); }
        char b[16], c[16], st[300], ev[300], su[300], po[300];
        snprintf(b, sizeof b, "%d", budget); snprintf(c, sizeof c, "%d", cooldown);
        snprintf(st, sizeof st, "%s/%s.stats.csv", DIR, tag); snprintf(ev, sizeof ev, "%s/%s.events.csv", DIR, tag);
        snprintf(su, sizeof su, "%s/%s.summary.txt", DIR, tag); snprintf(po, sizeof po, "%s/%s.pinned.csv", DIR, tag);
        execl(ctl, ctl, "--model", model, "--map", map, "--routing", routing, "--mode", mode, "--budget-mib", b, "--cooldown", c,
              "--stats", st, "--events", ev, "--summary", su, "--pinned-out", po, "--idle-exit-s", "1", "--valve-unit", valve_unit, extra_flag, (char *) NULL);
        perror("exec controller"); _exit(9);
    }
    return pid;
}

static long summary_value(const char *tag, const char *key) {
    char path[300], line[200]; snprintf(path, sizeof path, "%s/%s.summary.txt", DIR, tag);
    FILE *f = fopen(path, "r"); if (!f) return -1;
    long v = -1; size_t kl = strlen(key);
    while (fgets(line, sizeof line, f)) if (!strncmp(line, key, kl) && line[kl] == ':') v = atol(line + kl + 1);
    fclose(f); return v;
}

/* of the experts pinned at the end, how many belong to the hot set that is active at the end */
static void final_pins(const char *tag, int *total, int *hot_b) {
    char path[300], line[200]; snprintf(path, sizeof path, "%s/%s.pinned.csv", DIR, tag);
    *total = 0; *hot_b = 0;
    FILE *f = fopen(path, "r"); if (!f) return;
    if (!fgets(line, sizeof line, f)) { fclose(f); return; }
    while (fgets(line, sizeof line, f)) { int l, e; double c; if (sscanf(line, "%d,%d,%lf", &l, &e, &c) == 3) { (*total)++; if (is_hot(1, e)) (*hot_b)++; } }
    fclose(f);
}

/* how many distinct hot-set-A experts were pinned at some time before the drift */
static int pinned_hot_a_before_drift(const char *tag) {
    char path[300], line[200]; snprintf(path, sizeof path, "%s/%s.events.csv", DIR, tag);
    FILE *f = fopen(path, "r"); if (!f) return 0;
    int seen[LAYERS][EXPERTS] = {{0}}, n = 0;
    if (!fgets(line, sizeof line, f)) { fclose(f); return 0; }
    while (fgets(line, sizeof line, f)) {
        long tok; char ev[64]; int l, e;
        if (sscanf(line, "%ld,%63[^,],%d,%d", &tok, ev, &l, &e) != 4) continue;
        if (!strcmp(ev, "pin") && tok < PREFILL_TOKENS + DRIFT_AT && is_hot(0, e) && !seen[l][e]) { seen[l][e] = 1; n++; }
    }
    fclose(f); return n;
}

/* a re-pin of an expert within `cooldown` tokens after the kernel released it is a bug */
static int cooldown_violations(const char *tag, int cooldown, int *releases) {
    char path[300], line[200]; snprintf(path, sizeof path, "%s/%s.events.csv", DIR, tag);
    FILE *f = fopen(path, "r"); *releases = 0; if (!f) return -1;
    long rel_tok[LAYERS][EXPERTS]; for (int l = 0; l < LAYERS; l++) for (int e = 0; e < EXPERTS; e++) rel_tok[l][e] = -1000000;
    int viol = 0;
    if (!fgets(line, sizeof line, f)) { fclose(f); return 0; }
    while (fgets(line, sizeof line, f)) {
        long tok; char ev[64]; int l, e;
        if (sscanf(line, "%ld,%63[^,],%d,%d", &tok, ev, &l, &e) != 4) continue;
        if (!strcmp(ev, "released")) { rel_tok[l][e] = tok; (*releases)++; }
        else if (!strcmp(ev, "pin") && tok - rel_tok[l][e] < cooldown && tok > rel_tok[l][e]) viol++;
    }
    fclose(f); return viol;
}

/* lowest value of the stats file's last column (budget_mib) */
static double lowest_budget(const char *tag) {
    char path[300], line[200]; snprintf(path, sizeof path, "%s/%s.stats.csv", DIR, tag);
    FILE *f = fopen(path, "r"); double low = 1e18;
    if (!f) return -1;
    while (fgets(line, sizeof line, f)) { char *c = strrchr(line, ','); if (c && c[1] >= '0' && c[1] <= '9') { double v = atof(c + 1); if (v < low) low = v; } }
    fclose(f); return low;
}

/* ---- kernel log, to count shrinker releases ---- */
static int kfd;
static void kmsg_mark(void) { lseek(kfd, 0, SEEK_END); }
static int kmsg_releases(void) {
    int n = 0; char rec[2048];
    for (;;) { ssize_t r = read(kfd, rec, sizeof rec - 1); if (r < 0) { if (errno == EPIPE) continue; break; } rec[r] = 0; if (strstr(rec, "released group ")) n++; }
    return n;
}

/* ---- memory pressure, started mid-feed inside the limited cgroup ----
 * The cgroup has a soft limit (memory.high) well below a hard one (memory.max).
 * A burst allocates past the soft limit, which makes the kernel reclaim
 * straight away (and call the shrinkers), but does not kill anything: with a
 * hard limit and nothing reclaimable the OOM killer picks victims at random,
 * and it picked the controller (it maps the whole model, so it looks huge)
 * about as often as the hog, which made the first version of this test flaky
 * for a reason that has nothing to do with the controller. */
#define BURST_MIB 130
static const char *hog_cgroup;
static pid_t hog_pids[8]; static int n_hogs;
static void start_hog(int tok) {
    if ((tok != 40 && tok != 80) || !hog_cgroup || n_hogs >= 8) return;
    pid_t p = fork();
    if (p == 0) {
        int cg = open(hog_cgroup, O_WRONLY); char me[32]; int n = snprintf(me, sizeof me, "%d", getpid());
        if (cg < 0 || write(cg, me, n) != n) _exit(9);
        close(cg);
        for (int i = 0; i < BURST_MIB; i++) { char *q = mmap(NULL, 1 << 20, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0); if (q == MAP_FAILED) _exit(0); memset(q, 1, 1 << 20); }
        usleep(500000); /* hold it long enough for reclaim and the shrinker to finish */
        _exit(0);
    }
    hog_pids[n_hogs++] = p;
}
static void finish_hogs(void) {
    for (int i = 0; i < n_hogs; i++) {
        for (int w = 0; w < 400; w++) { if (waitpid(hog_pids[i], NULL, WNOHANG) != 0) break; usleep(50000); }
        kill(hog_pids[i], SIGKILL); waitpid(hog_pids[i], NULL, WNOHANG);
    }
    n_hogs = 0;
}
static long cg_event(const char *key) {
    FILE *f = fopen("/sys/fs/cgroup/pw/memory.events", "r"); char l[100]; long v = -1; size_t kl = strlen(key);
    while (f && fgets(l, sizeof l, f)) if (!strncmp(l, key, kl) && l[kl] == ' ') v = atol(l + kl + 1);
    if (f) fclose(f);
    return v;
}

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: %s /path/to/pinwheel_ctl\n", argv[0]); return 2; }
    const char *ctl = argv[1];
    kfd = open("/dev/kmsg", O_RDONLY | O_NONBLOCK);
    make_model_and_map();
    snprintf(routing, sizeof routing, "%s/routing.csv", DIR);

    for (int mode = 0; mode < 2; mode++) {
        const char *name = mode ? "group" : "plain"; char tag[16]; snprintf(tag, sizeof tag, "A%d", mode);
        printf("\n== %c. %s mode, no memory pressure, hot set shifts at decode token %d ==\n", 'A' + mode, name, DRIFT_AT);
        unlink(routing);
        pid_t c = start_ctl(ctl, name, BUDGET_MIB, 16, tag, NULL);
        feed(routing, 15, NULL);
        int st = 0; waitpid(c, &st, 0);
        CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0, "controller ran and exited cleanly");
        int total, hot; final_pins(tag, &total, &hot);
        double max_mib = summary_value(tag, "max_pinned_mib");
        printf("  final pinned experts: %d, of which in the new hot set: %d, max pinned: %.1f MiB (budget %d MiB)\n", total, hot, max_mib, BUDGET_MIB);
        CHECK(total > 0, "it pinned something");
        CHECK(summary_value(tag, "max_pinned_mib") <= BUDGET_MIB, "it never went over the budget");
        CHECK(total && hot * 100 >= total * 90, "at least 90%% of what it holds at the end is in the NEW hot set (it followed the drift)");
        int a = pinned_hot_a_before_drift(tag);
        CHECK(a >= LAYERS * HOT_PER_LAYER * 3 / 4, "before the drift it had pinned at least 75%% of the original hot set (%d of %d)", a, LAYERS * HOT_PER_LAYER);
        CHECK(summary_value(tag, "pin_failures") == 0, "no pin failed");
        CHECK(summary_value(tag, "released_by_kernel") == 0, "nothing released by the kernel (no pressure)");
    }

    /* C, D and E need a cgroup with a limit */
    int have_cg = access("/sys/fs/cgroup/pw/cgroup.procs", W_OK) == 0;
    if (!have_cg) { printf("\n(no /sys/fs/cgroup/pw, skipping the cgroup pressure tests C, D and E)\n"); }
    else {
        hog_cgroup = "/sys/fs/cgroup/pw/cgroup.procs";
        for (int run = 0; run < 4; run++) {
            int mode = run != 1, bo = run >= 2;
            const char *name = mode ? "group" : "plain"; char tag[16]; snprintf(tag, sizeof tag, "P%d", run);
            extra_flag = bo ? "--backoff" : NULL;
            valve_unit = run == 3 ? "pages" : "groups";
            printf("\n== %c. %s mode%s under a cgroup memory limit, memory bursts at decode tokens 40 and 80 ==\n", "CDEF"[run], name, run == 3 ? " with --backoff, valve counting pages" : bo ? " with --backoff" : "");
            unlink(routing);
            kmsg_mark();
            pid_t c = start_ctl(ctl, name, BUDGET_MIB, 16, tag, "/sys/fs/cgroup/pw/cgroup.procs");
            long oom_before = cg_event("oom_kill");
            feed(routing, 40, start_hog);
            finish_hogs();
            int st = 0; waitpid(c, &st, 0);
            if (getenv("CTL_TEST_DEBUG")) {
                const char *files[] = { "/sys/fs/cgroup/pw/memory.stat", "/sys/fs/cgroup/pw/memory.events", "/sys/fs/cgroup/pw/memory.current" };
                for (int fi = 0; fi < 3; fi++) {
                    FILE *mf = fopen(files[fi], "r"); char l2[200]; if (!mf) continue;
                    while (fgets(l2, sizeof l2, mf)) if (fi != 0 || !strncmp(l2, "anon ", 5) || !strncmp(l2, "file ", 5) || !strncmp(l2, "shmem ", 6) || !strncmp(l2, "kernel ", 7) || !strncmp(l2, "slab ", 5)) printf("    cg: %s", l2);
                    fclose(mf);
                }
            }
            CHECK(cg_event("oom_kill") == oom_before, "pressure was applied without any OOM kill (memory.high, not memory.max)");
            CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0, "controller survived and exited cleanly (status %d)", WIFSIGNALED(st) ? -WTERMSIG(st) : WEXITSTATUS(st));
            int kern = kmsg_releases(); long rel = summary_value(tag, "released_by_kernel");
            printf("  kernel released %d group(s), controller saw %ld expert release(s)\n", kern, rel);
            if (mode) {
                CHECK(kern > 0, "the shrinker gave pins back under cgroup pressure");
                CHECK(rel > 0, "the controller learned about it through PINWHEEL_RELEASED");
                int releases; int viol = cooldown_violations(tag, 16, &releases);
                CHECK(viol == 0, "no expert was re-pinned inside its 16-token cooldown (%d violations over %d releases)", viol, releases);
                double low = lowest_budget(tag);
                if (bo) CHECK(low >= 0 && low < BUDGET_MIB && summary_value(tag, "max_pinned_mib") <= BUDGET_MIB, "a release lowered the budget (down to %.1f of %d MiB) and it was never exceeded", low, BUDGET_MIB);
                else CHECK(low == BUDGET_MIB, "without --backoff the budget stays at %d MiB", BUDGET_MIB);
            } else {
                CHECK(kern == 0, "plain pins were never touched by the shrinker (0 releases, valve is group-bound only)");
            }
        }
    }
    printf("\n%s (%d failure%s)\n", failures ? "SOME TESTS FAILED" : "ALL PASSED", failures, failures == 1 ? "" : "s");
    return failures != 0;
}
