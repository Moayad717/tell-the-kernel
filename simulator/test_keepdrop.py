"""Checks for keepdrop.py on the small tensor map of test_replay.py.

Run: python simulator/test_keepdrop.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keepdrop as kd  # noqa: E402
from test_replay import tmap  # noqa: E402


def test_keep_drop():
    with tempfile.TemporaryDirectory() as root:
        tm = tmap(root)
        # stream of 33 pages: 1 embedding row, attn_q (12), ffn_down (12), output (8)
        stream, units = kd.stream_units(tm, 32, 1, 'tensor')
        assert len(stream) == 33 and list(units[:3]) == [0, 1, 1] and units.max() == 3
        reads, peak, out, t = kd.replay(stream, units, 10, 0, c_page=1.0, b_page=2.0)
        assert reads == 33 - 10                        # every page outside the kept set, once per token
        assert out == 12 and peak == 10 + 12           # the whole ffn_down is in cache when it ends
        assert t == 33 * 1.0 + 23 * 2.0                # no fetch ahead: compute plus every read
        r2, _, _, t2 = kd.replay(stream, units, 10, 2, c_page=1.0, b_page=2.0)
        assert r2 == reads and t2 < t                  # fetch ahead overlaps reads with compute
        big = kd.keep_set(stream, units, 12, True)
        assert big == set(stream[1:13])                # the largest unit is kept first
        assert kd.keep_set(stream, units, 5, True) == set()
    print('ok  kept set, drop per unit, peak cache and fetch ahead timing')


if __name__ == '__main__':
    test_keep_drop()
