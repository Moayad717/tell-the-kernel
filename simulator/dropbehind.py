"""Drop behind and fetch ahead, replayed on the trace study order of use (candidate fix for the simple-fixes study).

The model reads its weights in the same loop every token. When the cache is full this policy
drops the pages it has just finished with (the most recently used ones, which the loop needs
again last) in batches of B MiB, and fetches the next A MiB of the loop before the model gets
there. Reads per token are compared with real Linux, LRU and the optimal policy at the cache
size of each trace. A time estimate uses the trace study speed fit (time = compute + b x MiB read):
without fetch ahead the reads stall the model, with fetch ahead they overlap the compute, so the
token takes max(compute, b x MiB read) at best.

Writes results/simulator/dropbehind_<model>.csv and results/simulator/dropbehind_<model>.png.

Run
  python simulator/dropbehind.py --model tinyllama --cache-mib 522.7 407.2 279.5 --label 577 450 322 --real-read 355 442 601 --compute-s 0.1215 --ms-per-mib 0.684
"""

import argparse
import csv
import os
import sys
from collections import OrderedDict

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import replay as rp  # noqa: E402

INK, MUTED, GRID, BLUE, ORANGE, GREEN = '#1f1f1e', '#6b6a64', '#e6e5df', '#2a78d6', '#eb6834', '#3a9e5c'
plt.rcParams.update({'font.size': 8, 'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.edgecolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED})


class DropBehind:
    """Pages finished most recently leave first, B pages at a time, and the next A pages of the
    loop are fetched before they are used. Pages fetched ahead are never dropped before use."""

    def __init__(self, cap, n_pages, stream, ahead=0, batch=1):
        self.cap, self.stream, self.ahead, self.batch = cap, stream, ahead, max(1, batch)
        self.pos = {p: i for i, p in enumerate(stream)}
        self.used = OrderedDict()                       # resident pages by last use
        self.waiting = set()                            # fetched ahead, not used yet
        self.reads = 0
        self.read_log = set()
        self.clock, self.last_use, self.ages = 0, [0] * n_pages, []

    def _fetch(self, p):
        if p in self.used or p in self.waiting:
            return
        if len(self.used) + len(self.waiting) >= self.cap:
            for _ in range(min(self.batch, len(self.used))):
                v, _ = self.used.popitem(last=True)
                self.ages.append(self.clock - self.last_use[v])
        self.waiting.add(p)
        self.reads += 1
        self.read_log.add(p)

    def access(self, p):
        self.clock += 1
        i, n = self.pos[p], len(self.stream)
        for k in range(self.ahead + 1):
            self._fetch(self.stream[(i + k) % n])
        self.waiting.discard(p)
        self.used[p] = True
        self.used.move_to_end(p)
        self.last_use[p] = self.clock

    def resident(self):
        return set(self.used) | self.waiting


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model', default='tinyllama')
    ap.add_argument('--results', default=os.path.join('experiments', 'page-traces', 'results'))
    ap.add_argument('--cache-mib', type=float, nargs='+', required=True)
    ap.add_argument('--label', nargs='+', required=True)
    ap.add_argument('--real-read', type=float, nargs='+', required=True, help='real read per token, MiB, per cache')
    ap.add_argument('--compute-s', type=float, required=True, help='compute time per token from speed_startup.csv')
    ap.add_argument('--ms-per-mib', type=float, required=True, help='time per MiB read from speed_startup.csv')
    ap.add_argument('--page-kib', type=int, default=64)
    ap.add_argument('--ahead-mib', type=float, nargs='+', default=[1, 8, 32])
    ap.add_argument('--batch-mib', type=float, nargs='+', default=[0.0625, 1, 8, 32])
    ap.add_argument('--tokens', type=int, default=12)
    ap.add_argument('--steady-from', type=int, default=4)
    a = ap.parse_args()
    path = rp.pagetrace.result_path(a.results, f'tensor_map_{a.model}.csv')
    model_file = next(csv.DictReader(open(path, encoding='utf-8')))['model']
    tmap = rp.pagetrace.load_tensor_map(a.results, model_file)
    pm = a.page_kib / 1024
    n_pages = -(-int(tmap['end'].max()) // (a.page_kib * 1024))
    stream = rp.build_stream(tmap, a.page_kib, 6)
    c, b = a.compute_s, a.ms_per_mib / 1000
    stall = lambda mib: c + b * mib
    overlap = lambda mib: max(c, b * mib)
    rows = []

    def add(lab, cmib, policy, ahead, batch, read):
        rows.append({'run': lab, 'cache_mib': cmib, 'policy': policy, 'ahead_mib': ahead, 'batch_mib': batch,
                     'read_mib_per_token': round(read, 1),
                     'est_tok_s': round(1 / (overlap(read) if ahead else stall(read)), 2)})
        print(f'{lab:>6} {policy:<12} ahead {ahead:>5} batch {batch:>7}  read {read:7.1f} MiB  '
              f'{rows[-1]["est_tok_s"]:5.2f} tok/s', flush=True)

    for lab, cmib, real in zip(a.label, a.cache_mib, a.real_read):
        cap = int(cmib / pm)
        add(lab, cmib, 'real_linux', 0, 0, real)
        for name, m in (('lru', rp.LRU(cap, n_pages)), ('opt', rp.OPT(cap, n_pages))):
            add(lab, cmib, name, 0, 0, rp.run(m, stream, n_pages, a.tokens, a.steady_from)[0] * pm)
        for bm in a.batch_mib:
            m = DropBehind(cap, n_pages, stream, 0, int(bm / pm))
            add(lab, cmib, 'dropbehind', 0, bm, rp.run(m, stream, n_pages, a.tokens, a.steady_from)[0] * pm)
        for am in a.ahead_mib:
            m = DropBehind(cap, n_pages, stream, int(am / pm), int(1 / pm))
            add(lab, cmib, 'dropbehind', am, 1, rp.run(m, stream, n_pages, a.tokens, a.steady_from)[0] * pm)
    out = rp.pagetrace.result_path(a.results, f'dropbehind_{a.model}.csv')
    with open(out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    # left: read per token, right: estimated tokens per second, one group per cache size
    pick = lambda lab, pol, ah=0, bt=0: next(r for r in rows if r['run'] == lab and r['policy'] == pol
                                             and r['ahead_mib'] == ah and r['batch_mib'] == bt)
    ah = 8 if 8 in a.ahead_mib else a.ahead_mib[0]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.2, 3.2), dpi=200)
    x = range(len(a.label))
    w = 0.26
    real = [pick(l, 'real_linux')['read_mib_per_token'] for l in a.label]
    fix = [pick(l, 'dropbehind', 0, 1)['read_mib_per_token'] for l in a.label]
    opt = [pick(l, 'opt')['read_mib_per_token'] for l in a.label]
    ax1.bar([i - w / 2 for i in x], real, w, color=INK, label='Linux today')
    ax1.bar([i + w / 2 for i in x], fix, w, color=BLUE, label='drop behind')
    for i, o in zip(x, opt):
        ax1.hlines(o, i - w * 1.1, i + w * 1.1, color=GREEN, ls='--', lw=1.2, label='best possible' if i == 0 else None)
    for i, r, f in zip(x, real, fix):
        ax1.text(i - w / 2, r, f'{r:.0f}', ha='center', va='bottom', fontsize=6.5, color=INK)
        ax1.text(i + w / 2, f, f'{f:.0f}', ha='center', va='bottom', fontsize=6.5, color=BLUE)
    ax1.set_ylabel('Read per token (MiB)')
    ax1.set_title('Reading from disk, lower is better', fontsize=8, color=INK)
    t_real = [pick(l, 'real_linux')['est_tok_s'] for l in a.label]
    t_fix = [pick(l, 'dropbehind', 0, 1)['est_tok_s'] for l in a.label]
    t_pre = [pick(l, 'dropbehind', ah, 1)['est_tok_s'] for l in a.label]
    for k, (vals, col, lab) in enumerate(((t_real, INK, 'Linux today'), (t_fix, BLUE, 'drop behind'),
                                          (t_pre, ORANGE, f'drop behind + fetch {ah:g} MiB ahead'))):
        xs = [i + (k - 1) * w for i in x]
        ax2.bar(xs, vals, w, color=col, label=lab)
        for xi, v in zip(xs, vals):
            ax2.text(xi, v, f'{v:.1f}', ha='center', va='bottom', fontsize=6.5, color=col)
    ax2.set_ylabel('Estimated tokens per second')
    ax2.set_title('Speed estimate, higher is better', fontsize=8, color=INK)
    for ax in (ax1, ax2):
        ax.set_xticks(list(x))
        ax.set_xticklabels([f'{l} MiB cap' for l in a.label])
        ax.grid(True, axis='y', color=GRID, lw=0.6)
        ax.set_axisbelow(True)
        ax.set_ylim(0, ax.get_ylim()[1] * 1.08)
        ax.set_xlim(-0.7, len(a.label) - 0.3)
        ax.legend(frameon=False, fontsize=6, loc='upper center', bbox_to_anchor=(0.5, -0.14), ncol=3)
    fig.tight_layout()
    fig.savefig(rp.pagetrace.result_path(a.results, f'dropbehind_{a.model}.png'))
    plt.close(fig)
    print(f'wrote {out}')


if __name__ == '__main__':
    main()
