"""Load and check recorder runs. Columns are defined in docs/data-format.md.

Use
  from tracelib import load_run, check_run, summarize
  run = load_run("experiments/page-traces/data/<run_id>")
"""

import csv
import gzip
import os
import re
import statistics as st

MIB = 2 ** 20


def read_card(path):
    card = {}
    if not os.path.exists(path):
        return card
    for line in open(path, encoding='utf-8'):
        line = line.strip()
        if not line or line.startswith('#') or ':' not in line:
            continue
        k, v = line.split(':', 1)
        card[k.strip()] = v.strip()
    return card


def read_llama_perf(path):
    """Counts from llama.cpp's perf print in output.txt, or None if it is missing.
    prompt_ms is 0 when the prompt was a single token: llama.cpp then times that call as eval."""
    if not os.path.exists(path):
        return None
    text = open(path, encoding='utf-8', errors='replace').read()
    p = re.search(r'prompt eval time =\s*([\d.]+) ms /\s*(\d+) tokens', text)
    e = re.search(r'\n[^\n]*?(?<!prompt )eval time =\s*([\d.]+) ms /\s*(\d+) runs', text)
    if not p or not e:
        return None
    return {'prompt_ms': float(p.group(1)), 'prompt_tokens': int(p.group(2)),
            'eval_ms': float(e.group(1)), 'eval_runs': int(e.group(2))}


def warmup_calls(pt, card, perf):
    """How many leading rows are llama.cpp's warm-up call. Returns (n, relabelled, basis).
    Recorder builds that write warmup_calls in the run card label it themselves. Builds up to
    9531cbe call row 0 `prefill`, but it is the warm-up: llama-completion runs one decode call
    before the prompt and leaves it out of its own perf print. llama.cpp's own count of calls is
    eval runs plus one prompt call (none when prompt_ms is 0, see read_llama_perf)."""
    if 'warmup_calls' in card:
        return int(card['warmup_calls']), False, 'run card'
    if any(r['phase'] == 'warmup' for r in pt):
        return sum(r['phase'] == 'warmup' for r in pt), False, 'phase column'
    if not pt or pt[0]['phase'] != 'prefill':
        return 0, False, 'no prefill row 0, left as is'
    if perf is None:
        if 'recorder' in card:
            return 1, True, 'assumed, llama.cpp warms up by default and output.txt has no perf print'
        return 0, False, 'no output.txt and no recorder in the run card, left as is'
    calls = perf['eval_runs'] + (1 if perf['prompt_ms'] > 0 else 0)
    if len(pt) == calls + 1:
        return 1, True, f'{len(pt)} rows, llama.cpp counts {calls} calls'
    if len(pt) == calls:
        return 0, False, f'{len(pt)} rows, same as llama.cpp count, no warm-up'
    return 0, False, f'{len(pt)} rows against {calls} in llama.cpp, left as is'


def _ints(rows, cols):
    for r in rows:
        for c in cols:
            r[c] = int(r[c])
    return rows


def load_run(folder, max_page_mib=50):
    """Returns a dict with card, per_token rows, page rows (or None) and run facts.
    A page trace larger than max_page_mib is not loaded. Its path is kept in page_file for
    pagetrace.scan(), which reads it in chunks."""
    card = read_card(os.path.join(folder, 'run_card.txt'))
    pt = list(csv.DictReader(open(os.path.join(folder, 'per_token.csv'), encoding='utf-8')))
    _ints(pt, ['token_index', 'timestamp_ns', 'latency_ns', 'major_faults', 'bytes_read'])
    pages = None
    pr = os.path.join(folder, 'page_reads.csv.gz')
    page_file = pr if os.path.exists(pr) else None
    if page_file and os.path.getsize(pr) <= max_page_mib * MIB:
        with gzip.open(pr, 'rt', encoding='utf-8') as f:
            pages = _ints(list(csv.DictReader(f)), ['timestamp_ns', 'token_index', 'file_offset', 'length', 'tid'])
    run_id = os.path.basename(os.path.normpath(folder))
    m = re.search(r'^\d{8}_\d{6}_(.+?\.gguf)_cap(\w+?)_(file|default)(?:_pin\w+?)?_r(\d+)$', run_id)
    run = {'folder': folder, 'run_id': run_id, 'card': card, 'per_token': pt, 'pages': pages, 'page_file': page_file,
           'model': m.group(1) if m else '', 'cap': m.group(2) if m else '', 'mode': m.group(3) if m else ''}
    if card.get('timestamp_ns') in ('start', 'end'):
        run['timestamp_is_end'], run['timestamp_basis'] = card['timestamp_ns'] == 'end', 'run card'
    else:
        run['timestamp_is_end'], run['timestamp_basis'] = timestamp_is_end(pt, pages)
    run['perf'] = read_llama_perf(os.path.join(folder, 'output.txt'))
    n, run['warmup_relabelled'], run['warmup_basis'] = warmup_calls(pt, card, run['perf'])
    run['warmup_calls'] = n
    if run['warmup_relabelled']:
        lab = {r['token_index']: ('warmup' if r['token_index'] < n else 'prefill' if r['token_index'] == n else 'decode')
               for r in pt}
        for r in pt:
            r['phase'] = lab[r['token_index']]
        for p in pages or []:
            if p['token_index'] in lab:
                p['phase'] = lab[p['token_index']]
    for r in pt:
        if run['timestamp_is_end']:
            r['start_ns'], r['end_ns'] = r['timestamp_ns'] - r['latency_ns'], r['timestamp_ns']
        else:
            r['start_ns'], r['end_ns'] = r['timestamp_ns'], r['timestamp_ns'] + r['latency_ns']
    return run


