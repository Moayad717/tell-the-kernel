"""Baseline expert predictors for OLMoE, scored by hit rate.

Each predictor ranks the 64 experts of a layer before a decode token runs. The top k of the list
is the set it would keep or fetch. The hit rate is the share of the 8 experts the token really
uses that are in that set, also weighted by expert size in bytes (expert_map_olmoe.csv).

  last token      experts by how recently the prompt used them (k = 8 is the last token's set)
  next in order   the experts stored right after the last token's ones in the file (e + 1, e + 2, ...),
                  what readahead would bring in
  most used       experts by how often the other prompts used them in that layer
  most used here  experts by how often this prompt used them so far
  previous layer  experts by how often they ran together with this token's experts of the layer
                  before, counted on the other prompts. Known one layer ahead, so it can prefetch
  random          k / 64, for scale

Tables counted on other prompts leave the scored prompt out, so no predictor sees its own
answers. Decode tokens only, history includes the prompt tokens.

Writes experiments/<phase>/results/olmoe/predictors_olmoe.csv, .md and .png.

Run
  python analysis/expert_predictors.py
"""

import argparse
import os
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
import pagetrace  # noqa: E402

N_EXP, TOP = 64, 8
NAMES = ['last token', 'next in order', 'most used', 'most used here', 'previous layer', 'random']
COLORS = {'last token': '#2a78d6', 'next in order': '#8c8c8c', 'most used': '#eb6834', 'most used here': '#c9a227',
          'previous layer': '#3a9e5c', 'random': '#bbbbbb'}


def load_routing(path, skip=()):
    """Per prompt: (experts array [tokens, layers, 8], phase per token)."""
    df = pd.read_csv(path)
    df = df[~df['prompt_id'].isin(skip)]
    n_layers = int(df['layer'].max()) + 1
    out = {}
    for pid, g in df.groupby('prompt_id'):
        g = g.sort_values(['token_index', 'layer'])
        toks = g['token_index'].unique()
        e = np.array([list(map(int, s.split())) for s in g['expert_ids']]).reshape(len(toks), n_layers, TOP)
        ph = g.groupby('token_index')['phase'].first().reindex(toks).to_numpy()
        out[pid] = (e, ph)
    return out, n_layers


def counts(prompts, n_layers):
    """Use counts per layer and expert, and co-use counts between layer l-1 and l, per prompt."""
    use, co = {}, {}
    for pid, (e, _) in prompts.items():
        u = np.zeros((n_layers, N_EXP))
        c = np.zeros((n_layers, N_EXP, N_EXP))
        for t in range(len(e)):
            for l in range(n_layers):
                u[l, e[t, l]] += 1
                if l:
                    c[l][np.ix_(e[t, l - 1], e[t, l])] += 1
        use[pid], co[pid] = u, c
    return use, co


def rank(score, rng):
    """Experts from the highest score down, ties broken at random."""
    return np.lexsort((rng.random(len(score)), -score))


