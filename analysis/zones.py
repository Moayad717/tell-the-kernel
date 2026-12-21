"""Evictions split by memory zone.

The trace study traces showed evicted pages at two ages instead of one. The guess is that Linux
keeps one list per memory zone (DMA32 and Normal). From on, the recorder writes the pfn of
every add and evict row, so each page can be placed in its zone with the ranges in docs/setup.md.

Writes to experiments/<phase>/results/zones/:
  zone_tokens_<model>_<cap>.csv   per token and zone: MiB read, evicted, kept and in cache
  zone_age_<model>_<cap>.csv      evicted MiB per steady token by zone and age at eviction
  zone_age_<model>_<cap>.png      the same as a plot, with the total
  zone_summary_<model>_<cap>.md   steady state per zone and the share of each age group per zone
and the usual age_<model>_<cap>.csv to results/evictions/, to compare with the trace study.

Run
  python analysis/zones.py --experiment simple-fixes --only cap322mib
"""

import argparse
import glob
import os
import re
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
import pagetrace  # noqa: E402
from tracelib import MIB, load_run  # noqa: E402

COLORS = {'DMA': '#8c8c8c', 'DMA32': '#2f6db5', 'Normal': '#d9822b'}


def read_zones(setup_md):
    """Zone names, start pfns and end pfn from the zone table in docs/setup.md."""
    rows = re.findall(r'^\|\s*(\w+)\s*\|\s*([\d,]+)\s*\|\s*([\d,]+)\s*\|', open(setup_md, encoding='utf-8').read(), re.M)
    rows = [(n, int(a.replace(',', '')), int(b.replace(',', ''))) for n, a, b in rows]
    if not rows:
        sys.exit(f'no zone table in {setup_md}')
    rows.sort(key=lambda r: r[1])
    return [r[0] for r in rows], [r[1] for r in rows], rows[-1][1] + rows[-1][2]


def short(model):
    return re.sub(r'(-q\d.*|\.Q\d.*)?\.gguf$', '', model, flags=re.I).lower()


def split_point(age_mib, total):
    """Age with the least evictions between the two largest peaks of the age histogram."""
    sm = np.convolve(total, np.ones(5) / 5, mode='same')
    peaks = [i for i in range(1, len(sm) - 1) if sm[i] >= sm[i - 1] and sm[i] > sm[i + 1]]
    if len(peaks) < 2:
        return None
    a, b = sorted(sorted(peaks, key=lambda i: sm[i])[-2:])
    return float(age_mib[a + int(np.argmin(sm[a:b + 1]))])


def summary(tok, zage, names, split, steady_from, title):
    st = tok[(tok['phase'] == 'decode') & (tok['token_index'] >= steady_from)]
    lines = [f'# {title}', '', f'Steady decode tokens {steady_from} on ({len(st)} tokens). MiB per token, cache in MiB.', '',
             '| Zone | Cache | Read | Evicted | Kept | Share of evictions |', '|---|---|---|---|---|---|']
    ev_total = sum(st[f'evict_bytes_z{z}'].sum() for z in range(len(names))) or 1
    for z, n in enumerate(names):
        lines.append(f'| {n} | {st[f"resident_bytes_z{z}"].mean() / MIB:.1f} | {st[f"add_bytes_z{z}"].mean() / MIB:.1f} | '
                     f'{st[f"evict_bytes_z{z}"].mean() / MIB:.1f} | {st[f"kept_bytes_z{z}"].mean() / MIB:.1f} | '
                     f'{st[f"evict_bytes_z{z}"].sum() / ev_total:.3f} |')
    lines += ['', f'Age groups split at {split:.0f} MiB of the order of use (least evictions between the two peaks).' if split
              else 'Only one peak in the age histogram, no split.', '']
    if split:
        lines += ['| Zone | Young MiB/token | Old MiB/token | Young share | Mean age young | Mean age old |', '|---|---|---|---|---|---|']
        mid = (zage['age_from_mib'] + zage['age_to_mib']) / 2
        young = zage['age_from_mib'] < split
        for n in names:
            c = zage[f'{n}_mib_per_token']
            y, o = c[young].sum(), c[~young].sum()
            if y + o == 0:
                continue
            my = (c[young] * mid[young]).sum() / y if y else float('nan')
            mo = (c[~young] * mid[~young]).sum() / o if o else float('nan')
            lines.append(f'| {n} | {y:.1f} | {o:.1f} | {y / (y + o):.3f} | {my:.0f} | {mo:.0f} |')
    return '\n'.join(lines) + '\n'