def _overlaps(pt, end):
    n = 0
    for a, b in zip(pt, pt[1:]):
        a_end = a['timestamp_ns'] if end else a['timestamp_ns'] + a['latency_ns']
        b_start = b['timestamp_ns'] - b['latency_ns'] if end else b['timestamp_ns']
        n += b_start < a_end
    return n


def _inside(pt, pages, end):
    win = {}
    for r in pt:
        s = r['timestamp_ns'] - r['latency_ns'] if end else r['timestamp_ns']
        win[r['token_index']] = (s, s + r['latency_ns'])
    return sum(win[p['token_index']][0] <= p['timestamp_ns'] <= win[p['token_index']][1]
               for p in pages if p['token_index'] in win)


def timestamp_is_end(pt, pages=None):
    """docs/data-format.md says timestamp_ns is the start of the call. Recorder builds up to
    9531cbe write the end. Returns (is_end, basis). With page events, the meaning that puts
    more of them inside their own token's window wins. Without them, the meaning that gives
    no overlapping calls wins. A tie keeps the format's meaning and says so."""
    if pages:
        a, b = _inside(pt, pages, True), _inside(pt, pages, False)
        if a != b:
            return a > b, 'page events'
    a, b = _overlaps(pt, end=True), _overlaps(pt, end=False)
    if a != b:
        return a < b, 'call overlaps'
    return False, 'could not tell, format meaning kept'


