"""Checks for compare_pin.py.

Run: python simulator/test_compare_pin.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare_pin as cp  # noqa: E402

HEAD = 'run_id,tag,mode,cap,cap_mib,tok_per_s,major_faults,exit_code,read_mib,n_tokens,nice,stress\n'


def test_measured():
    with tempfile.TemporaryDirectory() as root:
        runs = os.path.join(root, 'runs.csv')
        rows = [
            ('a_m.gguf_cap100_file_r1', 'official', 450, 2.0, 1200),
            ('b_m.gguf_cap100_file_r2', 'official', 450, 3.0, 2400),
            ('c_m.gguf_cap100_file_pin113mib_r1', 'official', 450, 4.0, 600),
            ('d_m.gguf_cap100_file_pin113mib_r2', 'dev', 450, 9.0, 60),        # dev, left out
            ('e_m.gguf_cap322mib_file_r1', 'official', 450, 1.0, 9000),        # traced, left out
            ('f_x.gguf_cap100_file_r1', 'official', 450, 8.0, 100),            # other model, left out
        ]
        with open(runs, 'w', encoding='utf-8') as f:
            f.write(HEAD)
            for rid, tag, cap, tps, read in rows:
                f.write(f'{rid},{tag},file,{cap}mib,{cap},{tps},0,0,{read},120,0,0\n')
        os.makedirs(os.path.join(root, 'e_m.gguf_cap322mib_file_r1'))
        with open(os.path.join(root, 'e_m.gguf_cap322mib_file_r1', 'run_card.txt'), 'w') as f:
            f.write('trace_kinds:     add mmap_fault evict\n')
        m = cp.measured(runs, '_m.gguf', root)
        assert set(m) == {(450, 0), (450, 113)}, m
        assert m[(450, 0)]['n'] == 2 and m[(450, 0)]['read'] == 15.0 and m[(450, 0)]['tok_s'] == 2.5
        assert m[(450, 113)]['n'] == 1 and m[(450, 113)]['read'] == 5.0
    print('ok  official untraced runs grouped by cap and pin size')


if __name__ == '__main__':
    test_measured()