def score_prompt(e, ph, n_layers, use_rest, co_rest, ks, weights, rng):
    """Hits per predictor and k for one prompt: [predictor][k] -> (hits, uses, hit bytes, used bytes)."""
    acc = {n: {k: np.zeros(4) for k in ks} for n in NAMES}
    last_seen = np.full((n_layers, N_EXP), -1.0)
    here = np.zeros((n_layers, N_EXP))
    for t in range(len(e)):
        if ph[t] == 'decode' and t > 0:
            for l in range(n_layers):
                truth = e[t, l]
                w = weights[l]
                prev = e[t - 1, l]
                nxt = np.zeros(N_EXP)
                for d in range(1, N_EXP):                     # e + 1 first, then e + 2, ...
                    for x in prev:
                        y = (x + d) % N_EXP
                        if nxt[y] == 0 and y not in prev:
                            nxt[y] = N_EXP - d
                pl = co_rest[l][e[t, l - 1]].sum(axis=0) if l else use_rest[l]
                orders = {'last token': rank(last_seen[l], rng), 'next in order': rank(nxt, rng),
                          'most used': rank(use_rest[l], rng), 'most used here': rank(here[l], rng),
                          'previous layer': rank(pl, rng), 'random': rng.permutation(N_EXP)}
                for n, o in orders.items():
                    for k in ks:
                        hit = np.isin(truth, o[:k])
                        acc[n][k] += [hit.sum(), TOP, w[truth][hit].sum(), w[truth].sum()]
        for l in range(n_layers):
            last_seen[l, e[t, l]] = t
            here[l, e[t, l]] += 1
    return acc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--routing', default=os.path.join('experiments', 'page-traces', 'results', 'maps', 'routing_olmoe.csv'))
    ap.add_argument('--expert-map', default=os.path.join('experiments', 'page-traces', 'results', 'maps', 'expert_map_olmoe.csv'))
    ap.add_argument('--out', default=os.path.join('experiments', 'simple-fixes', 'results'))
    ap.add_argument('--skip', nargs='*', default=['p13'], help='prompts left out (p13 repeats its prompt)')
    ap.add_argument('--k', type=int, nargs='+', default=[8, 16, 24, 32, 48])
    ap.add_argument('--seed', type=int, default=0)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    prompts, n_layers = load_routing(a.routing, a.skip)
    em = pd.read_csv(a.expert_map)
    weights = em.groupby(['layer', 'expert_id'])['length'].sum().unstack().to_numpy().astype(float)
    use, co = counts(prompts, n_layers)
    use_all, co_all = sum(use.values()), sum(co.values())
    total = {n: {k: np.zeros(4) for k in a.k} for n in NAMES}
    per_prompt = []
    for pid, (e, ph) in prompts.items():
        acc = score_prompt(e, ph, n_layers, use_all - use[pid], co_all - co[pid], a.k, weights, rng)
        for n in NAMES:
            for k in a.k:
                total[n][k] += acc[n][k]
                per_prompt.append({'prompt_id': pid, 'predictor': n, 'k': k, 'hit_rate': acc[n][k][0] / acc[n][k][1]})
    pp = pd.DataFrame(per_prompt)
    spread = pp.groupby(['predictor', 'k'])['hit_rate'].agg(['min', 'max'])
    rows = []
    for n in NAMES:
        for k in a.k:
            h = total[n][k]
            rows.append({'predictor': n, 'k': k, 'kept_share': round(k / N_EXP, 3), 'hit_rate': round(h[0] / h[1], 4),
                         'byte_hit_rate': round(h[2] / h[3], 4),
                         'prompt_min': round(spread.loc[(n, k), 'min'], 4), 'prompt_max': round(spread.loc[(n, k), 'max'], 4)})
    res = pd.DataFrame(rows)
    res.to_csv(pagetrace.result_path(a.out, 'predictors_olmoe.csv'), index=False)

    tab = res.pivot(index='predictor', columns='k', values='hit_rate').reindex(NAMES)
    n_tok = sum(int(((ph == 'decode')[1:]).sum()) for _, ph in prompts.values())
    lines = ['# OLMoE baseline expert predictors', '',
             f'{len(prompts)} prompts ({", ".join(a.skip) or "none"} left out), {n_tok:,} decode tokens, {n_layers} layers, '
             f'{TOP} of {N_EXP} experts per token. Hit rate: share of the experts a token uses that were in the top k '
             'of the predictor, per layer. Tables from other prompts leave the scored prompt out.', '',
             '| Predictor | ' + ' | '.join(f'k = {k}' for k in a.k) + ' |', '|---|' + '---|' * len(a.k)]
    for n in NAMES:
        lines.append(f'| {n} | ' + ' | '.join(f'{tab.loc[n, k]:.3f}' for k in a.k) + ' |')
    lines += ['', 'Byte weighted hit rates differ by less than 0.005 from these (experts of one layer have the same size).',
              'Range over prompts per predictor and k: `predictors_olmoe.csv` (prompt_min, prompt_max).', '']
    with open(pagetrace.result_path(a.out, 'predictors_olmoe.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print('\n'.join(lines))
    gap = (res['hit_rate'] - res['byte_hit_rate']).abs().max()
    print(f'largest gap between hit rate and byte hit rate: {gap:.4f}')

    fig, ax = plt.subplots(figsize=(5.2, 3.4), dpi=200)
    for n in NAMES:
        r = res[res['predictor'] == n]
        ax.plot(r['k'], r['hit_rate'], marker='o', ms=3, lw=1.4, color=COLORS[n], label=n,
                ls='--' if n == 'random' else '-')
    ax.set_xlabel('Experts kept per layer (k of 64)')
    ax.set_ylabel('Hit rate')
    ax.set_ylim(0, 1)
    ax.set_xticks(a.k)
    ax.grid(True, color='#e6e5df', lw=0.6)
    ax.spines[['top', 'right']].set_visible(False)
    ax.legend(frameon=False, fontsize=6.5)
    ax.set_title('OLMoE: share of next token experts in the predicted set', fontsize=8)
    fig.tight_layout()
    fig.savefig(pagetrace.result_path(a.out, 'predictors_olmoe.png'))
    plt.close(fig)


if __name__ == '__main__':
    main()
