"""Checks for tracelib.py and plot_traces.py on small runs built here.

Run: python analysis/test_tracelib.py
"""

import csv
import gzip
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
import tracelib as tl  # noqa: E402
import pagetrace  # noqa: E402

RUN = '20261101_120000_test-model.gguf_cap100mib_file_r1'


def make_run(root, end_stamps=True, pages=True, break_sum=False, dropped='0', card_extra='', perf=None):
    d = os.path.join(root, 'experiments', 'phase-x', 'data', RUN)
    os.makedirs(d)
    with open(os.path.join(d, 'run_card.txt'), 'w') as f:
        f.write(f'format_version:  1\ndropped_events:  {dropped}\n{card_extra}')
    if perf:                                       # (prompt ms, prompt tokens, eval runs)
        with open(os.path.join(d, 'output.txt'), 'w') as f:
            f.write(f'0.00.973 I generate: n_ctx = 1024\n'
                    f'1.24.276 I common_perf_print: prompt eval time = {perf[0]:10.2f} ms / {perf[1]:5d} tokens\n'
                    f'1.24.276 I common_perf_print:        eval time = {perf[0] * 5:10.2f} ms / {perf[2]:5d} runs   (x)\n')
    t, rows, page_rows = 1_000_000_000, [], []
    for i in range(6):
        lat = 50_000_000
        start = t
        reads = []
        for k in range(4):                         # four 128 KiB reads per token
            off = ((i * 4 + k) % 10) * 131072
            reads.append((start + (k + 1) * 10_000_000, off, 131072))
        total = sum(r[2] for r in reads) + (4096 if break_sum and i == 3 else 0)
        stamp = start + lat if end_stamps else start
        rows.append([RUN, i, stamp, lat, 4, total, 'prefill' if i == 0 else 'decode'])
        for ts, off, ln in reads:
            page_rows.append([RUN, ts, i, off, ln, 77, 'add', 'prefill' if i == 0 else 'decode'])
            page_rows.append([RUN, ts + 1, i, off + 8192, 4096, 77, 'evict', 'prefill' if i == 0 else 'decode'])
        t = start + lat + 2_000_000
    with open(os.path.join(d, 'per_token.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['run_id', 'token_index', 'timestamp_ns', 'latency_ns', 'major_faults', 'bytes_read', 'phase'])
        w.writerows(rows)
    if pages:
        with gzip.open(os.path.join(d, 'page_reads.csv.gz'), 'wt', newline='') as f:
            w = csv.writer(f)
            w.writerow(['run_id', 'timestamp_ns', 'token_index', 'file_offset', 'length', 'tid', 'kind', 'phase'])
            w.writerows(page_rows)
    return d


def results(checks):
    return {name: ok for name, ok, _ in checks}


def test_clean_run_passes():
    with tempfile.TemporaryDirectory() as root:
        run = tl.load_run(make_run(root, end_stamps=False))
        r = results(tl.check_run(run))
        assert all(v is not False for v in r.values()), r
        assert run['model'] == 'test-model.gguf' and run['cap'] == '100mib' and run['mode'] == 'file'
    print('ok  clean run passes every check, run id parsed')


def test_end_stamps_detected():
    with tempfile.TemporaryDirectory() as root:
        run = tl.load_run(make_run(root, end_stamps=True))
        r = results(tl.check_run(run))
        assert run['timestamp_is_end']
        assert r['calls do not overlap'] is True
        assert r['timestamp_ns is the start of the call, as in the format'] is False
        assert run['per_token'][1]['start_ns'] == run['per_token'][0]['end_ns'] + 2_000_000
    print('ok  end-of-call timestamps are detected and converted')


def test_bad_sum_and_drops_fail():
    with tempfile.TemporaryDirectory() as root:
        r = results(tl.check_run(tl.load_run(make_run(root, break_sum=True, dropped='5'))))
        assert r['bytes_read equals the sum of add rows, per token'] is False
        assert r['dropped_events is 0'] is False
    print('ok  a wrong byte sum and dropped events are reported')


def test_summary_numbers():
    with tempfile.TemporaryDirectory() as root:
        s = tl.summarize(tl.load_run(make_run(root, pages=False)))
        assert s['decode_tokens'] == 5 and s['read_mib_per_token'] == 0.5
        assert s['tok_per_s'] == 20.0 and s['kib_per_fault'] == 128.0 and s['gap_ms_mean'] == 2.0
    print('ok  summary numbers match the run built here')


def test_script_writes_outputs():
    with tempfile.TemporaryDirectory() as root:
        make_run(root)
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'plot_traces.py')
        subprocess.run([sys.executable, script, '--experiment', 'phase-x', '--root', os.path.join(root, 'experiments')],
                       check=True, capture_output=True)
        res = os.path.join(root, 'experiments', 'phase-x', 'results')
        for name in ('trace_checks.md', 'trace_summary.csv', 'per_token_test-model_100mib.png', 'staircase_test-model_100mib.png'):
            assert os.path.exists(pagetrace.result_path(res, name)), name
    print('ok  plot_traces.py writes the checks, summary and both plots')


def test_old_warmup_relabelled():
    with tempfile.TemporaryDirectory() as root:
        # 6 rows: llama.cpp counts 1 prompt call (50 ms) and 4 eval runs, so row 0 is the warm-up
        run = tl.load_run(make_run(root, end_stamps=False, card_extra='recorder:        9531cbe\n', perf=(50.0, 3, 4)))
        r = results(tl.check_run(run))
        assert [x['phase'] for x in run['per_token']][:3] == ['warmup', 'prefill', 'decode']
        assert r['warm-up call labelled warmup, as in the format'] is False
        assert r['prefill call time matches llama.cpp prompt eval time'] is True
        assert all(p['phase'] == 'warmup' for p in run['pages'] if p['token_index'] == 0)
        s = tl.summarize(run)
        assert s['warmup_calls'] == 1 and s['prefill_calls'] == 1 and s['decode_tokens'] == 4
    print('ok  an old run gets its warm-up call relabelled from output.txt')


def test_single_token_prompt_counts():
    with tempfile.TemporaryDirectory() as root:
        # one-token prompt: llama.cpp prints 0 ms prompt time and counts the call as eval (5 runs)
        run = tl.load_run(make_run(root, end_stamps=False, card_extra='recorder:        9531cbe\n', perf=(0.0, 1, 5)))
        assert run['warmup_calls'] == 1 and run['warmup_relabelled']
    with tempfile.TemporaryDirectory() as root:
        # 6 rows and llama.cpp also counts 6 calls: no warm-up (--no-warmup), nothing changes
        run = tl.load_run(make_run(root, end_stamps=False, card_extra='recorder:        9531cbe\n', perf=(50.0, 3, 5)))
        assert run['warmup_calls'] == 0 and not run['warmup_relabelled']
        assert run['per_token'][0]['phase'] == 'prefill'
    print('ok  warm-up detection follows llama.cpp call counts')


def test_new_card_trusted():
    with tempfile.TemporaryDirectory() as root:
        run = tl.load_run(make_run(root, end_stamps=False, card_extra='warmup_calls:    0\ntimestamp_ns:    start\n'))
        assert not run['warmup_relabelled'] and run['timestamp_basis'] == 'run card' and not run['timestamp_is_end']
        assert all(v is not False for v in results(tl.check_run(run)).values())
    print('ok  a run card from the fixed recorder is taken as it is')


if __name__ == '__main__':
    test_clean_run_passes()
    test_end_stamps_detected()
    test_bad_sum_and_drops_fail()
    test_summary_numbers()
    test_script_writes_outputs()
    test_old_warmup_relabelled()
    test_single_token_prompt_counts()
    test_new_card_trusted()
