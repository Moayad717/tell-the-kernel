"""Which OLMoE experts Linux reads and evicts at each token (from the page trace).

Reads results/olmoe/experts_<model>_<cap>.csv (written by plot_traces.py), results/maps/expert_map_olmoe.csv
and results/maps/routing_olmoe.csv, and writes:
  olmoe_experts_<cap>.csv    per decode token and layer: experts read in, experts evicted
  olmoe_reread_<cap>.csv     share of evicted experts read again within k tokens, against chance
  olmoe_popularity_<cap>.csv per layer: how often each expert is read in, against the Python routing
  olmoe_reread_<cap>.png

The trace only shows misses: an expert already in memory is used with no event. So "read" here
means used and missing, and an expert counts as read or evicted in a token when at least
--share of its bytes moved. Less than that is readahead spilling over from a neighbour.

Run
  python analysis/olmoe_experts.py --cap 1254mib
"""

import argparse
import os

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

import pagetrace

INK, MUTED, GRID, BLUE, ORANGE = '#1f1f1e', '#6b6a64', '#e6e5df', '#2a78d6', '#eb6834'
plt.rcParams.update({'font.size': 8.5, 'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.edgecolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED})


def ranks(x):
    return pd.Series(x).rank().to_numpy()


def spearman(a, b):
    ra, rb = ranks(a), ranks(b)
    if ra.std() == 0 or rb.std() == 0:
        return np.nan
    return float(np.corrcoef(ra, rb)[0, 1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--results', default=os.path.join('experiments', 'page-traces', 'results'))
    ap.add_argument('--name', default='olmoe-1b-7b-0125')
    ap.add_argument('--cap', default='1254mib')
    ap.add_argument('--share', type=float, default=0.25, help='share of an expert that must move to count')
    ap.add_argument('--steady-from', type=int, default=10)
    ap.add_argument('--max-k', type=int, default=16)
    a = ap.parse_args()
    R = a.results
    ev = pd.read_csv(pagetrace.result_path(R, f'experts_{a.name}_{a.cap}.csv'))
    emap = pd.read_csv(pagetrace.result_path(R, 'expert_map_olmoe.csv'))
    size = emap.groupby(['layer', 'expert_id'])['length'].sum() / 1024        # KiB per expert
    n_exp = int(emap['expert_id'].max()) + 1
    n_layers = int(emap['layer'].max()) + 1
    ev['size_kib'] = [size[(l, e)] for l, e in zip(ev['layer'], ev['expert'])]
    ev['read'] = ev['read_kib'] >= a.share * ev['size_kib']
    ev['evicted'] = ev['evict_kib'] >= a.share * ev['size_kib']
    ev['spill_kib'] = np.where(ev['read'], 0, ev['read_kib'])
    ev = ev[ev['token_index'] >= a.steady_from]
    tokens = sorted(ev['token_index'].unique())

    # per token and layer
    per = ev.groupby(['token_index', 'layer']).agg(experts_read=('read', 'sum'), experts_evicted=('evicted', 'sum'),
                                                    read_mib=('read_kib', lambda x: x.sum() / 1024),
                                                    spill_mib=('spill_kib', lambda x: x.sum() / 1024)).reset_index()
    per.to_csv(pagetrace.result_path(R, f'olmoe_experts_{a.cap}.csv'), index=False)

    # evicted experts read again within k tokens, against an expert picked at random
    read_at = {(r.token_index, r.layer, r.expert) for r in ev[ev['read']].itertuples()}
    evicted = ev[ev['evicted']]
    rows = []
    last = max(tokens)
    for k in range(1, a.max_k + 1):
        e = evicted[evicted['token_index'] + k <= last]
        if e.empty:
            break
        hit = sum(any((t + d, l, x) in read_at for d in range(1, k + 1)) for t, l, x in
                  zip(e['token_index'], e['layer'], e['expert']))
        rate = hit / len(e)
        p_read = ev[ev['read']].groupby('token_index').size().mean() / (n_layers * n_exp)   # chance per token
        rows.append({'k': k, 'evicted_experts': len(e), 'read_again_share': round(rate, 4),
                     'random_expert_share': round(1 - (1 - p_read) ** k, 4)})
    rr = pd.DataFrame(rows)
    rr.to_csv(pagetrace.result_path(R, f'olmoe_reread_{a.cap}.csv'), index=False)

    # popularity: trace reads against the Python routing of all prompts, per layer
    rt = pd.read_csv(pagetrace.result_path(R, 'routing_olmoe.csv'))
    rt = rt[(rt['phase'] == 'decode') & (rt['prompt_id'] != 'p13')]
    counts = np.zeros((n_layers, n_exp))
    for l, ids in zip(rt['layer'], rt['expert_ids']):
        for x in str(ids).split():
            counts[l, int(x)] += 1
    reads = np.zeros((n_layers, n_exp))
    for r in ev[ev['read']].itertuples():
        reads[r.layer, r.expert] += 1
    pop = pd.DataFrame({'layer': range(n_layers),
                        'spearman_reads_vs_routing': [round(spearman(reads[l], counts[l]), 3) for l in range(n_layers)],
                        'experts_never_read': [int((reads[l] == 0).sum()) for l in range(n_layers)],
                        'top8_routing_share_of_reads': [round(reads[l][np.argsort(-counts[l])[:8]].sum() / max(reads[l].sum(), 1), 3)
                                                        for l in range(n_layers)]})
    pop.to_csv(pagetrace.result_path(R, f'olmoe_popularity_{a.cap}.csv'), index=False)

    fig, ax = plt.subplots(figsize=(6.4, 3.0), dpi=200)
    ax.plot(rr['k'], rr['read_again_share'], color=BLUE, marker='o', ms=3, lw=1.2, label='evicted expert read again')
    ax.plot(rr['k'], rr['random_expert_share'], color=MUTED, ls='--', lw=1, label='a random expert, read by chance')
    ax.set_xlabel('Within this many tokens after the eviction')
    ax.set_ylabel('Share')
    ax.set_ylim(0, 1)
    ax.grid(True, color=GRID, lw=0.6)
    ax.legend(frameon=False, fontsize=7)
    fig.tight_layout()
    fig.savefig(pagetrace.result_path(R, f'olmoe_reread_{a.cap}.png'))
    plt.close(fig)

    print(f'{len(tokens)} decode tokens from {a.steady_from}, {n_layers} layers, {n_exp} experts')
    print(f'experts read per token and layer: {per["experts_read"].mean():.2f}, evicted: {per["experts_evicted"].mean():.2f}')
    print(f'MiB read per token: {per.groupby("token_index")["read_mib"].sum().mean():.1f}, '
          f'of which spill into experts not used: {per.groupby("token_index")["spill_mib"].sum().mean():.1f}')
    for r in rr.itertuples():
        if r.k in (1, 2, 4, 8, 16):
            print(f'evicted expert read again within {r.k:>2} tokens: {r.read_again_share:.1%} (random expert {r.random_expert_share:.1%})')
    print(f'spearman, trace reads against routing, mean over layers: {pop["spearman_reads_vs_routing"].mean():.2f}')


if __name__ == '__main__':
    main()
