"""Read-around in the replay: faults, reads and wasted reads (, rechecks ).

The replays so far read only the page that is missing. Linux reads a window around a fault in a
mapped file (read-around, Section 3.4 of the thesis): window pages from fault - window / 2, in file
order. Pages of that window the model does not use before they are evicted are wasted. The decode
time per token follows the number of major faults better than the MiB read (fit in --fit), so the
replay counts faults too.

Policies, all with read-around, 4 KiB pages:
  pin K MiB of the start of the order of use, plain LRU for the rest of the cache (K = 0 is LRU)
  dropbehind: the same kept set, every other tensor dropped right after use and the next
            ahead MiB fetched exactly (MADV_WILLNEED, no window), LRU only as a backstop. Fetches
            are not faults, so no speed is given for it here (keepdrop.py times the fetch queue).

With --runs, every setting is set next to the official, untraced runs at the same cap and pin
(mean read and major faults per token, tok/s), and --fit refits the time per token from them.

Writes <out>/simulator/readahead_<model>.csv.

Run
  python simulator/readahead.py --model tinyllama --window-kib 256 --fit --runs experiments/simple-fixes/results/runs.csv --settings 577:522.7:0:pin 577:522.7:144:pin 577:522.7:289:pin 577:522.7:433:pin 450:407.2:0:pin 450:407.2:45:pin 450:407.2:113:pin 450:407.2:225:pin 450:407.2:338:pin 450:407.2:381:pin 322:279.5:0:pin 322:279.5:80:pin 322:279.5:161:pin 322:279.5:242:pin 450:407.2:381:dropbehind
"""

import argparse
import csv
import os
import sys
from collections import OrderedDict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import replay as rp  # noqa: E402
import keepdrop as kd  # noqa: E402

PAGE_KIB = 4


