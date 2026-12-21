"""Predicted best pin size K for each run.

K MiB are pinned in order of use (the start of each token's loop). The rest of the cache is left
to Linux, played by the models calibrated in the trace study: plain LRU and the two-list model (lanes)
fitted to the traces. For each cap the script sweeps K, replays the decode loop and predicts read
per token and speed (the trace study fit, time = compute + b x MiB read). The best K is the one with the
lowest predicted read. measures the same K values, so predicted and measured can be compared.

Writes experiments/simple-fixes/results/simulator/bestk_<model>.csv and bestk_<model>.png.

Run
  python simulator/bestk.py --model tinyllama --cache-mib 522.7 407.2 --label 577 450 --real-read 355 448 --compute-s 0.1215 --ms-per-mib 0.684 --lanes q=0.65,share=0.3
"""

import argparse
import csv
import os
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import replay as rp  # noqa: E402

INK, MUTED, GRID, BLUE, ORANGE, GREEN = '#1f1f1e', '#6b6a64', '#e6e5df', '#2a78d6', '#eb6834', '#3a9e5c'
plt.rcParams.update({'font.size': 8, 'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.edgecolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED})


class PinOver:
    """Pinned pages never leave the cache, the rest of the cache is run by another model."""

    def __init__(self, base, pinned):
        self.base, self.pinned = base, set(pinned)

    def access(self, p):
        if p in self.pinned:
            self.base.clock += 1
            self.base.last_use[p] = self.base.clock
            return
        self.base.access(p)

    def resident(self):
        return self.base.resident() | self.pinned

    def __getattr__(self, name):                         # reads, read_log, ages, clock come from the base
        return getattr(self.base, name)

    def __setattr__(self, name, value):
        if name in ('base', 'pinned'):
            object.__setattr__(self, name, value)
        else:
            setattr(self.base, name, value)


def model_for(policy, cap, n_pages, ra, lanes):
    if policy == 'lru':
        return rp.LRU(max(cap, 1), n_pages, ra)
    q, share = (float(kv.split('=')[1]) for kv in lanes.split(','))
    return rp.Lanes(max(cap, 2), n_pages, q, share)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model', default='tinyllama')
    ap.add_argument('--results', default=os.path.join('experiments', 'page-traces', 'results'))
    ap.add_argument('--out', default=os.path.join('experiments', 'simple-fixes', 'results'))
    ap.add_argument('--cache-mib', type=float, nargs='+', required=True, help='page cache of the model at each cap')
    ap.add_argument('--label', nargs='+', required=True)
    ap.add_argument('--real-read', type=float, nargs='+', required=True, help='measured read per token, no pinning')
    ap.add_argument('--compute-s', type=float, required=True)
    ap.add_argument('--ms-per-mib', type=float, required=True)
    ap.add_argument('--lanes', default='q=0.65,share=0.3', help='two-list model fitted in the trace study')
    ap.add_argument('--page-kib', type=int, default=64)
    ap.add_argument('--readahead-kib', type=int, default=128)
    ap.add_argument('--shares', type=float, nargs='+', default=[0, 0.25, 0.5, 0.75, 0.85, 0.9, 0.95, 0.98],
                    help='K as a share of the cache')
    ap.add_argument('--tokens', type=int, default=10)
    ap.add_argument('--steady-from', type=int, default=4)
    a = ap.parse_args()
    path = rp.pagetrace.result_path(a.results, f'tensor_map_{a.model}.csv')
    model_file = next(csv.DictReader(open(path, encoding='utf-8')))['model']
    tmap = rp.pagetrace.load_tensor_map(a.results, model_file)
    pm = a.page_kib / 1024
    n_pages = -(-int(tmap['end'].max()) // (a.page_kib * 1024))
    stream = rp.build_stream(tmap, a.page_kib, 6)
    ra = max(1, a.readahead_kib // a.page_kib)
    c, b = a.compute_s, a.ms_per_mib / 1000
    rows = []
    for lab, cmib, real in zip(a.label, a.cache_mib, a.real_read):
        cap = int(cmib / pm)
        for policy in ('lru', 'lanes'):
            for s in a.shares:
                k = int(cap * s)
                m = PinOver(model_for(policy, cap - k, n_pages, ra, a.lanes), stream[:k])
                r = rp.run(m, stream, n_pages, a.tokens, a.steady_from)[0] * pm
                rows.append({'run': lab, 'cache_mib': cmib, 'policy': policy, 'pin_share': s,
                             'pin_mib': round(k * pm, 1), 'read_mib_per_token': round(r, 1),
                             'est_tok_s': round(1 / (c + b * r), 2), 'real_read_unpinned': real,
                             'real_tok_s_unpinned_fit': round(1 / (c + b * real), 2)})
                print(f'{lab:>6} {policy:<6} K {k * pm:7.1f} MiB  read {r:7.1f}  {rows[-1]["est_tok_s"]:5.2f} tok/s', flush=True)
    os.makedirs(os.path.join(a.out, 'simulator'), exist_ok=True)
    out = os.path.join(a.out, 'simulator', f'bestk_{a.model}.csv')
    with open(out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    fig, axes = plt.subplots(1, len(a.label), figsize=(3.4 * max(len(a.label), 2), 2.8), dpi=200, squeeze=False)
    for ax, lab in zip(axes[0], a.label):
        d = [r for r in rows if r['run'] == lab]
        for policy, col in (('lru', MUTED), ('lanes', BLUE)):
            p = [r for r in d if r['policy'] == policy]
            ax.plot([r['pin_mib'] for r in p], [r['read_mib_per_token'] for r in p], marker='o', ms=2.5, lw=1.2,
                    color=col, label=f'rest run by {"LRU" if policy == "lru" else "two-list model"}')
        ax.axhline(d[0]['real_read_unpinned'], color=INK, lw=0.8, ls=':', label='measured, no pinning')
        ax.set_title(f'{a.model} {lab} MiB cap, cache {d[0]["cache_mib"]:.0f} MiB', fontsize=8, color=INK)
        ax.set_xlabel('Pinned K (MiB, order of use)')
        ax.set_ylim(0, None)
        ax.grid(True, color=GRID, lw=0.6)
    axes[0][0].set_ylabel('Predicted read per token (MiB)')
    axes[0][0].legend(frameon=False, fontsize=6)
    fig.tight_layout()
    fig.savefig(os.path.join(a.out, 'simulator', f'bestk_{a.model}.png'))
    plt.close(fig)
    print(f'wrote {out}')


if __name__ == '__main__':
    main()
