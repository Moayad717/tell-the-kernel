"""Checks for evict_groups.py on a small LRU trace.

Run: python analysis/test_evict_groups.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
import evict_groups as eg  # noqa: E402
import pagetrace as pg  # noqa: E402
from test_pagetrace import P, write_map, write_trace  # noqa: E402


def lru_trace():
    # LRU with room for 10 of 16 pages, every page evicted 10 pages after its use.
    # Even pages are faulted after their read, odd pages before it.
    use = [12, 13, 14, 15, 8, 9, 10, 11, 4, 5, 6, 7, 0, 1, 2, 3]
    cache, lru, ev = 10, [], []
    for tok in range(6):
        for p in use:
            if p in lru:
                lru.remove(p)
                lru.append(p)
                continue
            if p % 2:
                ev.append((tok, p * P, P, 'mmap_fault'))
            if len(lru) >= cache:
                ev.append((tok, lru.pop(0) * P, P, 'evict'))
            ev.append((tok, p * P, P, 'add'))
            if p % 2 == 0:
                ev.append((tok, p * P, P, 'mmap_fault'))
            lru.append(p)
    return ev


def run(cut_pages):
    with tempfile.TemporaryDirectory() as root:
        tm = write_map(root)
        tr = os.path.join(root, 'page_reads.csv.gz')
        write_trace(tr, lru_trace())
        t = eg.Tracker(16, cut_pages * P)
        pg.scan(tr, tm, lambda x: 'decode', steady_from=2, age_bin=P, on_token=t)
        return t.counts


def test_cases():
    c = run(8)
    total = sum(v[0] for v in c.values())
    assert total == 16 * 4, total                                    # 4 steady tokens, 16 evictions each
    assert sum(v[0] for k, v in c.items() if k[0]) == 8 * 4          # even pages were touched after their read
    assert sum(v[1] for v in c.values()) == 0                        # age 10 pages, all old with a cut at 8
    assert all(k[2] == '4 KiB' for k in c)
    last = {}
    for k, v in c.items():
        last[k[3]] = last.get(k[3], 0) + v[0]
    assert last == {'none': 16, 'old': 48}, last                    # first steady eviction has no earlier one
    assert sum(v[1] for v in run(12).values()) == 64                 # all young with a cut at 12
    assert all(abs(v[2] / v[0] - 10 * P) < 1e-6 for k, v in c.items() if not k[0])   # faulted before read: age 10
    print('ok  evicted pages split by fault since read, folio size and last eviction')


if __name__ == '__main__':
    test_cases()
