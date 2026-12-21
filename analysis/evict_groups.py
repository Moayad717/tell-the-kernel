"""What sets an evicted page in the young or the old age group.

The two groups of eviction ages are not the two memory zones (zones.py). This script checks,
for every page evicted in a steady decode token, what happened to it since it was last read:
  faulted         the page itself had an mmap_fault row, so a thread touched it through the mapping
  window faulted  some page in its 64 KiB fault-around window had one
  read as         the folio size of its last read (4 KiB or larger)
  last eviction   whether the page was young or old the last time it was evicted
and the share of young evictions for each case.

Writes experiments/<phase>/results/zones/evict_groups_<model>_<cap>.md and .csv.

Run
  python analysis/evict_groups.py --experiment simple-fixes --only cap322mib
"""

import argparse
import glob
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
import pagetrace  # noqa: E402
from tracelib import load_run  # noqa: E402
from zones import short  # noqa: E402

PAGE = pagetrace.PAGE
WINDOW = 16                      # pages in the default 64 KiB fault-around window


def last_before(key, ts, is_set, seed):
    """For rows sorted by (key, ts): time of the latest earlier row of the same key with is_set,
    or seed[key] when there is none in this token."""
    v = np.where(is_set, ts, -1)
    out = pd.Series(v).groupby(key).cummax().to_numpy()
    prev = np.r_[-1, out[:-1]]
    first = np.r_[True, key[1:] != key[:-1]]
    prev = np.where(first, -1, prev)                 # rows are compared with earlier rows only
    return np.where(prev >= 0, prev, seed[key])


