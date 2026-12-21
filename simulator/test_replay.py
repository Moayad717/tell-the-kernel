"""Checks for replay.py on a small tensor map built here.

Run: python simulator/test_replay.py
"""

import csv
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import replay as rp  # noqa: E402

MODEL = 'test-model.gguf'
K = 32 * 1024


def tmap(root):
    # file order: output, blk.1.ffn_down, blk.0.attn_q, token_embd. Use order: embd, blk.0, blk.1, output
    rows = [('output.weight', '', 0, 8 * K), ('blk.1.ffn_down.weight', 1, 8 * K, 12 * K),
            ('blk.0.attn_q.weight', 0, 20 * K, 12 * K), ('token_embd.weight', '', 32 * K, 8 * K)]
    with open(os.path.join(root, 'tensor_map_test.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['model', 'tensor', 'layer', 'file_offset', 'length', 'dtype', 'shape'])
        for name, layer, off, ln in rows:
            w.writerow([MODEL, name, layer, off, ln, 'F32', '1'])
    return rp.pagetrace.load_tensor_map(root, MODEL)


def test_stream_order():
    with tempfile.TemporaryDirectory() as root:
        tm = tmap(root)
        s = rp.build_stream(tm, 32)
        assert s == [32, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19,
                     0, 1, 2, 3, 4, 5, 6, 7], s
        s3 = rp.build_stream(tm, 32, threads=3)
        assert s3[1:5] == [20, 24, 28, 21] and sorted(s3) == sorted(s)
    print('ok  stream follows the order of use, one embedding page, threads interleave')


def test_loop_limits():
    with tempfile.TemporaryDirectory() as root:
        tm = tmap(root)
        s = rp.build_stream(tm, 32)
        n = 40
        for model in (rp.LRU(len(s), n), rp.MGLRU(len(s), n), rp.MGLRU(len(s), n, high_zone=0.5)):
            r, k, h = rp.run(model, s, n, tokens=6, steady_from=2)
            assert r == 0 and k == len(s), (type(model).__name__, r, k)
        for model in (rp.LRU(len(s) - 4, n), rp.MGLRU(len(s) - 4, n)):
            r, k, h = rp.run(model, s, n, tokens=6, steady_from=2)
            assert r == len(s) and k == 0, (type(model).__name__, r, k)
    print('ok  a loop that fits is never reread, a loop just too big is reread in full')


def test_zone_order():
    # two zones, one generation to evict from: the high zone list goes first
    m = rp.MGLRU(4, 10, high_zone=0.5)
    m.zone[0], m.zone[1], m.zone[2] = 1, 0, 1
    for p in (0, 1, 2):
        m._put(p, 0)
    m.size = 3
    m._evict_one()
    assert m.gen[1] == -1 and m.gen[0] == 0 and m.gen[2] == 0
    assert rp.make_model('mglru_zones_addr', 10, 40, 32, 4, 256).la == 0
    print('ok  eviction empties the high zone of the oldest generation first')


def test_lanes():
    # 100 pages in a loop, lists of 30 and 30: with q 0.5 every page misses, each list evicts
    # a page about 60 pages after its use
    s = list(range(100))
    m = rp.make_model('lanes:q=0.5,share=0.5', 60, 100, 32, 1, 0)
    ages = []
    r, k, h = rp.run(m, s, 100, tokens=40, steady_from=10, ages=ages)
    assert r == 100 and k == 0 and abs(sum(ages) / len(ages) - 60) < 3, (r, k, sum(ages) / len(ages))
    # a list with room for all its pages keeps them: share 0.9 of 95 pages, q 0.5
    m = rp.make_model('lanes:q=0.5,share=0.9', 95, 100, 32, 1, 0)
    r, k, h = rp.run(m, s, 100, tokens=60, steady_from=40)
    assert k > 30, k
    print('ok  two lists: equal pressure rereads everything, a roomy list keeps its pages')


def test_opt_and_pin():
    s = list(range(100))
    r, k, h = rp.run(rp.OPT(60, 100), s, 100, tokens=20, steady_from=5)
    assert abs(r - 41) <= 1, r                       # a loop of 100 through 60 slots: 40 misses plus one
    rp.make_model.stream = list(reversed(s))           # order of use is the reverse of the file
    m = rp.make_model('pin:k=1.875,order=use', 70, 100, 32, 1, 0)      # 60 pages of 32 KiB
    assert m.pinned == set(range(99, 39, -1)) and rp.make_model('pin:k=1.875,order=file', 70, 100, 32, 1, 0).pinned == set(range(60))
    r, k, h = rp.run(m, rp.make_model.stream, 100, tokens=6, steady_from=2)
    assert r == 40, r                                 # the other 40 pages thrash in 10 slots
    print('ok  optimal policy reads the loop minus the cache, pinning picks file or use order')


def test_pinopt():
    s = list(range(100))
    m = rp.PinOPT(60, 100, s[:20])                    # 20 kept, 40 slots for the other 80 pages
    r, k, h = rp.run(m, s, 100, tokens=20, steady_from=5)
    assert abs(r - 41) <= 1, r                        # same as OPT: keeping part of a loop costs nothing
    assert set(s[:20]) <= m.resident()
    rp.make_model.stream = s
    assert rp.make_model('pinopt:k=0.625,order=use', 60, 100, 32, 1, 0).pinned == set(range(20))
    print('ok  optimal policy with a fixed kept set')


def test_dropbehind():
    import dropbehind as db
    s = list(range(100))
    for ahead in (0, 5):
        r, k, h = rp.run(db.DropBehind(60, 100, s, ahead=ahead), s, 100, tokens=20, steady_from=5)
        assert 40 <= r <= 41 + ahead, (ahead, r)         # the optimal reads, plus at most the pages held ahead
    r, k, h = rp.run(db.DropBehind(60, 100, s, batch=10), s, 100, tokens=20, steady_from=5)
    assert 41 <= r <= 52, r                              # dropping in batches costs a few pages
    print('ok  drop behind reads the loop minus the cache, fetch ahead adds little')


if __name__ == '__main__':
    test_stream_order()
    test_loop_limits()
    test_zone_order()
    test_lanes()
    test_opt_and_pin()
    test_pinopt()
    test_dropbehind()
