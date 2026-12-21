"""Checks for runlib on the pilot sweep data. Run with: python analysis/test_runlib.py"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from runlib import load_experiment, summarize, model_from_run_id  # noqa: E402


def test_model_name():
    rid = "20261010_032436_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap80_file_r1"
    assert model_from_run_id(rid) == "tinyllama-1.1b-chat-v1.0.Q4_K_M"


def test_tokens_and_read():
    runs = load_experiment("pilot-cap-sweep")
    assert set(runs["n_tokens"]) == {200}
    assert runs["read_mib"].notna().all()
    # read_mib and time.txt agree on the runs that have both
    both = runs[runs["read_source"] == "read_mib"]
    assert ((both["read_mib"] - both["fs_read_mib"]).abs() < 20).all()


def test_file_mode_amplification():
    s = summarize(load_experiment("pilot-cap-sweep"))
    row = s[(s["mode"] == "file") & (s["cap"] == "80")].iloc[0]
    assert abs(row["missing_mib"] - 108) < 1
    assert 3.2 < row["amplification"] < 3.4


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print("ok", t.__name__)
    print(f"{len(tests)} passed")
