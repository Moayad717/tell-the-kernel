#!/usr/bin/env python3
"""Output identity on the Pi runs: every run of a model (S and K, all repetitions) must print the
same text, because the lock changes only which pages stay in memory, not what is computed.

  check_outputs.py [DATA_DIR]     default: data/ next to this file (copied back from the Pi)

Run folders are named <date>_<time>_pi4_<model>_<arm>_r<rep>; folders under data/interrupted are skipped.
Prints one line per model and exits 1 if any model has more than one distinct output.
"""
import collections
import os
import re
import sys

here = os.path.dirname(os.path.abspath(__file__))
data = sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "data")
pat = re.compile(r"^\d{8}_\d{6}_pi4_(.+)_(S|K)_r(\d+)$")
texts = collections.defaultdict(dict)
for d in sorted(os.listdir(data)):
    m = pat.match(d)
    p = os.path.join(data, d, "output.txt")
    if m and os.path.exists(p):
        texts[m.group(1)][f"{m.group(2)}{m.group(3)}"] = open(p, encoding="utf-8", errors="replace").read()

bad = False
for model, runs in sorted(texts.items()):
    distinct = set(runs.values())
    ok = len(distinct) == 1
    bad |= not ok
    print(f"{model}: {len(runs)} runs ({', '.join(sorted(runs))}): "
          f"{'all identical' if ok else f'{len(distinct)} different outputs, CHECK'}")
sys.exit(1 if bad else 0)
