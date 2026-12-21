"""Age at eviction, real trace against replay models, one panel per cap.

Reads results/evictions/age_<model>_<cap>.csv (from analysis/plot_traces.py) and the --ages-out file of
replay.py, and writes results/simulator/replay_age_<model>.png.

Run
  python simulator/plot_replay.py --model tinyllama-1.1b-chat-v1.0 --ages experiments/page-traces/results/simulator/replay_ages_tinyllama.csv --policies mglru lanes:q=0.65,share=0.3
"""

import argparse
import os
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'analysis'))
import pagetrace  # noqa: E402

INK, MUTED, GRID = '#1f1f1e', '#6b6a64', '#e6e5df'
COLORS = ['#2a78d6', '#eb6834', '#3a9e5c', '#8a5cc2']
plt.rcParams.update({'font.size': 8, 'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.edgecolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model', default='tinyllama-1.1b-chat-v1.0', help='name used in results/evictions/age_<model>_<cap>.csv')
    ap.add_argument('--results', default=os.path.join('experiments', 'page-traces', 'results'))
    ap.add_argument('--ages', required=True, help='--ages-out file of replay.py')
    ap.add_argument('--policies', nargs='+', required=True)
    ap.add_argument('--caps', nargs='+', default=['577', '450', '322'])
    ap.add_argument('--out', default='')
    a = ap.parse_args()
    sim = pd.read_csv(a.ages)
    sim['run'] = sim['run'].astype(str)
    fig, axes = plt.subplots(1, len(a.caps), figsize=(3.2 * max(len(a.caps), 2), 2.8), dpi=200, sharey=True,
                             squeeze=False)
    axes = axes[0]
    top = 0
    for ax, cap in zip(axes, a.caps):
        real = pd.read_csv(pagetrace.result_path(a.results, f'age_{a.model}_{cap}mib.csv'))
        ax.step(real['age_from_mib'], real['evicted_mib_per_token'], where='post', color=INK, lw=1.4, label='real Linux')
        top = max(top, real['evicted_mib_per_token'].max())
        for i, pol in enumerate(a.policies):
            d = sim[(sim['run'] == cap) & (sim['policy'] == pol)].set_index('age_from_mib')['evicted_mib_per_token']
            d = d.reindex(real['age_from_mib'], fill_value=0)       # bins with no eviction are zero
            ax.step(d.index, d.values, where='post', color=COLORS[i % len(COLORS)], lw=1, label=pol)
        ax.set_title(f'{cap} MiB cap', fontsize=8.5, color=INK)
        ax.set_xlabel('Used this long ago (MiB of the order of use)')
        ax.grid(True, color=GRID, lw=0.6)
        ax.set_ylim(bottom=0)
    axes[0].set_ylabel('Evicted per token (MiB per 4 MiB)')
    axes[0].set_ylim(0, 3 * top)                                # model spikes are cut, the real curve stays readable
    axes[0].legend(frameon=False, fontsize=6.5, loc='upper left')
    fig.tight_layout()
    out = a.out or pagetrace.result_path(a.results, f'replay_age_{a.model.split("-")[0]}.png')
    fig.savefig(out)
    plt.close(fig)
    print(f'wrote {out}')


if __name__ == '__main__':
    main()
