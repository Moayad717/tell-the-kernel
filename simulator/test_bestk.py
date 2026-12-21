"""Checks for bestk.py on the small tensor map of test_replay.py.

Run: python simulator/test_bestk.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bestk as bk  # noqa: E402
import replay as rp  # noqa: E402
from test_replay import tmap  # noqa: E402


def test_pin_over():
    with tempfile.TemporaryDirectory() as root:
        tm = tmap(root)
        stream = rp.build_stream(tm, 32)                     # 33 pages
        n_pages = 41
        for k in (0, 10, 20):
            m = bk.PinOver(rp.LRU(24 - k, n_pages), stream[:k])
            reads = rp.run(m, stream, n_pages, 6, 2)[0]
            assert reads == 33 - k, (k, reads)               # LRU on a loop larger than its room reads all of it
            assert set(stream[:k]) <= m.resident()
        m = bk.PinOver(bk.model_for('lanes', 14, n_pages, 1, 'q=0.5,share=0.5'), stream[:10])
        assert rp.run(m, stream, n_pages, 6, 2)[0] <= 23     # the two-list model keeps some of the rest
    print('ok  pinned pages stay, the rest is read by the model under them')


if __name__ == '__main__':
    test_pin_over()
