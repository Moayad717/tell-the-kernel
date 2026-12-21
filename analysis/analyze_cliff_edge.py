#!/usr/bin/env python3
"""Where the cliff starts: runner/sweep_cliff_edge.sh, rules of experiments/hardware-evaluation/plans/cliff-edge.md.

A run counts only if its card shows exit code 0 and a cold model file (at most 64 MiB cached), and, for K, a lock
of at least 90% of its budget. A difference counts only if the gap between two means is larger than the larger of
their two spreads (max - min).

Read per token is computed as in Table 1 (analysis/runlib.py): (read_mib - load) / n_tokens, where the load is
the median read of this session's stock runs at 100% (nothing missing). Missing = peak - cap, with the peaks of
cliff-and-amplification/results/amplification.csv (TinyLlama 685 MiB, Qwen3-8B 5,004 MiB).

Writes experiments/hardware-evaluation/results/cliff_edge.md and cliff_edge.csv.
usage: python3 analysis/analyze_cliff_edge.py
"""
import csv
import os
import re
import statistics as st

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
DATA = os.environ.get('ROBUST_DATA', os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'data'))
RES = os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'results')
DONE = os.path.join(DATA, 'sweep_cliff_edge_done.txt')
PEAK = {'tinyllama': 685, 'qwen3': 5004}
NAME = {'tinyllama': 'TinyLlama', 'qwen3': 'Qwen3-8B'}
# the old figure: stock speed as a share of speed at 100%, file mode, official, Oct 2026 (kernel 7.0.0-38)
OLD = {'tinyllama': {80: 4.8, 60: 4.0, 40: 3.3}, 'qwen3': {80: 6.1, 60: 4.5}}
AMP80 = {'tinyllama': 3.28, 'qwen3': 2.68}  # Table 1, 80% cap


def card(path):
    d = {}
    for line in open(path, errors='replace'):
        m = re.match(r'^([A-Za-z_ .]+):\s*(.*)$', line)
        if m:
            d[m.group(1).strip()] = m.group(2).strip()
    return d


def load():
    runs, bad = [], []
    for line in open(DONE):
        rep, m, arm, pct, status, run = line.split()[:6]
        d = os.path.join(DATA, run)
        c = card(os.path.join(d, 'run_card.txt'))
        ok = c.get('exit_code') == '0' and c.get('tok_per_s', 'NA') != 'NA'
        cached = c.get('model_file_cached_before_mib', 'NA')
        ok = ok and cached != 'NA' and int(cached) <= 64
        if ok and arm == 'K':
            out = open(os.path.join(d, 'output.txt'), errors='replace').read()
            lk = re.findall(r'pin: locked \d+ ranges, ([\d.]+) MiB \(requested ([\d.]+)', out)
            ok = bool(lk) and float(lk[-1][0]) >= 0.9 * float(lk[-1][1])
        r = {'rep': int(rep), 'model': m, 'arm': arm, 'pct': int(pct), 'run': run,
             'tok_s': float(c.get('tok_per_s', 'nan')), 'read_mib': float(c.get('read_mib', 'nan').replace('NA', 'nan')),
             'n': int(c.get('n_tokens', 0)), 'cap_mib': int(c.get('cap_mib', 0)), 'faults': int(c.get('major_faults', 0) or 0)}
        (runs if ok else bad).append(r)
    return runs, bad