class Tracker:
    def __init__(self, n_pages, cut):
        self.last_add = np.full(n_pages, -1, dtype=np.int64)
        self.last_add_len = np.zeros(n_pages, dtype=np.int64)
        self.last_fault = np.full(n_pages, -1, dtype=np.int64)
        self.last_wfault = np.full(-(-n_pages // WINDOW), -1, dtype=np.int64)
        self.prev_age = np.full(n_pages, -1, dtype=np.int64)
        self.n_pages = n_pages
        self.cut = cut                           # age in bytes that splits young from old
        self.counts = {}                         # case: [pages, young pages, age sum]

    def __call__(self, tok, g, evicted, steady):
        kind = g['kind'].astype(str).to_numpy()
        ts = g['timestamp_ns'].to_numpy()
        off, ln = g['file_offset'].to_numpy(), g['length'].to_numpy()
        a = kind == 'add'
        apg, src = pagetrace.expand_pages(off[a], ln[a])
        ats, alen = ts[a][src], ln[a][src]
        f = kind == 'mmap_fault'
        fpg, fts = off[f] // PAGE, ts[f]
        keep_a, keep_f = apg < self.n_pages, fpg < self.n_pages
        apg, ats, alen, fpg, fts = apg[keep_a], ats[keep_a], alen[keep_a], fpg[keep_f], fts[keep_f]
        if evicted is not None and len(evicted['page']):
            epg, ets, eage = evicted['page'], evicted['ts'], evicted['age']
            # all page events of the token in one table: 0 evict, 1 add, 2 fault
            pg = np.r_[epg, apg, fpg]
            t = np.r_[ets, ats, fts]
            typ = np.r_[np.zeros(len(epg)), np.ones(len(apg)), np.full(len(fpg), 2)].astype(np.int8)
            idx = np.r_[np.arange(len(epg)), np.full(len(apg) + len(fpg), -1)]
            alen_all = np.r_[np.zeros(len(epg), dtype=np.int64), alen, np.zeros(len(fpg), dtype=np.int64)]
            o = np.lexsort((typ, t, pg))
            pg, t, typ, idx, alen_all = pg[o], t[o], typ[o], idx[o], alen_all[o]
            la = last_before(pg, t, typ == 1, self.last_add)
            lf = last_before(pg, t, typ == 2, self.last_fault)
            w = pg // WINDOW
            o2 = np.lexsort((typ, t, w))
            lw = np.empty_like(la)
            lw[o2] = last_before(w[o2], t[o2], typ[o2] == 2, self.last_wfault)
            # folio size of the last add: carry the length forward like the time
            ln_v = np.where(typ == 1, alen_all, -1)
            s = pd.Series(ln_v).where(typ == 1).groupby(pg).ffill().shift(1)
            first = np.r_[True, pg[1:] != pg[:-1]]
            s = np.where(first | s.isna().to_numpy(), self.last_add_len[pg], s.fillna(0).to_numpy()).astype(np.int64)
            e = typ == 0
            order = idx[e]
            if steady:
                age, prev = eage[order], self.prev_age[epg[order]]
                case = pd.DataFrame({
                    'faulted': lf[e] > la[e], 'window_faulted': lw[e] > la[e],
                    'read_as': np.where(s[e] > PAGE, 'large folio', np.where(s[e] == PAGE, '4 KiB', 'unknown')),
                    'last_eviction': np.where(prev < 0, 'none', np.where(prev < self.cut, 'young', 'old')),
                    'young': age < self.cut, 'age': age.astype(np.float64)})
                agg = case.groupby(['faulted', 'window_faulted', 'read_as', 'last_eviction']).agg(
                    n=('age', 'size'), y=('young', 'sum'), a=('age', 'sum'))
                for k, r in agg.iterrows():
                    c = self.counts.setdefault(k, [0, 0, 0.0])
                    c[0] += int(r['n'])
                    c[1] += int(r['y'])
                    c[2] += float(r['a'])
            self.prev_age[epg[order]] = eage[order]
        # carry the latest add and fault of each page and window into the next token
        if len(apg):
            o = np.lexsort((ats, apg))
            last = np.r_[apg[o][1:] != apg[o][:-1], True]
            self.last_add[apg[o][last]] = ats[o][last]
            self.last_add_len[apg[o][last]] = alen[o][last]
        if len(fpg):
            np.maximum.at(self.last_fault, fpg, fts)
            np.maximum.at(self.last_wfault, fpg // WINDOW, fts)


def table(df, by):
    g = df.groupby(by)[['n', 'y', 'a']].sum()
    out = pd.DataFrame({'evicted_share': g['n'] / df['n'].sum(), 'young_share': g['y'] / g['n'],
                        'mean_age_mib': g['a'] / g['n'] / 2 ** 20})
    return out.round(3)


def analyze(folder, results, steady_from=10, split_mib=None):
    run = load_run(folder, max_page_mib=0)
    tmap = pagetrace.load_tensor_map(results, run['model'])
    if tmap is None:
        tmap = pagetrace.load_tensor_map(os.path.join(os.path.dirname(results), '..', 'page-traces', 'results'), run['model'])
    phase = {r['token_index']: r['phase'] for r in run['per_token']}
    _, _, model_bytes = pagetrace.use_layout(tmap, 1)
    # same split as young_share in pagetrace: evicted less than half a token after use
    split = split_mib if split_mib is not None else model_bytes / 2 / 2 ** 20
    tr = Tracker(-(-int(tmap['end'].max()) // PAGE), split * 2 ** 20)
    print(f'reading {run["run_id"]} page trace in chunks...', flush=True)
    pagetrace.scan(run['page_file'], tmap, lambda t: phase.get(t, 'decode'), steady_from=steady_from, on_token=tr)
    df = pd.DataFrame([dict(zip(['faulted', 'window_faulted', 'read_as', 'last_eviction'], k), n=v[0], y=v[1], a=v[2])
                       for k, v in tr.counts.items()])
    name, cap = short(run['model']), run['cap']
    parts = [f'# {name} at {cap}: what sets the eviction age group', '', f'Run: {run["run_id"]}', '',
             f'Steady decode tokens {steady_from} on, {df["n"].sum():,} evicted 4 KiB pages. Young means evicted less than '
             f'{split:.0f} MiB of the order of use after last use. Overall young share {df["y"].sum() / df["n"].sum():.3f}.', '']
    tabs = []
    for by in ['faulted', 'window_faulted', 'read_as', 'last_eviction', ['read_as', 'faulted']]:
        t = table(df, by)
        tabs.append(t.reset_index().assign(split_by='+'.join(by) if isinstance(by, list) else by))
        parts += [f'## By {" and ".join(by) if isinstance(by, list) else by}', '', t.to_markdown(), '']
    with open(pagetrace.result_path(results, f'evict_groups_{name}_{cap}.md'), 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(parts))
    pd.concat(tabs, ignore_index=True).to_csv(pagetrace.result_path(results, f'evict_groups_{name}_{cap}.csv'), index=False)
    print('\n'.join(parts))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--experiment', default='simple-fixes')
    ap.add_argument('--root', default='experiments')
    ap.add_argument('--only', default='')
    ap.add_argument('--steady-from', type=int, default=10)
    ap.add_argument('--split-mib', type=float, default=None)
    a = ap.parse_args()
    results = os.path.join(a.root, a.experiment, 'results')
    folders = sorted(d for d in glob.glob(os.path.join(a.root, a.experiment, 'data', '*'))
                     if os.path.exists(os.path.join(d, 'page_reads.csv.gz')) and a.only in os.path.basename(d))
    for f in folders:
        analyze(f, results, a.steady_from, a.split_mib)


if __name__ == '__main__':
    main()
