#!/usr/bin/env python3
"""The lock against a bounded-cache bypass, and the kernel-side arms: runner/sweep_bounded_cache.sh,
rules and predictions of experiments/bounded-cache/plan.md (Y1-Y6, Z1-Z5, D1-D4, F1-F4, P1-P4, Q1-Q2).

A run counts only if it is listed in a done file, its card shows exit code 0, no OOM kill, a cold model file
(at most 64 MiB cached) and, for arms that lock, a lock of at least 90% of the request. A difference counts only
if the gap between two means is larger than the larger of their two spreads (max - min).

Read per decode token:
- page-cache arms (S, K, KH, KD, KDS): mean of per_token.csv bytes_read over the decode tokens (the recorder's
  page-cache counter, load and prefill left out);
- B: the code's own count, streamed MiB per full pass over the layers (+ embedding rows). The recorder cannot
  see direct I/O. As a
  cross-check (Y3), the run's /proc read_bytes is compared with the code's total (resident + stream + rows).

Text: the generated text (stdout) of every run is compared with the stock run of the same model and prompt.

Writes experiments/bounded-cache/results/bounded_cache.md and bounded_cache.csv.
usage: python3 analysis/analyze_bounded_cache.py
"""
import csv
import os
import re
import statistics as st

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
EXP = os.path.join(ROOT, 'experiments', 'bounded-cache')
DATA = os.path.join(EXP, 'data')
RES = os.path.join(EXP, 'results')
DONE = {'p00': ['sweep_done.txt', 'sweep_more_models_done.txt'], 'q1': ['sweep_prompt_done.txt']}
NAME = {'tinyllama': 'TinyLlama', 'qwen3_1_7b': 'Qwen3-1.7B', 'qwen3_4b': 'Qwen3-4B', 'qwen35_4b': 'Qwen3.5-4B',
        'qwen3': 'Qwen3-8B', 'qwen35_9b': 'Qwen3.5-9B'}
ORDER = ['tinyllama', 'qwen3_1_7b', 'qwen3_4b', 'qwen35_4b', 'qwen3', 'qwen35_9b']
CORE, MORE = ['tinyllama', 'qwen3'], ['qwen3_1_7b', 'qwen3_4b', 'qwen35_4b', 'qwen35_9b']
ARMS = ['S', 'K', 'KH', 'KD', 'KDS', 'B']
TS = re.compile(r'^\d+\.\d+\.\d+\.\d+ [IWED] ')


def card(path):
    d = {}
    for line in open(path, errors='replace'):
        m = re.match(r'^([A-Za-z_ .]+):\s*(.*)$', line)
        if m and m.group(1).strip() not in d:
            d[m.group(1).strip()] = m.group(2).strip()
    return d


def text(path):
    """The generated text: stdout lines between the generate header and the perf print."""
    out, on = [], False
    for line in open(path, errors='replace'):
        if not on:
            if 'generate: n_ctx' in line:
                on = True
            continue
        if 'common_perf_print' in line:
            break
        if TS.match(line):
            continue
        out.append(line)
    return ''.join(out).strip()


def report(path, key, field=None):
    for line in open(path, errors='replace'):
        if line.startswith(key + ' ') and (field is None or f' {field} ' in line):
            return dict(zip(*[iter(line.split()[1:])] * 2))
    return None


def decode_read(path):
    rows = [r for r in csv.DictReader(open(path)) if r['phase'] == 'decode']
    return st.mean(int(r['bytes_read']) for r in rows) / 1048576 if rows else None