def main():
    runs, bad = load()
    out_rows, lines = [], ['# Where the cliff starts (plan `plans/cliff-edge.md`)', '',
                           f'{len(runs)} runs counted, {len(bad)} rejected by the rules. Mean of the repetitions, spread = max - min.', '']
    verdict = []
    for m in ('tinyllama', 'qwen3'):
        rs = [r for r in runs if r['model'] == m]
        if not rs:
            continue
        g = {}
        for r in rs:
            g.setdefault((r['arm'], r['pct']), []).append(r)
        base = st.mean(r['tok_s'] for r in g[('S', 100)])
        load_mib = st.median(r['read_mib'] for r in g[('S', 100)])
        lines += [f'## {NAME[m]}', '', f'Speed at 100%: {base:.2f} tok/s. Load (median read at 100%): {load_mib:.0f} MiB.', '',
                  '| Cap | Cap MiB | Arm | runs | tok/s | spread | % of 100% | read/token MiB | missing MiB | amplification | K / S |',
                  '|---|---|---|---|---|---|---|---|---|---|---|']
        stat = {}
        for (arm, pct) in sorted(g, key=lambda k: (-k[1], k[0] != 'S')):  # S first, so K / S can be filled
            v = g[(arm, pct)]
            t = [r['tok_s'] for r in v]
            mean, spread = st.mean(t), max(t) - min(t)
            rpt = st.mean((r['read_mib'] - load_mib) / r['n'] for r in v if r['read_mib'] == r['read_mib'])  # NaN: read counter missed the run
            miss = PEAK[m] - v[0]['cap_mib']
            amp = rpt / miss if miss > 0 else None
            stat[(arm, pct)] = (mean, spread, rpt, amp)
            ks = ''
            if arm == 'K' and ('S', pct) in stat:
                ks = f'{mean / stat[("S", pct)][0]:.2f}'
            lines.append(f'| {pct}% | {v[0]["cap_mib"]} | {arm} | {len(v)} | {mean:.2f} | {spread:.2f} | {100 * mean / base:.1f} | '
                         f'{rpt:.0f} | {miss if miss > 0 else "none"} | {"" if amp is None else f"{amp:.2f}"} | {ks} |')
            out_rows.append({'model': m, 'arm': arm, 'cap_pct': pct, 'cap_mib': v[0]['cap_mib'], 'runs': len(v),
                             'tok_s': round(mean, 4), 'tok_min': min(t), 'tok_max': max(t),
                             'pct_of_100': round(100 * mean / base, 2), 'read_per_tok_mib': round(rpt, 1),
                             'missing_mib': miss if miss > 0 else '', 'amplification': '' if amp is None else round(amp, 3)})
        lines.append('')

        def faster(a, b):  # mean of a above mean of b by more than the larger spread
            return stat[a][0] - stat[b][0] > max(stat[a][1], stat[b][1])

        s95 = stat.get(('S', 95))
        if s95:
            verdict.append(f'E1 {NAME[m]}: 95% keeps {100 * s95[0] / base:.1f}% of the 100% speed (expected under 50): '
                           f'{"held" if s95[0] < base / 2 else "missed"}')
        steps = [(a, b) for a, b in ((95, 90), (90, 85)) if ('S', a) in stat and ('S', b) in stat]
        held = [faster(('S', a), ('S', b)) for a, b in steps]
        verdict.append(f'E2 {NAME[m]}: speed falls at each 5-point step by the spread rule: '
                       + ', '.join(f'{a}>{b} {"yes" if h else "no"}' for (a, b), h in zip(steps, held))
                       + f' ({"held" if all(held) else "missed"})')
        a90 = stat.get(('S', 90), (0, 0, 0, None))[3]
        if a90 is not None:
            verdict.append(f'E3 {NAME[m]}: amplification at 90% {a90:.2f} (expected above 3 and above the 80% figure {AMP80[m]}): '
                           f'{"held" if a90 > 3 and a90 > AMP80[m] else "missed"}')
        for pct, old in OLD[m].items():
            if ('S', pct) in stat:
                now = 100 * stat[('S', pct)][0] / base
                verdict.append(f'E4 {NAME[m]} {pct}%: {now:.1f}% of the 100% speed now, {old}% in October '
                               f'(within 2 points: {"held" if abs(now - old) <= 2 else "missed"})')
        for pct in (95, 90, 85):
            if ('K', pct) in stat and ('S', pct) in stat:
                verdict.append(f'E5 {NAME[m]} {pct}%: K {stat[("K", pct)][0]:.2f} against S {stat[("S", pct)][0]:.2f} tok/s, '
                               f'{stat[("K", pct)][0] / stat[("S", pct)][0]:.2f} times: {"held" if faster(("K", pct), ("S", pct)) else "missed"}')
    lines += ['## Against the expectations (plan section 3)', ''] + [f'- {v}' for v in verdict]
    if bad:
        lines += ['', 'Rejected runs: ' + ', '.join(r['run'] for r in bad)]
    os.makedirs(RES, exist_ok=True)
    open(os.path.join(RES, 'cliff_edge.md'), 'w').write('\n'.join(lines) + '\n')
    if out_rows:
        with open(os.path.join(RES, 'cliff_edge.csv'), 'w', newline='') as f:
            w = csv.DictWriter(f, fieldnames=list(out_rows[0]))
            w.writeheader()
            w.writerows(out_rows)
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