def plot(zage, names, split, title, path):
    fig, ax = plt.subplots(figsize=(8, 4))
    x = zage['age_from_mib']
    total = sum(zage[f'{n}_mib_per_token'] for n in names)
    ax.plot(x, total, color='#333333', lw=1, ls='--', label='all zones')
    for n in names:
        c = zage[f'{n}_mib_per_token']
        if c.sum() > 0:
            ax.plot(x, c, color=COLORS.get(n), lw=1.6, label=n)
    if split:
        ax.axvline(split, color='#999999', lw=0.8, ls=':')
    ax.set_xlabel('Age at eviction (MiB of the order of use since last use)')
    ax.set_ylabel('Evicted MiB per token')
    ax.set_title(title)
    ax.legend(frameon=False)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def analyze(folder, results, zones, steady_from=10, split_mib=None):
    names, starts, end = zones
    run = load_run(folder, max_page_mib=0)
    if not run['page_file']:
        print(f'skip {run["run_id"]}: no page_reads.csv.gz')
        return
    tmap = pagetrace.load_tensor_map(results, run['model'])
    if tmap is None:
        tmap = pagetrace.load_tensor_map(os.path.join(os.path.dirname(results), '..', 'page-traces', 'results'), run['model'])
    phase = {r['token_index']: r['phase'] for r in run['per_token']}
    windows = {r['token_index']: (r['start_ns'], r['end_ns']) for r in run['per_token']}
    print(f'reading {run["run_id"]} page trace in chunks...', flush=True)
    res = pagetrace.scan(run['page_file'], tmap, lambda t: phase.get(t, 'decode'), steady_from=steady_from,
                         windows=windows, zones=(starts, end))
    name, cap = short(run['model']), run['cap']
    tok = res['tokens']
    cols = ['token_index', 'phase'] + [f'{k}_bytes_z{z}' for z in range(len(names))
                                       for k in ('add', 'evict', 'kept', 'resident')]
    out = tok[cols].copy()
    for c in cols[2:]:
        k, z = c.rsplit('_bytes_z', 1)
        out[f'{names[int(z)]}_{k}_mib'] = (out.pop(c) / MIB).round(2)
    out.to_csv(pagetrace.result_path(results, f'zone_tokens_{name}_{cap}.csv'), index=False)
    zage = pagetrace.zone_age_table(res, names)
    zage.to_csv(pagetrace.result_path(results, f'zone_age_{name}_{cap}.csv'), index=False)
    pagetrace.age_table(res).to_csv(pagetrace.result_path(results, f'age_{name}_{cap}.csv'), index=False)
    total = sum(zage[f'{n}_mib_per_token'] for n in names).to_numpy()
    split = split_mib if split_mib is not None else split_point(zage['age_from_mib'].to_numpy(), total)
    title = f'{name} at {cap}: evictions by memory zone'
    plot(zage, names, split, title, pagetrace.result_path(results, f'zone_age_{name}_{cap}.png'))
    text = summary(tok, zage, names, split, steady_from, title)
    with open(pagetrace.result_path(results, f'zone_summary_{name}_{cap}.md'), 'w', encoding='utf-8') as f:
        f.write(f'Run: {run["run_id"]}\n\n' + text)
    print(text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--experiment', default='simple-fixes')
    ap.add_argument('--root', default='experiments')
    ap.add_argument('--only', default='', help='only runs whose folder name contains this text')
    ap.add_argument('--setup', default='docs/setup.md', help='file with the zone table')
    ap.add_argument('--steady-from', type=int, default=10)
    ap.add_argument('--split-mib', type=float, default=None, help='age that splits the two groups, found if left out')
    a = ap.parse_args()
    zones = read_zones(a.setup)
    results = os.path.join(a.root, a.experiment, 'results')
    folders = sorted(d for d in glob.glob(os.path.join(a.root, a.experiment, 'data', '*'))
                     if os.path.exists(os.path.join(d, 'page_reads.csv.gz')) and a.only in os.path.basename(d))
    if not folders:
        sys.exit('no runs with page_reads.csv.gz')
    for f in folders:
        analyze(f, results, zones, a.steady_from, a.split_mib)


if __name__ == '__main__':
    main()