class ReadAround:
    """LRU cache with a fixed kept set and read-around on every miss. Counts faults, pages read
    and pages evicted or dropped before any use."""

    def __init__(self, cap, n_pages, window, kept=()):
        self.kept = set(kept)
        self.cap = max(cap - len(self.kept), 1)
        self.n, self.w = n_pages, window
        self.c = OrderedDict()                     # page -> used since it was read
        self.faults = self.reads = self.wasted = 0

    def _evict(self):
        _, used = self.c.popitem(last=False)
        self.wasted += not used

    def fetch(self, q):
        """Read one page without a fault (fetch ahead). It counts as read, not yet used."""
        if q in self.kept or q in self.c:
            return
        while len(self.c) >= self.cap:
            self._evict()
        self.c[q] = False
        self.reads += 1

    def access(self, p):
        if p in self.kept:
            return
        if p in self.c:
            self.c[p] = True
            self.c.move_to_end(p)
            return
        self.faults += 1
        s = max(0, p - self.w // 2)
        for q in range(s, min(s + self.w, self.n)):
            self.fetch(q)
        self.c[p] = True
        self.c.move_to_end(p)

    def drop(self, pages):
        for q in pages:
            used = self.c.pop(q, None)
            if used is not None:
                self.wasted += not used


def replay(stream, units, unit_pages, n_pages, cap, window, kept, drop, ahead, tokens, steady):
    """Mean faults, reads and wasted pages per steady token."""
    m = ReadAround(cap, n_pages, window, kept)
    n = len(stream)
    out = []
    for tok in range(tokens):
        f0, r0, w0 = m.faults, m.reads, m.wasted
        hi = -1
        for i, p in enumerate(stream):
            if ahead:
                while hi < i + ahead and hi < n - 1:
                    hi += 1
                    m.fetch(stream[hi])
            m.access(p)
            if drop and (i == n - 1 or units[i + 1] != units[i]):
                m.drop(q for q in unit_pages[units[i]] if q not in m.kept)
        out.append((m.faults - f0, m.reads - r0, m.wasted - w0))
    a = np.array(out[steady:], dtype=float)
    return a.mean(axis=0)


def official(paths):
    """Official runs without the page trace or the watcher, one row each: cap, pin, read and major
    faults per token, seconds per token."""
    out = []
    for path in paths:
        data = os.path.join(os.path.dirname(os.path.dirname(path)), 'data')
        for r in csv.DictReader(open(path, encoding='utf-8')):
            card = os.path.join(data, r['run_id'], 'run_card.txt')
            text = open(card, encoding='utf-8').read() if os.path.exists(card) else ''
            if (r['tag'] != 'official' or r['exit_code'] != '0' or r['read_mib'] in ('', 'NA')
                    or 'add mmap_fault' in text or 'watcher' in text or 'dropbehind' in text):
                continue
            n = int(r['n_tokens'])
            out.append({'cap': r['cap_mib'], 'pin': r.get('pin_mib') or '0', 'read': int(r['read_mib']) / n,
                        'faults': int(r['major_faults']) / n, 't': 1 / float(r['tok_per_s'])})
    return out


def fit(runs):
    """Least squares fit of seconds per token = compute + per fault x major faults per token."""
    a = np.c_[np.ones(len(runs)), [r['faults'] for r in runs]]
    t = np.array([r['t'] for r in runs])
    (c, b), *_ = np.linalg.lstsq(a, t, rcond=None)
    r2 = 1 - ((t - a @ [c, b]) ** 2).sum() / ((t - t.mean()) ** 2).sum()
    return c, b * 1000, r2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model', default='tinyllama')
    ap.add_argument('--results', default=os.path.join('experiments', 'page-traces', 'results'))
    ap.add_argument('--out', default=os.path.join('experiments', 'watcher-accounting', 'results'))
    ap.add_argument('--window-kib', type=int, nargs='+', default=[128])
    ap.add_argument('--threads', type=int, default=6)
    ap.add_argument('--tokens', type=int, default=6)
    ap.add_argument('--steady-from', type=int, default=3)
    ap.add_argument('--settings', nargs='+', default=['450:407.2:0:pin', '450:407.2:45:pin', '450:407.2:381:pin',
                                                     '450:407.2:381:dropbehind'],
                    help='cap:cache MiB:kept MiB:pin or dropbehind')
    ap.add_argument('--ahead-mib', type=float, default=1)
    ap.add_argument('--compute-s', type=float, default=0.0625, help='time per token with no faults')
    ap.add_argument('--ms-per-fault', type=float, default=0.0991)
    ap.add_argument('--runs', nargs='*', default=[], help='runs.csv files of the measured runs. Not watcher-accounting: its watcher runs of Oct 29 carry no watcher field in the run card')
    ap.add_argument('--fit', action='store_true', help='refit compute and time per fault from --runs')
    a = ap.parse_args()
    runs = official(a.runs)
    if a.fit and runs:
        a.compute_s, a.ms_per_fault, r2 = fit(runs)
        print(f'fit on {len(runs)} runs: {a.compute_s:.4f} s per token plus {a.ms_per_fault:.4f} ms per major fault, '
              f'R2 {r2:.3f}', flush=True)
    path = rp.pagetrace.result_path(a.results, f'tensor_map_{a.model}.csv')
    model_file = next(csv.DictReader(open(path, encoding='utf-8')))['model']
    tmap = rp.pagetrace.load_tensor_map(a.results, model_file)
    pm = PAGE_KIB / 1024
    n_pages = -(-int(tmap['end'].max()) // (PAGE_KIB * 1024))
    stream, units = kd.stream_units(tmap, PAGE_KIB, a.threads, 'tensor')
    unit_pages = {}
    for p, u in zip(stream, units):
        unit_pages.setdefault(u, set()).add(p)
    rows = []
    for wk in a.window_kib:
        w = max(1, wk // PAGE_KIB)
        for s in a.settings:
            cap_lab, cmib, kmib, pol = s.split(':')
            cap, kp = int(float(cmib) / pm), int(float(kmib) / pm)
            kept = stream[:kp]
            drop = pol == 'dropbehind'
            f, r, wa = replay(stream, units, unit_pages, n_pages, cap, w, kept, drop,
                              int(a.ahead_mib / pm) if drop else 0, a.tokens, a.steady_from)
            t = a.compute_s + f * a.ms_per_fault / 1000
            m = [x for x in runs if x['cap'] == cap_lab and float(x['pin']) == float(kmib)] if not drop else []
            mean = (lambda k: round(sum(x[k] for x in m) / len(m), 3)) if m else (lambda k: '')
            rows.append({'cap_mib': cap_lab, 'cache_mib': float(cmib), 'kept_mib': float(kmib), 'policy': pol,
                         'window_kib': wk, 'faults_k_per_token': round(f / 1000, 3),
                         'read_mib_per_token': round(r * pm, 1), 'wasted_mib_per_token': round(wa * pm, 1),
                         'est_tok_s': '' if drop else round(1 / t, 2), 'runs': len(m),
                         'real_faults_k_per_token': round(mean('faults') / 1000, 3) if m else '',
                         'real_read_mib_per_token': round(mean('read'), 1) if m else '',
                         'real_tok_s': round(1 / mean('t'), 2) if m else ''})
            r_ = rows[-1]
            print(f"{cap_lab:>4} kept {kmib:>4} {pol:<10} window {wk:>3}  faults {r_['faults_k_per_token']:6.3f}k "
                  f"(real {r_['real_faults_k_per_token']})  read {r_['read_mib_per_token']:6.1f} (real {r_['real_read_mib_per_token']})  "
                  f"wasted {r_['wasted_mib_per_token']:5.1f}  tok/s {r_['est_tok_s']} (real {r_['real_tok_s']})", flush=True)
    od = os.path.join(a.out, 'simulator')
    os.makedirs(od, exist_ok=True)
    out = os.path.join(od, f'readahead_{a.model}.csv')
    with open(out, 'w', newline='', encoding='utf-8') as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)
    print(f'wrote {out}')


if __name__ == '__main__':
    main()
