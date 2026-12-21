"""Best case and pinning on the real order of use, at the cache size of each trace (, for ).

For each cache size: LRU, Belady's optimal policy (the lower bound), and pinning K MiB taken
from the start of the file or from the start of the order of use, for a sweep of K. Writes
results/simulator/bounds_<model>.csv and results/simulator/bounds_<model>.png.

With --keep-mib it gives the ceiling for drop behind: Belady's optimal policy on the
order of use with the kept set fixed (replay.PinOPT), for kept sets of K MiB taken from the start
of the order of use, or with the largest tensor first (keepdrop.keep_set). Next to it, the drop
behind replay at the same K (keepdrop.replay, drop per tensor) and, when given, the measured runs
and stock Linux, with the share of the gap from stock Linux to the ceiling that each run closes.
Writes <out>/simulator/bounds_dropbehind_<model>.csv and .png.

Run
  python simulator/bounds.py --model tinyllama --cache-mib 522.7 407.2 279.5 --label 577 450 322 --real-read 355 442 601
  python simulator/bounds.py --model tinyllama --cache-mib 522.7 407.2 279.5 --label 577 450 322 --keep-mib 381 --stock-read 347.2 454.4 611.5 --measured "450:381:257.3:watcher and pin" "450:381:269.1:pin alone" "450:0:277.9:watcher alone"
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
import keepdrop as kd  # noqa: E402

INK, MUTED, GRID, BLUE, ORANGE, GREEN = '#1f1f1e', '#6b6a64', '#e6e5df', '#2a78d6', '#eb6834', '#3a9e5c'
plt.rcParams.update({'font.size': 8, 'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.edgecolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model', default='tinyllama')
    ap.add_argument('--results', default=os.path.join('experiments', 'page-traces', 'results'))
    ap.add_argument('--cache-mib', type=float, nargs='+', required=True)
    ap.add_argument('--label', nargs='+', required=True)
    ap.add_argument('--real-read', type=float, nargs='*', default=[], help='real read per token, MiB, per cache')
    ap.add_argument('--page-kib', type=int, default=64)
    ap.add_argument('--steps', type=int, default=8, help='pin sizes per cache, from 0 to the cache')
    ap.add_argument('--tokens', type=int, default=12)
    ap.add_argument('--steady-from', type=int, default=4)
    ap.add_argument('--keep-mib', type=float, nargs='*', default=[], help='kept set sizes, MiB: drop behind mode')
    ap.add_argument('--ahead-mib', type=float, default=1, help='fetch ahead of the drop behind replay')
    ap.add_argument('--stock-read', type=float, nargs='*', default=[], help='stock Linux read per token, MiB, per cache')
    ap.add_argument('--measured', nargs='*', default=[], help='cap:kept MiB:read per token MiB:name')
    ap.add_argument('--out', default=os.path.join('experiments', 'watcher-accounting', 'results'))
    a = ap.parse_args()
    if a.keep_mib:
        return dropbehind(a)
    path = rp.pagetrace.result_path(a.results, f'tensor_map_{a.model}.csv')
    model_file = next(csv.DictReader(open(path, encoding='utf-8')))['model']
    tmap = rp.pagetrace.load_tensor_map(a.results, model_file)
    pm = a.page_kib / 1024
    n_pages = -(-int(tmap['end'].max()) // (a.page_kib * 1024))
    stream = rp.build_stream(tmap, a.page_kib, 6)
    rp.make_model.stream = stream
    touched = len(stream) * pm
    rows = []
    for i, (lab, cmib) in enumerate(zip(a.label, a.cache_mib)):
        cap = int(cmib / pm)
        specs = ['lru', 'opt'] + [f'pin:k={round(cmib * s / a.steps, 1)},order={o}'
                                  for s in range(1, a.steps) for o in ('file', 'use')]
        for spec in specs:
            m = rp.make_model(spec, cap, n_pages, a.page_kib, 1, 0)
            r, k, h = rp.run(m, stream, n_pages, a.tokens, a.steady_from)
            name, _, opts = spec.partition(':')
            o = dict(kv.split('=') for kv in opts.split(',') if kv)
            rows.append({'run': lab, 'cache_mib': cmib, 'policy': name, 'pin_mib': float(o.get('k', 0)),
                         'order': o.get('order', ''), 'read_mib_per_token': round(r * pm, 1),
                         'real_read_mib': a.real_read[i] if i < len(a.real_read) else ''})
            print(f'{lab:>6} {spec:<26} read {r * pm:7.1f} MiB per token', flush=True)
    out = rp.pagetrace.result_path(a.results, f'bounds_{a.model}.csv')
    with open(out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    fig, axes = plt.subplots(1, len(a.label), figsize=(3.2 * max(len(a.label), 2), 2.8), dpi=200, squeeze=False)
    for ax, lab in zip(axes[0], a.label):
        d = [r for r in rows if r['run'] == lab]
        for order, c in (('file', ORANGE), ('use', BLUE)):
            p = sorted((r['pin_mib'], r['read_mib_per_token']) for r in d if r['order'] == order)
            ax.plot([x for x, _ in p], [y for _, y in p], color=c, marker='o', ms=2.5, lw=1,
                    label=f'pin K MiB, {"file" if order == "file" else "order of use"}')
        lru = next(r['read_mib_per_token'] for r in d if r['policy'] == 'lru')
        opt = next(r['read_mib_per_token'] for r in d if r['policy'] == 'opt')
        ax.axhline(lru, color=MUTED, lw=0.8, ls=':', label='LRU')
        ax.axhline(opt, color=GREEN, lw=1, ls='--', label='optimal')
        if d[0]['real_read_mib'] != '':
            ax.axhline(float(d[0]['real_read_mib']), color=INK, lw=1, label='real Linux')
        ax.set_title(f'{lab} MiB cap, cache {d[0]["cache_mib"]:.0f} MiB', fontsize=8, color=INK)
        ax.set_xlabel('Pinned (MiB)')
        ax.set_ylim(0, touched * 1.05)
        ax.grid(True, color=GRID, lw=0.6)
    axes[0][0].set_ylabel('Read per token (MiB)')
    axes[0][0].legend(frameon=False, fontsize=6)
    fig.tight_layout()
    fig.savefig(rp.pagetrace.result_path(a.results, f'bounds_{a.model}.png'))
    plt.close(fig)
    print(f'wrote {out}')


def dropbehind(a):
    """Ceiling for drop behind: the fewest reads any policy can reach with the kept set fixed."""
    path = rp.pagetrace.result_path(a.results, f'tensor_map_{a.model}.csv')
    model_file = next(csv.DictReader(open(path, encoding='utf-8')))['model']
    tmap = rp.pagetrace.load_tensor_map(a.results, model_file)
    pm = a.page_kib / 1024
    n_pages = -(-int(tmap['end'].max()) // (a.page_kib * 1024))
    stream, units = kd.stream_units(tmap, a.page_kib, 6, 'tensor')
    loop = len(stream) * pm
    ahead = int(round(a.ahead_mib / pm))
    measured = [m.split(':', 3) for m in a.measured]
    rows = []
    for i, (lab, cmib) in enumerate(zip(a.label, a.cache_mib)):
        cap = int(cmib / pm)
        r, _, _ = rp.run(rp.OPT(cap, n_pages), stream, n_pages, a.tokens, a.steady_from)
        opt = r * pm
        stock = a.stock_read[i] if i < len(a.stock_read) else ''
        sweep = sorted(set(a.keep_mib) | {round(cmib * s / a.steps, 1) for s in range(a.steps)})
        for keep in ('start', 'big'):
            for kmib in sweep:
                if kmib >= cmib:
                    continue
                kp = int(kmib / pm)
                kept = kd.keep_set(stream, units, kp, keep == 'big')
                if keep == 'big' and not kept:
                    continue
                r, _, _ = rp.run(rp.PinOPT(cap, n_pages, kept), stream, n_pages, a.tokens, a.steady_from)
                dreads, peak, _, _ = kd.replay(stream, units, kp, ahead, big=keep == 'big')
                rows.append({'run': lab, 'cache_mib': cmib, 'keep': keep, 'keep_mib': kmib,
                             'opt_mib_per_token': round(opt, 1), 'ceiling_mib_per_token': round(r * pm, 1),
                             'dropbehind_mib_per_token': round(dreads * pm, 1),
                             'dropbehind_fits': peak <= cap, 'stock_mib_per_token': stock, 'loop_mib': round(loop, 1)})
                print(f'{lab:>6} keep {keep:<5} {kmib:6.1f} MiB  ceiling {r * pm:6.1f}  drop behind {dreads * pm:6.1f}'
                      f'{"" if peak <= cap else " (overruns the cache)"}  optimal {opt:6.1f}', flush=True)
        for cap_lab, kmib, read, name in measured:
            if cap_lab != lab:
                continue
            ceil = min((x for x in rows if x['run'] == lab and x['keep'] == 'start' and x['keep_mib'] == float(kmib)),
                       key=lambda x: x['ceiling_mib_per_token'], default=None)
            closed = ''
            if stock != '' and ceil:
                closed = round((stock - float(read)) / (stock - ceil['ceiling_mib_per_token']), 3)
            rows.append({'run': lab, 'cache_mib': cmib, 'keep': f'measured: {name}', 'keep_mib': float(kmib),
                         'opt_mib_per_token': round(opt, 1),
                         'ceiling_mib_per_token': ceil['ceiling_mib_per_token'] if ceil else '',
                         'dropbehind_mib_per_token': float(read), 'dropbehind_fits': '',
                         'stock_mib_per_token': stock, 'loop_mib': round(loop, 1), 'gap_closed': closed})
            print(f'{lab:>6} measured {name}: {read} MiB, gap closed {closed}', flush=True)
    od = os.path.join(a.out, 'simulator')
    os.makedirs(od, exist_ok=True)
    out = os.path.join(od, f'bounds_dropbehind_{a.model}.csv')
    fields = list(rows[0]) + ['gap_closed']
    with open(out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fields, restval='')
        w.writeheader()
        w.writerows(rows)

    fig, axes = plt.subplots(1, len(a.label), figsize=(3.2 * max(len(a.label), 2), 2.8), dpi=200, squeeze=False)
    for ax, lab in zip(axes[0], a.label):
        d = [r for r in rows if r['run'] == lab]
        for keep, c, txt in (('start', BLUE, 'start of the order of use'), ('big', ORANGE, 'largest tensor first')):
            p = sorted((r['keep_mib'], r['ceiling_mib_per_token'], r['dropbehind_mib_per_token'], r['dropbehind_fits'])
                       for r in d if r['keep'] == keep)
            ax.plot([x[0] for x in p], [x[1] for x in p], color=c, lw=1, ls='--', label=f'ceiling, kept: {txt}')
            ok = [x for x in p if x[3]]
            ax.plot([x[0] for x in ok], [x[2] for x in ok], color=c, lw=1, marker='o', ms=2.5,
                    label=f'drop behind replay, kept: {txt}')
        ax.axhline(d[0]['opt_mib_per_token'], color=GREEN, lw=1, ls=':', label='optimal, nothing kept fixed')
        if d[0]['stock_mib_per_token'] != '':
            ax.axhline(d[0]['stock_mib_per_token'], color=MUTED, lw=1, label='stock Linux')
        meas = sorted((r for r in d if r['keep'].startswith('measured')), key=lambda r: r['dropbehind_mib_per_token'])
        for j, r in enumerate(meas):
            ax.plot(r['keep_mib'], r['dropbehind_mib_per_token'], 'x', color=INK, ms=4)
            same = [m for m in meas if m['keep_mib'] == r['keep_mib']]
            dy = 7 * (same.index(r) - (len(same) - 1) / 2)          # spread labels of runs at the same kept size
            right = r['keep_mib'] > d[0]['cache_mib'] / 2
            ax.annotate(r['keep'][10:], (r['keep_mib'], r['dropbehind_mib_per_token']), fontsize=5, color=INK,
                        xytext=(-5 if right else 5, dy), textcoords='offset points', va='center',
                        ha='right' if right else 'left')
        ax.set_title(f'{lab} MiB cap, cache {d[0]["cache_mib"]:.0f} MiB', fontsize=8, color=INK)
        ax.set_xlabel('Kept (MiB)')
        ax.set_ylim(0, loop * 1.05)
        ax.grid(True, color=GRID, lw=0.6)
    axes[0][0].set_ylabel('Read per token (MiB)')
    axes[0][0].legend(frameon=False, fontsize=5)
    fig.tight_layout()
    fig.savefig(os.path.join(od, f'bounds_dropbehind_{a.model}.png'))
    plt.close(fig)
    print(f'wrote {out}')


if __name__ == '__main__':
    main()
