"""Checks for simulator v0. Run with: python simulator/test_sim_v0.py"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from sim_v0 import lru, pin, opt, partial, run  # noqa: E402


def test_fits_no_faults_after_load():
    for f in (lru, pin, opt):
        faults = f(50, 50, 5)
        assert faults[0] == 50
        assert faults[1:] == [0, 0, 0, 0]


def test_lru_misses_everything_when_short():
    # one page short is enough for lru to miss every page
    faults = lru(50, 49, 5)
    assert faults[1:] == [50, 50, 50, 50]


def test_pin_reads_only_unpinned():
    # 40 slots: 39 pinned, 1 for streaming, 11 pages come from disk
    faults = pin(50, 40, 5)
    assert faults[1:] == [11, 11, 11, 11]


def test_opt_not_worse_than_pin():
    for cap in (10, 25, 40, 49):
        o = sum(opt(50, cap, 6)[1:])
        p = sum(pin(50, cap, 6)[1:])
        assert o <= p


def test_partial_between_pin_and_lru():
    # 40 slots, half kept: 20 pages stay, 30 come from disk
    faults = partial(50, 40, 5, frac=0.5)
    assert faults[1:] == [30, 30, 30, 30]
    assert partial(50, 40, 5, frac=1.0)[1:] == pin(50, 40, 5)[1:]


def test_run_columns():
    rows = run(100, 1024, [80], 3, ["lru"])
    r = rows[0]
    assert r["n_pages"] == 100
    assert r["missing_mib"] == 20
    assert r["read_mib_per_token"] == 100
    assert r["amplification"] == 5.0


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print("ok", t.__name__)
    print(f"{len(tests)} passed")
