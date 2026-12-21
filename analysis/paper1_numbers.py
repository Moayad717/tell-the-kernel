#!/usr/bin/env python3
"""Recomputes the run-based numbers of Paper 1 from the raw runs.csv files.

Which runs count is written down here, once, so a number in the paper can be
traced to run ids and not to a sentence in a report. Prints mean, min, max and
n for every setting. Fails loudly if a selection matches no run.

Not covered here (computed by their own scripts from page traces and replays,
see the phase reports): kept sets, wasted reads, the optimal-policy replays,
expert eviction atomicity and the group replays.

Run: python3 analysis/paper1_numbers.py
"""

import csv
import os
import re
import statistics

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')


def load(phase):
    with open(os.path.join(ROOT, 'experiments', phase, 'results', 'runs.csv'), encoding='utf-8') as f:
        return [r for r in csv.DictReader(f) if r['tag'] == 'official']


def show(label, rows, ids=False):
    if not rows:
        raise SystemExit(f'no run matches: {label}')
    speed = [float(r['tok_per_s']) for r in rows]
    line = f'  {label:<46} n={len(rows):<2} mean {statistics.mean(speed):6.2f}  min {min(speed):6.2f}  max {max(speed):6.2f} tok/s'
    reads = [float(r['read_mib']) / float(r['n_tokens']) for r in rows if r.get('read_mib') not in (None, '', 'NA')]
    if reads:
        line += f'   total read/n_tokens {statistics.mean(reads):7.1f} MiB'
    print(line)
    if ids:
        for r in rows:
            print('      ', r['run_id'])
    return statistics.mean(speed)


def pick(rows, model, cap, pin=None, mode='file', **eq):
    out = []
    for r in rows:
        if model not in r['run_id'] or r['mode'] != mode or r['cap_mib'] != str(cap):
            continue
        if pin is not None and int(r.get('pin_mib') or 0) != pin:
            continue
        if any((r.get(k) or '0') != v for k, v in eq.items()):
            continue
        out.append(r)
    return out


def between(rows, first, last):
    """Runs whose time stamp (the start of the run id) lies in [first, last]."""
    return [r for r in rows if first <= re.match(r'\d{8}_\d{6}', r['run_id']).group() <= last]


def main():
    p1, p3, p4, p5 = load('cliff-and-amplification'), load('simple-fixes'), load('watcher-accounting'), load('hardware-evaluation')

    print('1. The cliff, Qwen3-8B, file mode (the cliff study), no CPU stress')
    full = show('cap 5072 MiB', pick(p1, 'Qwen3-8B', 5072, nice='0', stress='0'))
    tight = show('cap 4071 MiB', pick(p1, 'Qwen3-8B', 4071, nice='0', stress='0'))
    show('cap 3070 MiB', pick(p1, 'Qwen3-8B', 3070, nice='0', stress='0'))
    print(f'  -> speed lost at 4071 MiB: {100 * (1 - tight / full):.0f}%')

    print('\n2. Pinning in order of use (the simple-fixes study)')
    for model, cap, pins in [('tinyllama', 577, (0, 144, 289, 433)), ('tinyllama', 450, (0, 45, 113, 225, 338)),
                             ('tinyllama', 322, (0, 80, 161, 242)), ('Qwen3-4B', 2140, (0, 1070, 1605)),
                             ('Qwen3-4B', 1622, (0, 811, 1216))]:
        base = None
        for pin in pins:
            rows = pick(p3, model, cap, pin=pin)
            # The simple-fixes study sweep is the 120-token runs from 2026-10-27 on. Two earlier
            # unpinned dev-day runs at some caps are tagged official too.
            if model == 'tinyllama':
                rows = between(rows, '20261027_000000', '20261028_235959')
            speed = show(f'{model} cap {cap} pin {pin}', rows)
            if pin == 0:
                base = speed
            elif pin == pins[-1]:
                print(f'  -> {speed / base:.2f} times unpinned')

    print('\n3. TinyLlama, 450 MiB, 381 MiB pinned: pin alone against drop-behind (the watcher study)')
    pin = show('pin alone (same day, after the cgroup fix)',
               between(pick(p4, 'tinyllama', 450, pin=381), '20261101_054347', '20261101_054610'), ids=True)
    plain = show('watcher + pin, watcher in cgroup',
                 between(pick(p4, 'tinyllama', 450, pin=381), '20261101_232237', '20261101_232457'), ids=True)
    show('same, adaptive window', between(pick(p4, 'tinyllama', 450, pin=381), '20261101_232940', '20261101_233200'))
    show('watcher alone, nothing pinned, in cgroup',
         between(pick(p4, 'tinyllama', 450, pin=0), '20261101_053751', '20261101_054231'))
    print(f'  -> watcher against pin alone: {100 * (plain / pin - 1):+.0f}%')
    print('  (read/n_tokens here is the MODEL process only, add watcher_read_mib from the run cards)')

    print('\n4. OLMoE, 1254 MiB: pinning in order of use hurts (the hardware evaluation)')
    base = show('no pin', pick(p5, 'OLMoE', 1254, pin=0))
    for size in (314, 627, 940):
        speed = show(f'pin {size} MiB', pick(p5, 'OLMoE', 1254, pin=size))
        print(f'  -> {speed / base:.2f} times unpinned')


if __name__ == '__main__':
    main()
