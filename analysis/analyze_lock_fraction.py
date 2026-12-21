#!/usr/bin/env python3
"""Reads the official runs of runner/sweep_lock_fraction.sh and applies the decision rules of
experiments/hardware-evaluation/plans/lock-fraction-and-prompts.md, section 3 and 4, mechanically.

A difference counts only if the gap between two means is larger than the larger of their two
spreads (max - min). A run counts only if the card shows exit code 0, a cold model file, and (for
lock arms) a lock of at least 90% of its budget. At 85% a failed run is an expected outcome and is
reported as a failure, not dropped.

usage: python3 analysis/analyze_lock_fraction.py [--csv OUT.csv]
"""
import argparse
import csv
import os
import re
import statistics as st

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
DATA = os.environ.get('ROBUST_DATA', os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'data'))
SIZE = {'tinyllama': 637, 'qwen3_4b': 2381}
NTOK = {'tinyllama': 120, 'qwen3_4b': 60}
MAIN_STUDY = {'tinyllama': 1.82, 'qwen3_4b': 1.92}  # K against stock, 5 runs, 2026-12-07 model study


def card(path):
    d = {}
    for line in open(path, errors='replace'):
        m = re.match(r'^([A-Za-z_ .]+):\s*(.*)$', line)
        if m:
            d[m.group(1).strip()] = m.group(2).strip()
    return d


def load():
    ok, failed = {}, {}
    with open(os.path.join(DATA, 'sweep_lock_fraction_done.txt')) as f:
        for line in f:
            p = line.split()
            rep, kind, model, setting, prompt, status, run = p[0], p[1], p[2], p[3], p[4], p[5], p[6]
            key = (kind, model, setting, prompt)
            if status != 'ok' or run == 'none':
                failed.setdefault(key, []).append(rep)
                continue
            d = os.path.join(DATA, run)
            c = card(os.path.join(d, 'run_card.txt'))
            why = None
            if c.get('exit_code') != '0' or c.get('tok_per_s', 'NA') == 'NA':
                why = 'exit'
            elif int(c.get('model_file_cached_before_mib', '9999')) > 64:
                why = 'file not cold'
            elif setting.startswith('K'):
                cap = SIZE[model] * 70 // 100
                want = cap * int(setting[1:]) // 100
                m = re.findall(r'pin: locked \d+ ranges, (\d+)\.', open(os.path.join(d, 'output.txt'), errors='replace').read())
                if not m or int(m[-1]) < want * 9 // 10:
                    why = 'lock short'
            if why:
                failed.setdefault(key, []).append(rep + ':' + why)
                continue
            ok.setdefault(key, []).append(dict(tok=float(c['tok_per_s']), faults=int(c['major_faults'])))
    return ok, failed


def stats(rows):
    t = [r['tok'] for r in rows]
    return dict(n=len(t), mean=st.mean(t), spread=max(t) - min(t), faults=st.mean(r['faults'] for r in rows))


def cmp(a, b):
    gap = a['mean'] - b['mean']
    tol = max(a['spread'], b['spread'])
    return 'faster' if gap > tol else 'slower' if gap < -tol else 'same'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--csv')
    a = ap.parse_args()
    ok, failed = load()
    S = {k: stats(v) for k, v in ok.items()}
    out = []
    print('A. lock fraction (prompt p00)')
    print(f"{'model':10}{'setting':8}{'n':>2} {'tok/s':>7} {'min-max spread':>15} {'x stock':>8} {'faults/tok':>11}")
    for model in SIZE:
        base = S.get(('a', model, 'S0', 'p00'))
        for setting in ('S0', 'K25', 'K50', 'K75', 'K85'):
            s = S.get(('a', model, setting, 'p00'))
            if s:
                print(f"{model:10}{setting:8}{s['n']:>2} {s['mean']:>7.2f} {s['spread']:>15.2f} {s['mean'] / base['mean']:>8.2f} {s['faults'] / NTOK[model]:>11.0f}")
                out.append(['A', model, setting, 'p00', s['n'], f"{s['mean']:.3f}", f"{s['spread']:.3f}", f"{s['mean'] / base['mean']:.3f}"])
            elif ('a', model, setting, 'p00') in failed:
                print(f"{model:10}{setting:8} no valid run, failures: {failed[('a', model, setting, 'p00')]}")
    print('\nB. other prompts (K at 75% against stock)')
    print(f"{'model':10}{'prompt':7}{'stock':>7}{'K75':>7}{'x stock':>8}")
    for model in SIZE:
        for p in ('p00', 'q1', 'q2', 'q3'):
            kind = 'a' if p == 'p00' else 'b'
            s, k = S.get((kind, model, 'S0', p)), S.get((kind, model, 'K75', p))
            if s and k:
                print(f"{model:10}{p:7}{s['mean']:>7.2f}{k['mean']:>7.2f}{k['mean'] / s['mean']:>8.2f}")
                out.append(['B', model, 'K75', p, k['n'], f"{k['mean']:.3f}", f"{k['spread']:.3f}", f"{k['mean'] / s['mean']:.3f}"])

    print('\nExpected outcomes (run plan section 3):')
    for model in SIZE:
        g = lambda s: S.get(('a', model, s, 'p00'))
        if all(g(s) for s in ('K25', 'K50', 'K75')):
            print(f"  A1 {model}: 50 vs 25 '{cmp(g('K50'), g('K25'))}', 75 vs 50 '{cmp(g('K75'), g('K50'))}' (expected faster, faster)")
        if g('K75') and g('K85'):
            c = cmp(g('K85'), g('K75'))
            print(f"  A2 {model}: 85 vs 75 '{c}' (expected same or slower), failed runs at 85: {failed.get(('a', model, 'K85', 'p00'), [])}")
        elif g('K75'):
            print(f"  A2 {model}: 85% has no valid run, failures {failed.get(('a', model, 'K85', 'p00'), [])} (counts as expected)")
        if g('K75') and g('S0'):
            r = g('K75')['mean'] / g('S0')['mean']
            print(f"  A3 {model}: K75 against stock {r:.2f}, model study {MAIN_STUDY[model]:.2f}: within 0.15 = {abs(r - MAIN_STUDY[model]) <= 0.15}")
        p00 = g('K75')['mean'] / g('S0')['mean'] if g('K75') and g('S0') else None
        for p in ('q1', 'q2', 'q3'):
            s, k = S.get(('b', model, 'S0', p)), S.get(('b', model, 'K75', p))
            if s and k and p00:
                r = k['mean'] / s['mean']
                print(f"  B1 {model} {p}: K faster than stock '{cmp(k, s)}', B2 speedup {r:.2f} vs p00 {p00:.2f}: within 0.2 = {abs(r - p00) <= 0.2}")
    if a.csv:
        with open(a.csv, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['part', 'model', 'setting', 'prompt', 'n', 'tok_s_mean', 'tok_s_spread', 'speed_vs_stock'])
            w.writerows(out)


if __name__ == '__main__':
    main()
