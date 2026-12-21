"""Checks for hints.py on small made-up streams.

Run: python simulator/test_hints.py
"""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hints as h  # noqa: E402


def cache(stream, steps, n_pages, cap, mode=0, group=None, gptr=None, gflat=None, sg=None,
          hptr=None, hint=None, window=1, prefetch=False, bw=-1, per_tok=1, n_pre=0):
    stream = np.asarray(stream, dtype=np.int32)
    bounds = np.asarray(steps + [len(stream)], dtype=np.int64)
    n_steps = len(bounds) - 1
    group = np.full(n_pages, -1, np.int32) if group is None else np.asarray(group, np.int32)
    gptr = np.zeros(1, np.int64) if gptr is None else np.asarray(gptr, np.int64)
    gflat = np.zeros(0, np.int32) if gflat is None else np.asarray(gflat, np.int32)
    sg = np.full((n_steps, 1), -1, np.int64) if sg is None else np.asarray(sg, np.int64)
    hptr = np.zeros(n_steps + 1, np.int64) if hptr is None else np.asarray(hptr, np.int64)
    hint = np.zeros((0, 2), np.int64) if hint is None else np.asarray(hint, np.int64)
    return h.run_cache(stream, bounds, n_pages, cap, window, mode, group, gptr, gflat, np.zeros(0, np.int32),
                       sg, hptr, hint, 1.0, prefetch, bw, 0.9, per_tok, n_pre)


def belady(stream, cap):
    c, reads = set(), 0
    for i, p in enumerate(stream):
        if p in c:
            continue
        reads += 1
        if len(c) >= cap:
            rest = stream[i + 1:]
            c.remove(max(c, key=lambda q: rest.index(q) if q in rest else 10 ** 9))
        c.add(p)
    return reads


def test_lru_loop():
    s = list(range(10)) * 4
    r = cache(s, [0, 10, 20, 30], 10, 5)
    assert list(r[:, 0]) == [10, 10, 10, 10]                       # a loop larger than LRU misses every time
    print('ok  LRU on a loop misses every page')


def test_opt():
    s = list(range(10)) * 4
    r = h.run_opt(np.asarray(s, np.int32), np.asarray([0, 10, 20, 30, 40], np.int64), 10, 5, 1, 0)
    assert r.sum() == belady(s, 5) and r[1] < 10                   # same as a direct Belady
    print('ok  OPT matches a direct Belady replay')


def test_group_whole():
    # two groups of 3 pages, cap 4: reading group 1 must evict all of group 0, not one page of it
    group = [0, 0, 0, 1, 1, 1]
    gptr, gflat = [0, 3, 6], [0, 1, 2, 3, 4, 5]
    s = [0, 1, 2, 3, 4, 5]
    r = cache(s, [0, 3], 6, 4, mode=1, group=group, gptr=gptr, gflat=gflat)
    assert r[:, 2].sum() == 0 and r[:, 1].sum() == 6
    r0 = cache(s, [0, 3], 6, 4, mode=0, group=group, gptr=gptr, gflat=gflat)
    assert r0[:, 1].sum() == 6
    print('ok  whole groups leave the cache together')


def test_hint_protects_and_fetches():
    # experts A, B, C of 2 pages each, cap 4, one per step. A hint at step 1 names C for step 2.
    group = [0, 0, 1, 1, 2, 2]
    gp = dict(group=group, gptr=[0, 2, 4, 6], gflat=[0, 1, 2, 3, 4, 5], sg=[[0], [1], [2]])
    s, steps = [0, 1, 2, 3, 4, 5], [0, 2, 4]
    plain = cache(s, steps, 6, 4, mode=3, **gp)
    assert plain[2, 0] == 2
    hptr, hint = [0, 0, 1, 1], [[2, 2]]
    r = cache(s, steps, 6, 4, mode=3, hptr=hptr, hint=hint, prefetch=True, bw=-1, **gp)
    assert r[2, 0] == 0 and r[1, 3] == 2                           # C fetched ahead, kept while B runs
    slow = cache(s, steps, 6, 4, mode=3, hptr=hptr, hint=hint, prefetch=True, bw=1, **gp)
    assert slow[2, 0] == 0 and slow[1, 3] == 1 and slow[2, 3] == 1 # one page per step still in time
    late = cache(s, steps, 6, 4, mode=3, hptr=hptr, hint=hint, prefetch=True, bw=0, **gp)
    assert late[2, 0] == 2 and late[2, 4] == 2                     # no disk time left: both pages late
    print('ok  hints fetch ahead, protect, and a slow fetch leaves late faults')


def test_make_hints():
    rng = np.random.default_rng(1)
    used = [[0, 1, 2, 3, 4, 5, 6, 7]] * 32
    ptr, flat = h.make_hints(used, 16, 8, 1.0, 4, rng)
    assert len(flat) == 16 * 8 and set(flat[:, 1] % 64) == set(range(8))   # perfect hints name the used experts
    assert all(t - s <= 4 for s in range(32) for t in flat[ptr[s]:ptr[s + 1], 0])
    ptr, flat = h.make_hints(used, 16, 8, 0.0, 4, rng)
    assert not set(flat[:, 1] % 64) & set(range(8))               # accuracy 0 names none of them
    print('ok  emulated hints follow accuracy and lead time')


def test_real_predictors():
    rng = np.random.default_rng(0)
    steps = [[[e + t for e in range(8)] for _ in range(16)] for t in range(3)]
    routing = {'a': (None, steps, None), 'b': (None, steps, None)}
    c = h.use_counts(routing)
    last = h.predicted_sets('a', steps, c, 'last', 8, rng)
    assert last[:16] == [[]] * 16 and sorted(last[16]) == list(range(8))   # token 1 is told token 0's experts
    prev = h.predicted_sets('a', steps, c, 'prev', 8, rng)
    assert len(prev) == 48 and all(len(x) == 8 for x in prev)
    ptr, flat = h.sets_to_hints(last, 16, 16 + 48, 15)
    assert flat[ptr[17]:ptr[18], 0].tolist() == [32] * 8                    # token 1, layer 0 told 15 layers early
    print('ok  real predictors name the right experts with their lead time')


if __name__ == '__main__':
    test_lru_loop()
    test_opt()
    test_group_whole()
    test_hint_protects_and_fetches()
    test_make_hints()
    test_real_predictors()
