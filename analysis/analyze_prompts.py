#!/usr/bin/env python3
"""Part c of runner/sweep_lock_fraction.sh: four prompts on four more models, stock against K at 75%.
Applies the rules of experiments/hardware-evaluation/plans/prompts-more-models.md mechanically.

A run counts only if its card shows exit code 0 and a cold model file (at most 64 MiB cached), and, for
K, a lock of at least 90% of its budget. A difference counts only if the gap between two means is larger
than the larger of their two spreads (max - min).

usage: python3 analysis/analyze_prompts.py [--csv OUT.csv]
"""
import argparse
import csv
import os
import re
import statistics as st

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
DATA = os.environ.get('ROBUST_DATA', os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'data'))
DONE = os.path.join(DATA, 'sweep_prompts_done.txt')
MODELS = ['qwen3_1_7b', 'qwen35_4b', 'qwen3', 'qwen35_9b']
PROMPTS = ['p00', 'q1', 'q2', 'q3']
MAIN_STUDY = {'qwen3_1_7b': 1.61, 'qwen35_4b': 1.88, 'qwen3': 1.84, 'qwen35_9b': 1.67}  # K/S, model study, 5 runs


def model_mib(m):
    env = open(os.path.join(ROOT, 'shared', 'model_paths.env')).read()
    path = re.search(rf'^MODEL_{m}=(.*)$', env, re.M).group(1).strip()
    return os.path.getsize(path) // 1048576


def card(path):
    d = {}
    for line in open(path, errors='replace'):
        mm = re.match(r'^([A-Za-z_ .]+):\s*(.*)$', line)
        if mm:
            d[mm.group(1).strip()] = mm.group(2).strip()
    return d


def load():
    ok, bad = {}, {}
    for line in open(DONE):
        rep, kind, m, setting, prompt, status, run = line.split()[:7]
        key = (m, setting, prompt)
        why = None
        if status != 'ok' or run == 'none':
            why = 'failed'
        else:
            d = os.path.join(DATA, run)
            c = card(os.path.join(d, 'run_card.txt'))
            if c.get('exit_code') != '0' or c.get('tok_per_s', 'NA') == 'NA':
                why = 'exit'
            elif int(c.get('model_file_cached_before_mib', '9999')) > 64:
                why = 'not cold'
            elif setting.startswith('K'):
                want = model_mib(m) * 70 // 100 * 75 // 100
                got = re.findall(r'pin: locked \d+ ranges, (\d+)\.', open(os.path.join(d, 'output.txt'), errors='replace').read())
                if not got or int(got[-1]) < want * 9 // 10:
                    why = 'lock short'
        if why:
            bad.setdefault(key, []).append(f'{rep}:{why}')
        else:
            ok.setdefault(key, []).append(float(c['tok_per_s']))
    return ok, bad


def stats(t):
    return dict(n=len(t), mean=st.mean(t), spread=max(t) - min(t))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--csv')
    a = ap.parse_args()
    ok, bad = load()
    S = {k: stats(v) for k, v in ok.items()}
    rows = []
    print(f"{'model':11}{'prompt':7}{'stock':>8}{'K75':>8}{'x stock':>9}  K faster (spread rule)")
    for m in MODELS:
        for p in PROMPTS:
            s, k = S.get((m, 'S0', p)), S.get((m, 'K75', p))
            if not (s and k):
                print(f"{m:11}{p:7} missing: {bad.get((m, 'S0', p), [])} {bad.get((m, 'K75', p), [])}")
                continue
            faster = k['mean'] - s['mean'] > max(k['spread'], s['spread'])
            r = k['mean'] / s['mean']
            rows.append([m, p, s['n'], f"{s['mean']:.3f}", f"{s['spread']:.3f}", k['n'], f"{k['mean']:.3f}", f"{k['spread']:.3f}", f"{r:.3f}", faster])
            print(f"{m:11}{p:7}{s['mean']:>8.3f}{k['mean']:>8.3f}{r:>9.2f}  {faster}")
    print('\nRules (plan section 3):')
    c1 = [r for r in rows if not r[9]]
    print(f"  C1 K faster than stock for every model and prompt: {'held' if not c1 and len(rows) == 16 else 'missed'}"
          f" ({len(rows) - len(c1)} of {len(rows)} pairs)")
    n2 = tot = 0
    for m in MODELS:
        p00 = next((float(r[8]) for r in rows if r[0] == m and r[1] == 'p00'), None)
        for r in rows:
            if r[0] == m and r[1] != 'p00' and p00:
                tot += 1
                within = abs(float(r[8]) - p00) <= 0.2
                n2 += within
                if not within:
                    print(f"  C2 miss: {m} {r[1]} {float(r[8]):.2f} against p00 {p00:.2f}")
    print(f"  C2 speedup within 0.2 of the same model's p00: {n2} of {tot} (expected at least 10 of 12)")
    for m in MODELS:
        p00 = next((float(r[8]) for r in rows if r[0] == m and r[1] == 'p00'), None)
        if p00:
            print(f"  C3 {m}: p00 {p00:.2f} against model study {MAIN_STUDY[m]:.2f}: within 0.2 = {abs(p00 - MAIN_STUDY[m]) <= 0.2}")
    ratios = [float(r[8]) for r in rows]
    if ratios:
        print(f"\nAll {len(ratios)} model-prompt pairs: K is {min(ratios):.2f} to {max(ratios):.2f} times stock.")
    if a.csv:
        with open(a.csv, 'w', newline='') as f:
            w = csv.writer(f, lineterminator='\n')
            w.writerow(['model', 'prompt', 'n_s', 'stock_tok_s', 'stock_spread', 'n_k', 'k75_tok_s', 'k75_spread', 'x_stock', 'k_faster'])
            w.writerows(rows)


if __name__ == '__main__':
    main()
