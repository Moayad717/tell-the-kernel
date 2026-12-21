"""Checks for expert_predictors.py on routing built here.

Run: python analysis/test_expert_predictors.py
"""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import expert_predictors as ep  # noqa: E402


def run(e, use=None, co=None):
    n_layers = e.shape[1]
    ph = np.array(['prefill'] + ['decode'] * (len(e) - 1))
    use = np.zeros((n_layers, 64)) if use is None else use
    co = np.zeros((n_layers, 64, 64)) if co is None else co
    acc = ep.score_prompt(e, ph, n_layers, use, co, [8, 16], np.ones((n_layers, 64)), np.random.default_rng(0))
    return {n: {k: v[0] / v[1] for k, v in d.items()} for n, d in acc.items()}


def test_predictors():
    same = np.tile(np.arange(8), (6, 2, 1))                       # 6 tokens, 2 layers, always experts 0 to 7
    r = run(same)
    assert r['last token'][8] == 1.0 and r['most used here'][8] == 1.0 and r['next in order'][16] == 0.0
    shift = np.array([[np.arange(8) + 8 * t] * 2 for t in range(6)]) % 64   # next token uses the next 8 in the file
    r = run(shift)
    assert r['next in order'][8] == 1.0 and r['last token'][8] == 0.0
    use = np.zeros((2, 64))
    use[:, 40:48] = 5
    r = run(np.tile(np.arange(40, 48), (6, 2, 1)), use=use)
    assert r['most used'][8] == 1.0                               # counts from other prompts
    co = np.zeros((2, 64, 64))
    co[1][np.ix_(np.arange(8), np.arange(50, 58))] = 1            # layer 0 experts 0 to 7 go with 50 to 57 in layer 1
    e = np.zeros((6, 2, 8), dtype=int)
    e[:, 0], e[:, 1] = np.arange(8), np.arange(50, 58)
    use = np.zeros((2, 64))
    use[0, 56:64] = 5                                             # layer 0 falls back to use counts, all misses
    r = run(e, use=use, co=co)
    assert r['previous layer'][8] == 0.5                          # layer 1 all hits, layer 0 none
    print('ok  last token, next in order, most used and previous layer rank the experts as built')


if __name__ == '__main__':
    test_predictors()
