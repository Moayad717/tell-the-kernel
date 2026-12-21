"""When is a hint worth acting on: the time model of OLMoE and the cost-benefit rule.

1. Fits the decode time per token of the official OLMoE runs of a phase on its major faults, and on
   faults plus MiB read, per token (decode tokens from --steady on).
2. Prices every setting of the hint sweep (hints_olmoe.csv from simulator/hints.py) with both fits.
3. The rule for fetching a hinted expert ahead. A right fetch saves the faults the expert would
   cost and reads nothing extra, a wrong one reads the whole expert for nothing. Fetch when
       p * faults_per_expert * fault_cost  >  (1 - p) * expert_mib * mib_cost
   so the break-even probability is p* = M / (F + M), with F = faults_per_expert * fault_cost and
   M = expert_mib * mib_cost. The sweep gives the break-even accuracy directly, to check it.

Writes <out>/costbenefit_olmoe.md.

Run
  python simulator/costbenefit.py
"""

import argparse
import glob
import os

import numpy as np
import pandas as pd

MIB = 2 ** 20
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
EXPERT_MIB = 3720.0 / 1024                                 # mean size of one OLMoE expert (3 slices)


def per_token(phase, steady, tag='official'):
    runs = pd.read_csv(os.path.join(ROOT, 'experiments', phase, 'results', 'runs.csv'))
    runs = runs[(runs.tag == tag) & runs.run_id.str.contains('OLMoE')]
    out = []
    for r in runs.itertuples():
        p = pd.read_csv(glob.glob(os.path.join(ROOT, 'experiments', phase, 'data', r.run_id, 'per_token.csv'))[0])
        d = p[p.phase == 'decode'].iloc[steady:]
        out.append(pd.DataFrame(dict(run=r.run_id, pin=r.pin_mib, ms=d.latency_ns / 1e6,
                                     faults=d.major_faults, mib=d.bytes_read / MIB)))
    return pd.concat(out, ignore_index=True)


def fit(df, cols):
    a = np.c_[np.ones(len(df)), df[cols].to_numpy()]
    y = df.ms.to_numpy()
    c = np.linalg.lstsq(a, y, rcond=None)[0]
    r2 = 1 - ((y - a @ c) ** 2).sum() / ((y - y.mean()) ** 2).sum()
    return c, r2


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--experiment', default='hardware-evaluation')
    ap.add_argument('--steady', type=int, default=10)
    ap.add_argument('--sweep', default=os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'results', 'modeling', 'hints_olmoe.csv'))
    ap.add_argument('--out', default=os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'results', 'modeling'))
    a = ap.parse_args()

    tok = per_token(a.experiment, a.steady)
    runs = tok.groupby('run').agg(pin=('pin', 'first'), ms=('ms', 'mean'), faults=('faults', 'mean'), mib=('mib', 'mean'))
    f1, r1 = fit(tok, ['faults'])
    f2, r2 = fit(tok, ['faults', 'mib'])
    corr = np.corrcoef(tok.faults, tok.mib)[0, 1]
    models = {'faults only': (f1[0], f1[1], 0.0), 'faults and MiB': (f2[0], f2[1], f2[2])}

    sw = pd.read_csv(a.sweep)
    lines = ['# cost-benefit rule, OLMoE at 1,254 MiB (simulator/costbenefit.py)', '',
             f'Fit on {len(runs)} official runs, {len(tok)} decode tokens from {a.steady} on.', '',
             '| Run | Pin (MiB) | ms per token | Faults per token | MiB per token |', '|---|---|---|---|---|']
    for run, r in runs.iterrows():
        lines.append(f'| {run[-28:]} | {r.pin:.0f} | {r.ms:.1f} | {r.faults:,.0f} | {r.mib:.1f} |')
    lines += ['', '| Time model | ms | per fault (ms) | per MiB (ms) | R squared |', '|---|---|---|---|---|',
              f'| faults only | {f1[0]:.1f} | {f1[1]:.4f} | | {r1:.3f} |',
              f'| faults and MiB | {f2[0]:.1f} | {f2[1]:.4f} | {f2[2]:.4f} | {r2:.3f} |', '',
              f'Faults and MiB per token correlate at {corr:.2f} across these tokens, so the split between the two terms is weak.', '']

    lru = sw[sw.policy == 'lru'].iloc[0]
    exp_faults = lru.faults / (lru.read_mib / EXPERT_MIB)  # faults per expert read under LRU
    emu = sw[(sw.policy == 'hint') & sw['source'].isna()]
    for name, (c, pf, pm) in models.items():
        def t(d, c=c, pf=pf, pm=pm):
            return c + pf * np.nan_to_num(d.faults) + pm * d.read_mib
        base = t(lru)
        lines += [f'## Estimated time against LRU, {name}', '',
                  '| Setting | Estimated ms per token | Against LRU |', '|---|---|---|']
        for pol in ['lru', 'freq']:
            r = sw[sw.policy == pol].iloc[0]
            lines.append(f'| {pol} | {t(r):.0f} | {t(r) / base:.2f} |')
        for _, r in sw[(sw.policy == 'hint') & sw['source'].notna()].sort_values(['source', 'k', 'fetch']).iterrows():
            lines.append(f'| hint {r.source}, k {int(r.k)}, fetch {r.fetch} | {t(r):.0f} | {t(r) / base:.2f} |')
        freq_t = t(sw[sw.policy == 'freq'].iloc[0])
        lines += ['', 'Instant fetch with emulated hints, against the live probability alone (freq). Below 1 pays.', '',
                  '| Lead | ' + ' | '.join(f'{x:g}' for x in sorted(emu.acc.unique())) + ' |', '|---' * (emu.acc.nunique() + 1) + '|']
        for lead, g in emu[emu.fetch == 'instant'].groupby('lead'):
            g = g.sort_values('acc')
            lines.append(f'| {int(lead)} | ' + ' | '.join(f'{v:.2f}' for v in t(g) / freq_t) + ' |')
        F, M = exp_faults * pf, EXPERT_MIB * pm
        pstar = M / (F + M) if F + M > 0 else float('nan')
        lines += ['', f'Rule: an expert read under LRU costs {exp_faults:.0f} faults, so a right fetch saves {F:.2f} ms '
                  f'and a wrong one costs {M:.2f} ms. Break-even probability p* = {pstar:.2f}.', '']
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, 'costbenefit_olmoe.md')
    open(path, 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    print('wrote', path)


if __name__ == '__main__':
    main()