def load_runs():
    runs, problems = [], []
    for prompt, files in DONE.items():
        for f in files:
            for line in open(os.path.join(DATA, f)):
                rep, m, arm, rid = line.split()
                d = os.path.join(DATA, rid)
                c = card(os.path.join(d, 'run_card.txt'))
                out = os.path.join(d, 'output.txt')
                r = {'model': m, 'arm': arm, 'prompt': prompt, 'rep': int(rep), 'run_id': rid,
                     'tok_s': float(c['tok_per_s']), 'exit': c['exit_code'], 'oom': c.get('oom_kill', 'NA'),
                     'peak': c.get('memory_peak_mib', 'NA'), 'cap': int(c['cap_mib']),
                     'cached': int(c['model_file_cached_before_mib']), 'read_mib': c['read_mib'],
                     'n_tokens': int(c['n_tokens']), 'text': text(out), 'ok': True}
                if r['exit'] != '0' or r['oom'] not in ('0', 'NA') or r['cached'] > 64:
                    r['ok'] = False
                    problems.append(f"{rid}: exit {r['exit']} oom {r['oom']} cached {r['cached']}")
                lock = next((l for l in open(out, errors='replace') if 'pin: locked' in l), None)
                if arm in ('K', 'KH', 'KD', 'KDS'):
                    g = re.search(r'locked \d+ ranges, ([\d.]+) MiB \(requested ([\d.]+) MiB\)', lock or '')
                    if not g or float(g.group(1)) < 0.9 * float(g.group(2)):
                        r['ok'] = False
                        problems.append(f'{rid}: lock short or missing')
                if arm == 'B':
                    b = report(out, 'bc:', 'io_errors')
                    # stream per pass = stream_mib / (unit_loads / stream_units). The code's own
                    # decode_stream_mib_per_token is 0 when token_embd is resident (tied models): it marks a
                    # decode graph from the token_embd row read, which then never happens. Per pass agrees with it
                    # within 0.2% where both exist.
                    passes = int(b['unit_loads']) / int(b['stream_units'])
                    r['read_tok'] = float(b['stream_mib']) / passes + float(b['rows_mib']) / passes
                    r['code_total'] = float(b['resident_mib']) + float(b['stream_mib']) + float(b['rows_mib'])
                    r['wait_ms'] = float(b['decode_wait_ms_per_token'])
                    if b['io_errors'] != '0' or b['short_reads'] != '0':
                        r['ok'] = False
                        problems.append(f'{rid}: bc io_errors {b["io_errors"]} short_reads {b["short_reads"]}')
                else:
                    r['read_tok'] = decode_read(os.path.join(d, 'per_token.csv'))
                if arm in ('KD', 'KDS'):
                    k = report(out, 'kd:', 'hint_errors')
                    drop = next((l.split()[2] for l in open(out, errors='replace') if l.startswith('kd: drop')), '')
                    if k is None or k['hint_errors'] != '0' or k['drop_errors'] != '0':
                        r['ok'] = False
                        problems.append(f'{rid}: kd errors')
                    if (arm == 'KDS') != (drop == 'PAGEOUT'):
                        r['ok'] = False
                        problems.append(f'{rid}: wrong drop {drop}')
                if arm == 'KH':
                    h = report(out, 'dh:', 'madvise_errors')
                    if h is None or h['madvise_errors'] != '0':
                        r['ok'] = False
                        problems.append(f'{rid}: dh errors')
                runs.append(r)
    return runs, problems


def sharing():
    out = []
    for line in open(os.path.join(DATA, 'sharing_done.txt')):
        rep, arm, rid = line.split()
        c = card(os.path.join(DATA, 'sharing', rid, 'run_card.txt'))
        f = lambda k: float(c[k]) if c.get(k) not in (None, '', 'NA') else None
        out.append({'arm': arm, 'rep': int(rep), 'run_id': rid, 'a': f('a_tok_per_s'), 'b': f('b_tok_per_s'),
                    'a_exit': c['a_exit'], 'b_exit': c['b_exit'], 'peak': c['memory_peak_mib'], 'oom': c['oom_kill'],
                    'equal': c['texts_equal'], 'read': [f('a_read_mib'), f('b_read_mib')]})
    return out


def stats(xs):
    xs = [x for x in xs if x is not None]
    return (st.mean(xs), max(xs) - min(xs), len(xs)) if xs else (None, None, 0)


def beyond(a, b):
    """mean a above mean b by more than the larger spread"""
    return a[0] - b[0] > max(a[1], b[1])


