"""Predicted against measured pinning.

Replays the sweep at the exact caps and pin sizes that were measured: K MiB pinned in order of
use, the rest of the cache run by plain LRU or by the two-list model fitted in the trace study (same models
as bestk.py). Each prediction is set next to the mean of the official runs at that setting, from
experiments/simple-fixes/results/runs.csv. Measured read per token is read_mib / n_tokens, the same number
the hardware results use, so it includes the first load of the model (about 5 MiB per token).

Writes experiments/simple-fixes/results/simulator/pin_compare_<model>.csv, .md and .png.

Run
  python simulator/compare_pin.py --model tinyllama --cap 577 450 322 --cache-mib 522.7 407.2 279.5 --compute-s 0.1215 --ms-per-mib 0.684 --lanes q=0.65,share=0.3
"""

import argparse
import csv
import os
import re
import statistics as st
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bestk as bk  # noqa: E402
import replay as rp  # noqa: E402

INK, MUTED, GRID, BLUE = '#1f1f1e', '#6b6a64', '#e6e5df', '#2a78d6'


def traced(data_dir, run_id):
    """True if the run had the page trace on (slower decode, not part of the sweep)."""
    card = os.path.join(data_dir, run_id, 'run_card.txt')
    return os.path.exists(card) and 'trace_kinds' in open(card, encoding='utf-8').read()


def measured(runs_csv, model_tag, data_dir, tag='official'):
    """Mean, min and max of the official, untraced runs per (cap_mib, pin_mib)."""
    groups = {}
    for r in csv.DictReader(open(runs_csv, encoding='utf-8')):
        if r['tag'] != tag or r['exit_code'] != '0' or model_tag not in r['run_id']:
            continue
        if traced(data_dir, r['run_id']):
            continue
        if r.get('pin_mib'):
            pin = int(float(r['pin_mib']))
        else:
            m = re.search(r'pin(\d+)mib', r['run_id'])
            pin = int(m.group(1)) if m else 0
        rpt = float(r['read_mib']) / int(r['n_tokens'])
        groups.setdefault((int(r['cap_mib']), pin), []).append((rpt, float(r['tok_per_s'])))
    out = {}
    for key, v in groups.items():
        reads, speeds = [x[0] for x in v], [x[1] for x in v]
        out[key] = {'n': len(v), 'read': st.mean(reads), 'read_min': min(reads), 'read_max': max(reads),
                    'tok_s': st.mean(speeds), 'tok_s_min': min(speeds), 'tok_s_max': max(speeds)}
    return out


