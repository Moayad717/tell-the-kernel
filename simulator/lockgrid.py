"""Locking what every token reads: the optimal floor, the cache Linux really uses, and a grid of
lock shares and memory limits for the seven models of the model study (modeling of the lock rule).

For each model the decode stream is built from its tensor map in the order of use, page by page
(4 KiB): one row of the embedding table per token, the whole table again at the end when the model
has no separate output layer (it is then the output layer), and one row of Gemma's per-layer table.
The replay is LRU with a read-around window and a fixed locked set, as in simulator/readahead.py.

1. Lock rule. LRU on a loop is a cliff: once the unlocked part of a token does not fit it is all
   read again. k_unlocked is that count for lock K at 75 percent of the limit, and k_over is how
   much more hardware read (read-around waste). Lock L is predicted the same way with no fitting.
   c_model is the cache the bisection settles on, which is the lock itself when the rule holds.
   stock_kept_mib is how much of one token's pages stock Linux kept.
2. Floor. Belady's optimal policy on the same stream with the lock size as cache (opt_read) and
   with the whole limit as cache (opt_cap), and the share of the gap from stock to each optimum
   that locks K and L close on hardware.
3. Grid. Predicted reads and faults for lock K at 25 to 100 percent of the limit, and at memory
   limits of 50 and 40 percent of the file, using the calibrated cache. Checked against the lock
   share runs (TinyLlama, Qwen3-4B) and Gemma at 50 and 40 percent where they exist.

Writes <out>/lockgrid_<model>.csv and lockgrid.md.

Run
  python simulator/lockgrid.py
  python simulator/lockgrid.py --models tinyllama qwen3_4b
"""

import argparse
import csv
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, os.path.join(ROOT, 'analysis'))
sys.path.insert(0, HERE)
import pagetrace  # noqa: E402
from hints import njit, _unlink, _push, run_opt  # noqa: E402

PAGE = 4096
MIB = 2 ** 20
MAPS = os.path.join(ROOT, 'experiments', 'page-traces', 'results', 'maps')
RES = os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'results')
MODELS = ['tinyllama', 'qwen3_1_7b', 'qwen3_4b', 'qwen35_4b', 'qwen3', 'qwen35_9b', 'gemma4_e4b']
NAMES = {'tinyllama': 'TinyLlama 1.1B', 'qwen3_1_7b': 'Qwen3-1.7B', 'qwen3_4b': 'Qwen3-4B',
         'qwen35_4b': 'Qwen3.5-4B', 'qwen3': 'Qwen3-8B', 'qwen35_9b': 'Qwen3.5-9B', 'gemma4_e4b': 'Gemma-4-E4B'}
SPARSE = ('token_embd.weight', 'per_layer_token_embd.weight')


def load_map(model):
    t = pd.read_csv(os.path.join(MAPS, f'tensor_map_{model}.csv'))
    n_layers = int(t.layer.dropna().max()) + 1
    t['rank'] = [pagetrace.use_rank(n, n_layers) for n in t.tensor]
    t['end'] = t.file_offset + t.length
    return t, n_layers


