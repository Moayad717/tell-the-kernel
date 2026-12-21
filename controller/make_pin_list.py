#!/usr/bin/env python3
"""Turn tensor_map_<model>.csv into an ordered list of byte ranges to pin.

Sorts every tensor by its position in the order one decode step actually uses it,
not by where it sits in the file (the trace study found these differ: output.weight, used
last, sits first in most GGUF files). Writes the full ordered list with a running
total, so the pinning code can walk down it and stop wherever a given --pin-mib
cutoff falls, without this script needing to know K in advance.

The ranking logic below is a plain-Python copy of analysis/pagetrace.py's
LAYER_ORDER and use_rank(), kept dependency-free on purpose (no numpy/pandas,
so it runs on the recorder's own machine with nothing extra installed). If
LAYER_ORDER ever changes on the analysis side, it needs to change here too.

--skip-sparse leaves out tensors that a token reads only a few rows of, so that a pin budget is
spent on what every token uses (finding, research-log.md 2026-12-06): token_embd when the model
has a separate output.weight (when the two are tied, token_embd IS the output layer and is read
whole), and per_layer_token_embd (Gemma's per-layer embeddings). The default is unchanged, so the
lists made before 2026-12-06 can be rebuilt exactly.

Usage:
  python3 controller/make_pin_list.py --tensor-map experiments/page-traces/results/maps/tensor_map_tinyllama.csv --out controller/pin_list_tinyllama.csv
"""

import argparse
import csv

LAYER_ORDER = ['attn_norm', 'attn_q', 'attn_q_norm', 'attn_k', 'attn_k_norm', 'attn_v', 'attn_output',
               'ffn_norm', 'ffn_gate_inp', 'ffn_up', 'ffn_gate', 'ffn_down',
               'ffn_up_exps', 'ffn_gate_exps', 'ffn_down_exps']


def use_rank(name, n_layers):
    """Position of a tensor in the order one decode step uses it. Copied from
    analysis/pagetrace.py's use_rank(), see the module docstring above."""
    if name.startswith('token_embd'):
        return -1
    if name.startswith('blk.'):
        layer, rest = name.split('.')[1:3]
        k = LAYER_ORDER.index(rest) if rest in LAYER_ORDER else len(LAYER_ORDER)
        return int(layer) * 100 + k
    if name.startswith('output_norm'):
        return n_layers * 100
    return n_layers * 100 + 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--tensor-map', required=True, help='tensor_map_<model>.csv from analysis/gguf_map.py')
    ap.add_argument('--out', required=True)
    ap.add_argument('--skip-sparse', action='store_true', help='leave out tensors a token reads only a few rows of')
    a = ap.parse_args()

    with open(a.tensor_map, encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise SystemExit(f'{a.tensor_map} is empty')

    if a.skip_sparse:
        tied = not any(r['tensor'] == 'output.weight' for r in rows)
        rows = [r for r in rows if not (r['tensor'] == 'token_embd.weight' and not tied)
                and 'per_layer_token_embd' not in r['tensor']]
    n_layers = max((int(r['layer']) for r in rows if r['layer'] != ''), default=-1) + 1
    for r in rows:
        r['rank'] = use_rank(r['tensor'], n_layers)
    rows.sort(key=lambda r: r['rank'])

    cum_bytes = 0
    with open(a.out, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['tensor', 'file_offset', 'length', 'cum_mib'])
        for r in rows:
            cum_bytes += int(r['length'])
            w.writerow([r['tensor'], r['file_offset'], r['length'], round(cum_bytes / 1048576, 3)])

    print(f'wrote {a.out}: {len(rows)} tensors, {cum_bytes / 1048576:.1f} MiB total, use order')


if __name__ == '__main__':
    main()