def predict(stream, n_pages, cache_mib, pin_mib, pm, ra, lanes, tokens, steady_from):
    cap = int(cache_mib / pm)
    k = min(int(pin_mib / pm), cap - 2)
    res = {}
    for policy in ('lru', 'lanes'):
        m = bk.PinOver(bk.model_for(policy, cap - k, n_pages, ra, lanes), stream[:k])
        res[policy] = rp.run(m, stream, n_pages, tokens, steady_from)[0] * pm
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model', default='tinyllama')
    ap.add_argument('--model-tag', default='tinyllama-1.1b-chat-v1.0.Q4_K_M', help='part of run_id that names the model file')
    ap.add_argument('--results', default=os.path.join('experiments', 'page-traces', 'results'))
    ap.add_argument('--runs', default=os.path.join('experiments', 'simple-fixes', 'results', 'runs.csv'))
    ap.add_argument('--data', default=os.path.join('experiments', 'simple-fixes', 'data'))
    ap.add_argument('--out', default=os.path.join('experiments', 'simple-fixes', 'results'))
    ap.add_argument('--cap', type=int, nargs='+', required=True)
    ap.add_argument('--cache-mib', type=float, nargs='+', required=True, help='page cache of the model at each cap')
    ap.add_argument('--compute-s', type=float, required=True)
    ap.add_argument('--ms-per-mib', type=float, required=True)
    ap.add_argument('--lanes', default='q=0.65,share=0.3')
    ap.add_argument('--page-kib', type=int, default=64)
    ap.add_argument('--readahead-kib', type=int, default=128)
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
    meas = measured(a.runs, a.model_tag, a.data)

    rows = []
    for cap, cache in zip(a.cap, a.cache_mib):
        for (mcap, pin) in sorted(k for k in meas if k[0] == cap):
            p = predict(stream, n_pages, cache, pin, pm, ra, a.lanes, a.tokens, a.steady_from)
            m = meas[(mcap, pin)]
            row = {'cap_mib': cap, 'cache_mib': cache, 'pin_mib': pin, 'pin_pct_of_cap': round(100 * pin / cap),
                   'runs': m['n'], 'real_read': round(m['read'], 1), 'real_read_min': round(m['read_min'], 1),
                   'real_read_max': round(m['read_max'], 1), 'real_tok_s': round(m['tok_s'], 2),
                   'lru_read': round(p['lru'], 1), 'lanes_read': round(p['lanes'], 1),
                   'lanes_tok_s': round(1 / (c + b * p['lanes']), 2),
                   'lanes_read_gap_pct': round(100 * (p['lanes'] - m['read']) / m['read'], 1),
                   'lanes_tok_s_gap_pct': round(100 * (1 / (c + b * p['lanes']) - m['tok_s']) / m['tok_s'], 1)}
            rows.append(row)
            print(f"{cap:>4} pin {pin:>4}  real {row['real_read']:6.1f} {row['real_tok_s']:4.2f}  "
                  f"lanes {row['lanes_read']:6.1f} {row['lanes_tok_s']:4.2f}  lru {row['lru_read']:6.1f}", flush=True)

    d = os.path.join(a.out, 'simulator')
    os.makedirs(d, exist_ok=True)
    base = os.path.join(d, f'pin_compare_{a.model}')
    with open(base + '.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    with open(base + '.md', 'w', encoding='utf-8') as f:
        f.write(f'# Pinning, predicted against measured ({a.model})\n\n')
        f.write('Read in MiB per token, speed in tokens per second. Measured is the mean of the official runs. '
                'Predicted is the two-list model with the pinned set on top. Gap is predicted minus measured, '
                'as a percent of measured.\n\n')
        f.write('| Cap | Pin (MiB) | Pin % of cap | Runs | Measured read | Predicted read | LRU read | Read gap | '
                'Measured tok/s | Predicted tok/s | Speed gap |\n')
        f.write('|---|---|---|---|---|---|---|---|---|---|---|\n')
        for r in rows:
            f.write(f"| {r['cap_mib']} | {r['pin_mib']} | {r['pin_pct_of_cap']}% | {r['runs']} | {r['real_read']} | "
                    f"{r['lanes_read']} | {r['lru_read']} | {r['lanes_read_gap_pct']:+.1f}% | {r['real_tok_s']} | "
                    f"{r['lanes_tok_s']} | {r['lanes_tok_s_gap_pct']:+.1f}% |\n")

    fig, axes = plt.subplots(2, len(a.cap), figsize=(3.3 * len(a.cap), 5.0), dpi=200, squeeze=False)
    for j, cap in enumerate(a.cap):
        rr = [r for r in rows if r['cap_mib'] == cap]
        x = [r['pin_mib'] for r in rr]
        ax = axes[0][j]
        ax.plot(x, [r['lanes_read'] for r in rr], marker='o', ms=2.5, lw=1.2, color=BLUE, label='predicted, two-list model')
        ax.plot(x, [r['lru_read'] for r in rr], marker='o', ms=2.5, lw=1.0, color=MUTED, ls='--', label='predicted, LRU')
        ax.errorbar(x, [r['real_read'] for r in rr],
                    yerr=[[r['real_read'] - r['real_read_min'] for r in rr], [r['real_read_max'] - r['real_read'] for r in rr]],
                    fmt='s', ms=3, color=INK, capsize=2, lw=0.8, label='measured (min to max)')
        ax.set_title(f'{a.model} {cap} MiB cap', fontsize=8, color=INK)
        ax.set_ylim(0, None)
        ax.grid(True, color=GRID, lw=0.6)
        ax2 = axes[1][j]
        ax2.plot(x, [r['lanes_tok_s'] for r in rr], marker='o', ms=2.5, lw=1.2, color=BLUE)
        ax2.plot(x, [r['real_tok_s'] for r in rr], marker='s', ms=3, lw=0, color=INK)
        ax2.set_xlabel('Pinned (MiB, order of use)')
        ax2.set_ylim(0, None)
        ax2.grid(True, color=GRID, lw=0.6)
    axes[0][0].set_ylabel('Read per token (MiB)')
    axes[1][0].set_ylabel('Tokens per second')
    axes[0][0].legend(frameon=False, fontsize=6)
    fig.tight_layout()
    fig.savefig(base + '.png')
    plt.close(fig)
    print(f'wrote {base}.csv/.md/.png')


if __name__ == '__main__':
    main()