def main():
    runs, problems = load_runs()
    good = [r for r in runs if r['ok']]
    ref = {(r['model'], r['prompt']): r['text'] for r in good if r['arm'] == 'S' and r['rep'] == 1}
    for r in good:
        r['same'] = r['text'] == ref[(r['model'], r['prompt'])]
    S = {}
    for r in good:
        S.setdefault((r['model'], r['prompt'], r['arm']), []).append(r)
    T = {k: stats([r['tok_s'] for r in v]) for k, v in S.items()}
    RD = {k: stats([r['read_tok'] for r in v]) for k, v in S.items()}
    allsame = lambda m, p, a: all(r['same'] for r in S.get((m, p, a), [])) and bool(S.get((m, p, a)))
    ratio = lambda m, a, b, p='p00': T[(m, p, a)][0] / T[(m, p, b)][0]
    os.makedirs(RES, exist_ok=True)

    with open(os.path.join(RES, 'bounded_cache.csv'), 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['model', 'prompt', 'arm', 'n', 'tok_s_mean', 'tok_s_spread', 'read_mib_per_decode_token', 'text_same_as_S'])
        for (m, p, a), v in sorted(S.items(), key=lambda kv: (kv[0][1], ORDER.index(kv[0][0]), ARMS.index(kv[0][2]))):
            w.writerow([m, p, a, T[(m, p, a)][2], f'{T[(m, p, a)][0]:.3f}', f'{T[(m, p, a)][1]:.3f}',
                        f'{RD[(m, p, a)][0]:.0f}' if RD[(m, p, a)][0] else 'NA', allsame(m, p, a)])

    L = []
    L.append('# The lock against a bounded-cache bypass, and the kernel-side arms\n')
    L.append('Written by `analysis/analyze_bounded_cache.py` from `experiments/bounded-cache/data/` (plan: `experiments/bounded-cache/plan.md`). '
             f'{len(good)} of {len(runs)} single-process runs counted, 3 reps, kernel 7.0.0-48, cap 70% of the file.\n')
    if problems:
        L.append('Runs not counted:\n')
        L += [f'- {p}' for p in problems]
        L.append('')
    for p, title in (('p00', 'First prompt (p00)'), ('q1', 'Second prompt (q1)')):
        L.append(f'## {title}: tokens per second, mean (spread)\n')
        arms = [a for a in ARMS if any((m, p, a) in T for m in ORDER)]
        L.append('| Model | ' + ' | '.join(arms) + ' | KD / K | KD / B | KD / S |')
        L.append('|---' * (len(arms) + 4) + '|')
        for m in ORDER:
            if (m, p, 'S') not in T:
                continue
            cells = [f'{T[(m, p, a)][0]:.2f} ({T[(m, p, a)][1]:.2f})' if (m, p, a) in T else '' for a in arms]
            L.append(f'| {NAME[m]} | ' + ' | '.join(cells) +
                     f' | {ratio(m, "KD", "K", p):.2f} | {ratio(m, "KD", "B", p):.2f} | {ratio(m, "KD", "S", p):.2f} |')
        L.append('')
        L.append(f'Read per decode token (MiB), and text identical to stock in every run (yes/no):\n')
        L.append('| Model | ' + ' | '.join(arms) + ' |')
        L.append('|---' * (len(arms) + 1) + '|')
        for m in ORDER:
            if (m, p, 'S') not in T:
                continue
            cells = [(f'{RD[(m, p, a)][0]:.0f}' if RD[(m, p, a)][0] else 'NA') + (' yes' if allsame(m, p, a) else ' NO')
                     if (m, p, a) in T else '' for a in arms]
            L.append(f'| {NAME[m]} | ' + ' | '.join(cells) + ' |')
        L.append('')

    def verdict(m, p='p00'):
        a, b = T[(m, p, 'KD')], T[(m, p, 'B')]
        return 'KD faster' if beyond(a, b) else 'B faster' if beyond(b, a) else 'tie'
    L.append('KD against B by the spread rule (p00): ' + ', '.join(
        f'{NAME[m]} {verdict(m)} ({100 * (ratio(m, "KD", "B") - 1):+.0f}%)' for m in ORDER) +
        '; q1: ' + ', '.join(f'{NAME[m]} {verdict(m, "q1")}' for m in CORE) + '.\n')

    sh = sharing()
    L.append('## Two copies of Qwen3-8B on one file, one cgroup of 3,830 MiB\n')
    L.append('| Arm | Rep | Copy A tok/s | Copy B tok/s | Sum | Exits | Peak MiB | OOM kills | Texts equal |')
    L.append('|---|---|---|---|---|---|---|---|---|')
    for s in sh:
        tot = f"{s['a'] + s['b']:.2f}" if s['a'] and s['b'] else ''
        L.append(f"| {s['arm']} | {s['rep']} | {s['a'] or ''} | {s['b'] or ''} | {tot} | {s['a_exit']}/{s['b_exit']} | {s['peak']} | {s['oom']} | {s['equal']} |")
    SH = {a: stats([s['a'] + s['b'] for s in sh if s['arm'] == a and s['a'] and s['b']]) for a in ('KD2', 'KDS2', 'B2')}
    L.append('')
    L.append('Sum of both copies, mean (spread): ' + ', '.join(f'{a} {v[0]:.2f} ({v[1]:.2f})' for a, v in SH.items()) +
             '. One copy alone at the single cap (KD, 6 threads): 1.12.\n')

    # predictions
    P = []

    def pr(code, ok, what):
        P.append((code, 'held' if ok else 'MISSED', what))

    def rng(x, lo, hi):
        return lo <= x <= hi

    for m in CORE:
        pass
    pr('Y1', all(allsame(m, 'p00', 'B') for m in CORE), 'B text identical to S in every run: ' +
       ', '.join(f'{NAME[m]} {allsame(m, "p00", "B")}' for m in CORE))
    bc = [r for r in good if r['arm'] == 'B']
    pr('Y2', all(r['ok'] and r['peak'] != 'NA' and int(r['peak']) < r['cap'] for r in bc if r['model'] in CORE),
       'every B run exits 0, no OOM, peak under the cap: peaks ' + ', '.join(
           f'{NAME[m]} {max(int(r["peak"]) for r in bc if r["model"] == m and r["prompt"] == "p00")} of {r0["cap"]}'
           for m in CORE for r0 in [next(r for r in bc if r['model'] == m)]))
    y3 = [abs(float(r['read_mib']) / r['code_total'] - 1) for r in bc if r['read_mib'] != 'NA']
    pr('Y3', max(y3) <= 0.03, f'B /proc read_bytes against the code\'s count, largest gap {100 * max(y3):.1f}% over {len(y3)} runs')
    t, q = RD[('tinyllama', 'p00', 'B')][0], RD[('qwen3', 'p00', 'B')][0]
    kt, kq = RD[('tinyllama', 'p00', 'K')][0], RD[('qwen3', 'p00', 'K')][0]
    pr('Y4', rng(t, 300, 380) and t > kt and abs(q / kq - 1) <= 0.15,
       f'B read per token: TinyLlama {t:.0f} (K {kt:.0f}, predicted 300-380 and above K); Qwen3-8B {q:.0f} (K {kq:.0f}, predicted within 15%: {100 * (q / kq - 1):+.0f}%)')
    pr('Y5', all(beyond(T[(m, 'p00', 'B')], T[(m, 'p00', 'K')]) and rng(ratio(m, 'B', 'K'), 1.0, 1.6) for m in CORE),
       'B / K: ' + ', '.join(f'{NAME[m]} {ratio(m, "B", "K"):.2f}' for m in CORE) + ' (predicted 1.0-1.6, beyond the spread)')
    pr('Y6', all(beyond(T[(m, 'p00', 'B')], T[(m, 'p00', 'S')]) for m in CORE),
       'B / S: ' + ', '.join(f'{NAME[m]} {ratio(m, "B", "S"):.2f}' for m in CORE))
    pr('Z1', all(allsame(m, 'p00', 'KH') for m in CORE), 'KH text identical to S')
    pr('Z2', beyond(T[('qwen3', 'p00', 'KH')], T[('qwen3', 'p00', 'K')]) and rng(ratio('qwen3', 'KH', 'K'), 1.1, 1.4),
       f'Qwen3-8B KH / K {ratio("qwen3", "KH", "K"):.2f} (predicted 1.1-1.4, beyond the spread)')
    pr('Z3', rng(ratio('tinyllama', 'KH', 'K'), 0.95, 1.2), f'TinyLlama KH / K {ratio("tinyllama", "KH", "K"):.2f} (predicted 0.95-1.2)')
    z4 = RD[('qwen3', 'p00', 'KH')][0] / kq
    pr('Z4', abs(z4 - 1) <= 0.10, f'Qwen3-8B KH read per token {RD[("qwen3", "p00", "KH")][0]:.0f} against K {kq:.0f} ({100 * (z4 - 1):+.0f}%, predicted within 10%)')
    pr('Z5', all(beyond(T[(m, 'p00', 'B')], T[(m, 'p00', 'KH')]) for m in CORE),
       'B above KH: ' + ', '.join(f'{NAME[m]} B/KH {ratio(m, "B", "KH"):.2f}' for m in CORE))
    pr('D1', all(allsame(m, 'p00', 'KD') for m in CORE), 'KD text identical to S')
    pr('D2', beyond(T[('tinyllama', 'p00', 'KD')], T[('tinyllama', 'p00', 'K')]) and beyond(T[('qwen3', 'p00', 'KD')], T[('qwen3', 'p00', 'K')])
       and rng(ratio('tinyllama', 'KD', 'K'), 1.2, 1.5) and rng(ratio('qwen3', 'KD', 'K'), 1.3, 1.7),
       f'KD / K: TinyLlama {ratio("tinyllama", "KD", "K"):.2f} (predicted 1.2-1.5), Qwen3-8B {ratio("qwen3", "KD", "K"):.2f} (1.3-1.7); beyond the spread on both')
    pr('D3', all(rng(ratio(m, 'KD', 'B'), 0.75, 1.0) for m in CORE),
       'KD / B: ' + ', '.join(f'{NAME[m]} {ratio(m, "KD", "B"):.2f}' for m in CORE) + ' (predicted 0.75-1.0)')
    d4 = {m: RD[(m, 'p00', 'KD')][0] / RD[(m, 'p00', 'B')][0] for m in CORE}
    pr('D4', all(abs(v - 1) <= 0.10 for v in d4.values()),
       'KD read per token against B\'s: ' + ', '.join(f'{NAME[m]} {RD[(m, "p00", "KD")][0]:.0f} / {RD[(m, "p00", "B")][0]:.0f} ({100 * (v - 1):+.0f}%)' for m, v in d4.items()))
    pr('F1', all(allsame(m, 'p00', a) for m in MORE for a in ('KD', 'B')), 'KD and B text identical to S on the four models')
    pr('F2', all(beyond(T[(m, 'p00', 'KD')], T[(m, 'p00', 'K')]) and rng(ratio(m, 'KD', 'K'), 1.3, 1.7) for m in MORE),
       'KD / K: ' + ', '.join(f'{NAME[m]} {ratio(m, "KD", "K"):.2f}' for m in MORE) + ' (predicted 1.3-1.7, beyond the spread)')
    pr('F3', all(rng(ratio(m, 'KD', 'B'), 0.8, 1.15) for m in MORE),
       'KD / B: ' + ', '.join(f'{NAME[m]} {ratio(m, "KD", "B"):.2f}' for m in MORE) + ' (predicted 0.8-1.15)')
    pr('F4', all(rng(ratio(m, 'KD', 'S'), 2.0, 3.5) for m in MORE),
       'KD / S: ' + ', '.join(f'{NAME[m]} {ratio(m, "KD", "S"):.2f}' for m in MORE) + ' (predicted 2.0-3.5)')
    kd2 = [s for s in sh if s['arm'] in ('KD2', 'KDS2')]
    pr('P1', all(s['a_exit'] == '0' and s['b_exit'] == '0' and s['oom'] == '0' for s in kd2),
       f'KD2 and KDS2: {len(kd2)} runs, all exits 0, no OOM kill, texts equal in all: {all(s["equal"] == "yes" for s in kd2)}')
    big = [s for s in sh if s['arm'] == 'B2big']
    pr('P2', all(s['oom'] not in ('0', '', None) for s in big),
       'B2-big: ' + '; '.join(f'exits {s["a_exit"]}/{s["b_exit"]}, OOM kills {s["oom"]}, peak {s["peak"]} MiB' for s in big))
    pr('P3', SH['KD2'][0] >= 1.3 * SH['B2'][0], f'KD2 / B2 summed speed {SH["KD2"][0] / SH["B2"][0]:.2f} (predicted at least 1.3)')
    pr('P4', SH['KDS2'][0] >= SH['KD2'][0], f'KDS2 / KD2 summed speed {SH["KDS2"][0] / SH["KD2"][0]:.2f} (predicted at least 1)')
    q1 = {m: ratio(m, 'KD', 'K', 'q1') / ratio(m, 'KD', 'K') for m in CORE}
    pr('Q1', all(abs(v - 1) <= 0.10 for v in q1.values()),
       'KD / K on q1 against p00: ' + ', '.join(f'{NAME[m]} {ratio(m, "KD", "K", "q1"):.2f} vs {ratio(m, "KD", "K"):.2f}' for m in CORE))
    pr('Q2', all(allsame(m, 'q1', a) for m in CORE for a in ('KD', 'B')), 'KD and B text identical to S on q1')

    L.append('## Predictions (plan sections 4, 7, 8, 9)\n')
    L.append('| | Result | Measured |')
    L.append('|---|---|---|')
    L += [f'| {c} | {o} | {w} |' for c, o, w in P]
    L.append('')
    open(os.path.join(RES, 'bounded_cache.md'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))


if __name__ == '__main__':
    main()