def check_run(run, scanned=None):
    """The checks of docs/data-format.md section 6, adapted to the recorder as built.
    Returns a list of (name, ok, detail). ok is None when the check does not apply.
    scanned is the result of pagetrace.scan() for a trace too large to load."""
    pt, pages, card = run['per_token'], run['pages'], run['card']
    out = []
    ts = [r['timestamp_ns'] for r in pt]
    out.append(('per_token timestamps never go down', ts == sorted(ts), ''))
    idx = [r['token_index'] for r in pt]
    out.append(('token_index runs 0, 1, 2 ... with no gap', idx == list(range(len(idx))), f'{len(idx)} rows'))
    ov = _overlaps(pt, run['timestamp_is_end'])
    meaning = 'end' if run['timestamp_is_end'] else 'start'
    out.append(('calls do not overlap', ov == 0, f'timestamp_ns read as the {meaning} of the call'))
    out.append(('timestamp_ns is the start of the call, as in the format', not run['timestamp_is_end'],
                ('recorder writes the end time' if run['timestamp_is_end'] else 'start') + f', judged from {run["timestamp_basis"]}'))
    out.append(('warm-up call labelled warmup, as in the format', not run['warmup_relabelled'],
                (f'row 0 was labelled prefill, relabelled warmup ({run["warmup_basis"]})' if run['warmup_relabelled']
                 else f'{run["warmup_calls"]} warm-up call(s), {run["warmup_basis"]}')))
    perf = run['perf']
    pre = [r for r in pt if r['phase'] == 'prefill']
    if perf and perf['prompt_ms'] > 0 and pre:
        ms = pre[0]['latency_ns'] / 1e6
        out.append(('prefill call time matches llama.cpp prompt eval time', abs(ms - perf['prompt_ms']) <= 0.1 * perf['prompt_ms'] + 5,
                    f'{ms:.1f} ms against {perf["prompt_ms"]:.1f} ms'))
    de = card.get('dropped_events')
    out.append(('dropped_events is 0', None if de is None else de == '0', f'dropped_events: {de}'))
    if pages is None and scanned is not None:
        tok = scanned['tokens']
        n, mx = scanned['timestamps_back'], scanned['timestamps_back_max_ns']
        out.append(('page timestamps never go down by more than 1 ms', mx <= 1_000_000,
                    f'{n} rows earlier than the row before, by at most {mx / 1e3:.0f} us'))
        bad = int((~tok['token_index'].isin(set(idx) | {-1})).sum())
        out.append(('every page token_index exists in per_token', bad == 0, f'{bad} unknown'))
        added = dict(zip(tok['token_index'], tok['add_bytes']))
        between = dict(zip(tok['token_index'], tok.get('add_bytes_outside', 0 * tok['add_bytes'])))
        exact = sum(added.get(r['token_index'], 0) == r['bytes_read'] for r in pt)
        rel = [abs(added.get(r['token_index'], 0) - r['bytes_read']) / max(r['bytes_read'], 1) for r in pt]
        extra = sum(added.get(r['token_index'], 0) - r['bytes_read'] for r in pt)
        out.append(('bytes_read matches the sum of add rows within 0.5%, per token', max(rel) <= 0.005,
                    f'{exact} of {len(pt)} tokens exact, worst {max(rel) * 100:.2f}%, add rows hold '
                    f'{extra / MIB:.1f} MiB more in all, {sum(between.values()) / MIB:.1f} MiB of add rows fall between calls'))
        return out
    if pages is None:
        detail = 'trace too large to load, not scanned' if run.get('page_file') else 'no page_reads.csv.gz (run without --trace-pages)'
        out.append(('page events match bytes_read', None, detail))
        return out
    pts = [p['timestamp_ns'] for p in pages]
    out.append(('page timestamps never go down', pts == sorted(pts), f'{len(pages)} rows'))
    known = set(idx) | {-1}
    bad = sum(p['token_index'] not in known for p in pages)
    out.append(('every page token_index exists in per_token', bad == 0, f'{bad} unknown'))
    added = {}
    for p in pages:
        if p['kind'] == 'add':
            added[p['token_index']] = added.get(p['token_index'], 0) + p['length']
    diff = [r['token_index'] for r in pt if added.get(r['token_index'], 0) != r['bytes_read']]
    out.append(('bytes_read equals the sum of add rows, per token', not diff,
                f'{len(diff)} tokens differ' + (f', first {diff[:5]}' if diff else '')))
    return out


def summarize(run):
    pt = run['per_token']
    dec = [r for r in pt if r['phase'] == 'decode']
    pre = [r for r in pt if r['phase'] == 'prefill']
    wu = [r for r in pt if r['phase'] == 'warmup']
    mib = sorted(r['bytes_read'] / MIB for r in dec)
    faults = sum(r['major_faults'] for r in dec)
    lat = sum(r['latency_ns'] for r in dec) / 1e9
    wall = (dec[-1]['end_ns'] - dec[0]['start_ns']) / 1e9 if dec else 0
    q = lambda p: mib[min(len(mib) - 1, int(p * len(mib)))] if mib else 0
    return {
        'run_id': run['run_id'], 'model': run['model'], 'cap': run['cap'], 'mode': run['mode'],
        'decode_tokens': len(dec), 'prefill_calls': len(pre),
        'tok_per_s': round(len(dec) / lat, 3) if lat else 0,
        'tok_per_s_wall': round(len(dec) / wall, 3) if wall else 0,
        'read_mib_per_token': round(st.mean(mib), 1) if mib else 0,
        'read_mib_p10': round(q(0.1), 1), 'read_mib_p90': round(q(0.9), 1),
        'faults_per_token': round(faults / len(dec), 1) if dec else 0,
        'kib_per_fault': round(sum(mib) * 1024 / faults, 1) if faults else 0,
        'prefill_read_mib': round(sum(r['bytes_read'] for r in pre) / MIB, 1),
        'warmup_calls': len(wu), 'warmup_read_mib': round(sum(r['bytes_read'] for r in wu) / MIB, 1),
        'warmup_s': round(sum(r['latency_ns'] for r in wu) / 1e9, 3),
        'gap_ms_mean': round(st.mean((b['start_ns'] - a['end_ns']) / 1e6 for a, b in zip(pt, pt[1:])), 2) if len(pt) > 1 else 0,
        'page_trace': run['pages'] is not None or bool(run.get('page_file')),
    }