def token_stream(t, tok):
    """Pages one decode token reads, in order of use."""
    tied = 'output.weight' not in set(t.tensor)
    seq = []
    for r in t.sort_values(['rank', 'file_offset']).itertuples():
        a, b = int(r.file_offset) // PAGE, -(-int(r.end) // PAGE)
        if r.tensor in SPARSE:
            rows = int(str(r.shape).split()[-1]) if isinstance(r.shape, str) else 1
            row_bytes = int(r.length) // max(rows, 1)
            p = (int(r.file_offset) + (tok * 7919 % max(rows, 1)) * row_bytes) // PAGE
            seq.append(np.arange(p, -(-(int(r.file_offset) + (tok * 7919 % max(rows, 1) + 1) * row_bytes) // PAGE)))
        else:
            seq.append(np.arange(a, b))
    if tied:
        r = t[t.tensor == 'token_embd.weight'].iloc[0]
        seq.append(np.arange(int(r.file_offset) // PAGE, -(-int(r.end) // PAGE)))
    s = np.concatenate(seq).astype(np.int32)
    _, idx = np.unique(s, return_index=True)
    return s[np.sort(idx)]


def build(t, tokens):
    parts = [token_stream(t, k) for k in range(tokens)]
    bounds = np.zeros(tokens + 1, dtype=np.int64)
    bounds[1:] = np.cumsum([len(p) for p in parts])
    return np.concatenate(parts), bounds


def lock_pages(model, which, budget_mib):
    """Whole tensors of lock list K or L in its order, up to and including the one that crosses the budget."""
    path = os.path.join(ROOT, 'controller', f'pin_list_{model}_{which}.csv')
    if budget_mib <= 0 or not os.path.exists(path):
        return np.zeros(0, np.int32)
    keep, prev = [], 0.0
    for r in csv.DictReader(open(path, encoding='utf-8')):
        if prev >= budget_mib:
            break
        o, ln = int(r['file_offset']), int(r['length'])
        keep.append(np.arange(o // PAGE, -(-(o + ln) // PAGE)))
        prev = float(r['cum_mib'])
    return np.unique(np.concatenate(keep)).astype(np.int32) if keep else np.zeros(0, np.int32)


@njit(cache=True)
def lru_lock(stream, bounds, n_pages, cap, window, keep):
    """LRU with read-around and a locked set inside the cache. Faults and pages read per token."""
    n_tok = len(bounds) - 1
    res = np.zeros((n_tok, 2), dtype=np.int64)
    prv = np.full(n_pages, -1, dtype=np.int64)
    nxt = np.full(n_pages, -1, dtype=np.int64)
    head = np.full(1, -1, dtype=np.int64)
    tail = np.full(1, -1, dtype=np.int64)
    inc = np.zeros(n_pages, dtype=np.int8)
    pin = np.zeros(n_pages, dtype=np.int8)
    for p in keep:
        pin[p] = 1
    room = max(cap - len(keep), 1)
    cnt = 0
    for t in range(n_tok):
        for i in range(bounds[t], bounds[t + 1]):
            p = stream[i]
            if pin[p] == 1:
                continue
            if inc[p] == 1:
                _unlink(p, prv, nxt, head, tail)
                _push(p, prv, nxt, head, tail)
                continue
            res[t, 0] += 1
            a = max(0, p - window // 2)
            b = min(a + window, n_pages)
            for q in range(a, b):
                if inc[q] == 1 or pin[q] == 1:
                    continue
                while cnt >= room:
                    v = tail[0]
                    _unlink(v, prv, nxt, head, tail)
                    inc[v] = 0
                    cnt -= 1
                inc[q] = 1
                _push(q, prv, nxt, head, tail)
                cnt += 1
                res[t, 1] += 1
            _unlink(p, prv, nxt, head, tail)
            _push(p, prv, nxt, head, tail)
    return res


class Model:
    def __init__(self, model, tokens=12, steady=4, window_kib=256):
        self.model = model
        self.t, _ = load_map(model)
        self.file_mib = float(self.t.end.max()) / MIB
        self.n_pages = -(-int(self.t.end.max()) // PAGE)
        self.stream, self.bounds = build(self.t, tokens)
        self.steady, self.window = steady, window_kib * 1024 // PAGE
        self.touched_mib = (self.bounds[1] - self.bounds[0]) * PAGE / MIB

    def run(self, cache_mib, keep=None):
        keep = np.zeros(0, np.int32) if keep is None else keep
        r = lru_lock(self.stream, self.bounds, self.n_pages, int(cache_mib * MIB) // PAGE, self.window, keep)
        m = r[self.steady:].mean(axis=0)
        return m[0], m[1] * PAGE / MIB

    def opt(self, cache_mib):
        r = run_opt(self.stream, self.bounds, self.n_pages, int(cache_mib * MIB) // PAGE, 1, 1)
        return r[self.steady - 1:].mean() * PAGE / MIB

    def calibrate(self, target_mib, keep=None, lo=None, hi=None):
        """Cache size at which the replay reads target_mib per token."""
        lo = lo if lo is not None else 16.0
        hi = hi if hi is not None else self.file_mib * 1.05
        if self.run(hi, keep)[1] > target_mib:
            return float('nan')
        for _ in range(18):
            mid = (lo + hi) / 2
            if self.run(mid, keep)[1] > target_mib:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--models', nargs='*', default=MODELS)
    ap.add_argument('--out', default=os.path.join(RES, 'modeling'))
    a = ap.parse_args()
    meas = pd.read_csv(os.path.join(RES, 'models_hardware_summary.csv'))
    extra = {f: pd.read_csv(os.path.join(RES, f'models_hardware_summary_cap{f}.csv'))
             for f in (50, 40) if os.path.exists(os.path.join(RES, f'models_hardware_summary_cap{f}.csv'))}
    os.makedirs(a.out, exist_ok=True)
    summary = []
    for model in a.models:
        m = Model(model)
        cap = 0.70 * m.file_mib
        g = meas[meas.model == model].set_index('arm')
        s_read, k_read = g.loc['S', 'read_mib_per_token'], g.loc['K', 'read_mib_per_token']
        keepK = lock_pages(model, 'K', 0.75 * cap)
        lockK = len(keepK) * PAGE / MIB
        c_lock = m.calibrate(k_read, keepK, lo=lockK + 1)
        floor = m.opt(c_lock)
        gap = (s_read - k_read) / (s_read - floor) if s_read > floor else float('nan')
        row = dict(model=model, file_mib=m.file_mib, cap_mib=cap, touched_mib=m.touched_mib, lock_K_mib=lockK,
                   s_read=s_read, k_read=k_read, c_model=c_lock, opt_read=floor, gap_closed_by_K=gap,
                   lru_read=m.run(c_lock)[1], stock_kept_mib=m.touched_mib - s_read)
        row['k_unlocked'] = m.run(lockK + 1, keepK)[1]
        row['k_over'] = k_read / row['k_unlocked'] - 1
        row['opt_cap'] = m.opt(cap)
        row['gap_closed_by_K_cap'] = (s_read - k_read) / (s_read - row['opt_cap'])
        if 'L' in g.index:
            keepL = lock_pages(model, 'L', 0.75 * cap)
            row['l_read'] = g.loc['L', 'read_mib_per_token']
            row['l_pred'] = m.run(c_lock, keepL)[1]
            row['gap_closed_by_L'] = (s_read - row['l_read']) / (s_read - floor) if s_read > floor else float('nan')
            row['l_err'] = row['l_pred'] / row['l_read'] - 1
        print({k: round(float(v), 3) if not isinstance(v, str) else v for k, v in row.items()}, flush=True)
        summary.append(row)
        # grid: lock share at 70 percent, and memory limits 50 and 40 percent, with the lock cache
        other = cap - c_lock                                   # memory of the limit that is not the model
        grid = []
        for capf in (0.70, 0.50, 0.40):
            cp = capf * m.file_mib
            cache = cp - other
            opt = m.opt(cache)
            for share in (0.0, 0.25, 0.50, 0.75, 0.85, 0.95):
                keep = lock_pages(model, 'K', share * cp) if share else None
                if keep is not None and len(keep) * PAGE / MIB >= cache:
                    continue
                f, r = m.run(cache, keep)
                grid.append(dict(model=model, cap_frac=capf, cap_mib=cp, cache_mib=cache, lock_share=share,
                                 lock_mib=0 if keep is None else len(keep) * PAGE / MIB, faults=f, read_mib=r,
                                 opt_read=opt))
        pd.DataFrame(grid).to_csv(os.path.join(a.out, f'lockgrid_{model}.csv'), index=False, float_format='%.3f')
    pd.DataFrame(summary).to_csv(os.path.join(a.out, 'lockgrid_summary.csv'), index=False, float_format='%.3f')


if __name__ == '__main__':
    main()
