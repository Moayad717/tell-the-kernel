"""Checks for readahead.py.

Run: python simulator/test_readahead.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import readahead as ra  # noqa: E402


def test_read_around():
    m = ra.ReadAround(cap=100, n_pages=50, window=8)
    m.access(20)
    assert m.faults == 1 and m.reads == 8 and set(m.c) == set(range(16, 24))   # window centred on the fault
    m.access(21)
    assert m.faults == 1                                                       # read with the window, no fault
    m.drop(range(16, 24))
    assert m.wasted == 6                                                       # 6 of 8 never used
    k = ra.ReadAround(cap=10, n_pages=50, window=4, kept=range(0, 4))
    k.access(2)
    assert k.faults == 0 and k.reads == 0                                      # kept pages never fault
    k.access(4)
    assert k.reads == 2 and set(k.c) == {4, 5}                                 # the window skips kept pages
    print('ok  read-around window, kept pages and wasted reads')


def test_loop():
    stream = list(range(40))
    units = [i // 10 for i in range(40)]
    pages = {u: set(range(u * 10, u * 10 + 10)) for u in range(4)}
    f, r, w = ra.replay(stream, units, pages, 40, cap=20, window=4, kept=[], drop=False, ahead=0, tokens=4, steady=2)
    assert r == 40 and 19 <= f <= 20                                           # half of each window lies behind the fault, already in cache
    f, r, w = ra.replay(stream, units, pages, 40, cap=20, window=4, kept=stream[:10], drop=True, ahead=2, tokens=4, steady=2)
    assert f == 0 and r == 30                                                  # fetch ahead: every page read before use
    print('ok  faults and reads per token on a loop')


if __name__ == '__main__':
    test_read_around()
    test_loop()
