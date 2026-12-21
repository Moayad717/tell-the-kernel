"""Time per MiB read, and how long a run takes to settle (the trace study extra analyses).

For every run of a phase, decode tokens only:
  - fit call time = compute + read MiB x time per MiB, so a read per token turns into a speed
  - the first token after which the read per token stays within 10% of its steady value
    (mean of the second half of the run), and what the warm-up and prefill read
Writes results/tokens/speed_startup.csv and results/tokens/speed_<model>.png.

Run
  python analysis/speed_startup.py --experiment page-traces
"""

import argparse
import glob
import os
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
from tracelib import MIB, load_run  # noqa: E402
import pagetrace  # noqa: E402

INK, MUTED, GRID = '#1f1f1e', '#6b6a64', '#e6e5df'
COLORS = ['#2a78d6', '#eb6834', '#3a9e5c', '#8a5cc2', '#c2a23a', '#5cc2c0']
plt.rcParams.update({'font.size': 8, 'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.edgecolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED})


def short(model):
    return model.split('.gguf')[0].split('.Q')[0].split('-Q')[0]


def settle_token(tokens, mib, tol=0.10, window=5):
    """First token after which the rolling mean stays within tol of the steady value."""
    steady = mib[len(mib) // 2:].mean()
    roll = pd.Series(mib).rolling(window, min_periods=window).mean().to_numpy()
    ok = np.abs(roll - steady) <= tol * steady
    bad = np.flatnonzero(~ok[window - 1:]) + window - 1
    i = bad[-1] + 1 if len(bad) else window - 1
    return (int(tokens[i - window + 1]) if i < len(tokens) else None), steady


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--experiment', default='page-traces')
    ap.add_argument('--root', default='experiments')
    a = ap.parse_args()
    data = os.path.join(a.root, a.experiment, 'data')
    results = os.path.join(a.root, a.experiment, 'results')
    rows, points = [], {}
    for f in sorted(glob.glob(os.path.join(data, '*'))):
        if not os.path.exists(os.path.join(f, 'per_token.csv')):
            continue
        run = load_run(f, max_page_mib=0)
        traced = bool(run.get('page_file'))
        dec = [r for r in run['per_token'] if r['phase'] == 'decode']
        if len(dec) < 20:
            continue
        tok = np.array([r['token_index'] for r in dec])
        mib = np.array([r['bytes_read'] / MIB for r in dec])
        sec = np.array([r['latency_ns'] / 1e9 for r in dec])
        b, c = np.polyfit(mib, sec, 1) if mib.std() > 0 else (0.0, sec.mean())
        pred = c + b * mib
        r2 = 1 - ((sec - pred) ** 2).sum() / max(((sec - sec.mean()) ** 2).sum(), 1e-12)
        st, steady = settle_token(tok, mib)
        pre = [r for r in run['per_token'] if r['phase'] == 'prefill']
        wu = [r for r in run['per_token'] if r['phase'] == 'warmup']
        rows.append({'run_id': run['run_id'], 'model': short(run['model']), 'cap': run['cap'], 'traced': traced,
                     'decode_tokens': len(dec), 'read_mib_per_token': round(mib.mean(), 1),
                     'sec_per_token': round(sec.mean(), 3), 'compute_s': round(c, 3),
                     'ms_per_mib_read': round(b * 1000, 3), 'mib_per_s': round(1 / b, 0) if b > 0 else None,
                     'r2': round(r2, 3), 'steady_read_mib': round(steady, 1), 'settle_token': st,
                     'first5_read_mib': round(mib[:5].mean(), 1),
                     'warmup_read_mib': round(sum(r['bytes_read'] for r in wu) / MIB, 1),
                     'prefill_read_mib': round(sum(r['bytes_read'] for r in pre) / MIB, 1)})
        points.setdefault(short(run['model']), []).append((run['cap'] + (' traced' if traced else ''), mib, sec))
    df = pd.DataFrame(rows)
    df.to_csv(pagetrace.result_path(results, 'speed_startup.csv'), index=False)
    for model, pts in points.items():
        fig, ax = plt.subplots(figsize=(4.8, 3.2), dpi=200)
        for i, (lab, x, y) in enumerate(pts):
            ax.scatter(x, y, s=4, color=COLORS[i % len(COLORS)], label=lab, linewidths=0, alpha=0.7)
        ax.set_xlabel('Read in the token (MiB)')
        ax.set_ylabel('Call time (s)')
        ax.set_xlim(left=0)
        ax.set_ylim(bottom=0)
        ax.grid(True, color=GRID, lw=0.6)
        ax.legend(frameon=False, fontsize=6.5, markerscale=3)
        ax.set_title(model, fontsize=8.5, color=INK)
        fig.tight_layout()
        fig.savefig(pagetrace.result_path(results, f'speed_{model.lower()}.png'))
        plt.close(fig)
    with pd.option_context('display.width', 200, 'display.max_columns', 30):
        print(df.drop(columns=['run_id']).to_string(index=False))


if __name__ == '__main__':
    main()
