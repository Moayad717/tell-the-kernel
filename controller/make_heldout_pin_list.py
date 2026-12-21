#!/usr/bin/env python3
"""The static pin list of arm P (run plan, item B4), built without the prompt being run.

Dense tensors first (all but the embedding table, only a few rows of which are
read per token), then whole experts ordered by how often the router used them
on OTHER prompts, until --budget-mib is full. Same shape as make_pin_list.py's
output (tensor,file_offset,length,cum_mib), so llama.cpp's --pin-list reads it
unchanged. Plain Python, nothing to install.

The prompt being measured (--exclude, p00) must not contribute: a list that has
seen its own test prompt is not a baseline. p13 is excluded too, as the
simulator does.

Usage:
  python3 controller/make_heldout_pin_list.py --budget-mib 300 --out controller/pin_list_olmoe_heldout300.csv
"""

import argparse
import collections
import csv
import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
MAPS = os.path.join(ROOT, 'experiments', 'page-traces', 'results', 'maps')
MIB = 1048576


def rows(path):
    with open(path, encoding='utf-8') as f:
        return list(csv.DictReader(f))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--budget-mib', type=float, required=True)
    ap.add_argument('--exclude', nargs='*', default=['p00', 'p13'])
    ap.add_argument('--out', required=True)
    a = ap.parse_args()

    use = collections.Counter()
    prompts = set()
    for r in rows(os.path.join(MAPS, 'routing_olmoe.csv')):
        if r['prompt_id'] in a.exclude or r['phase'] != 'decode':
            continue
        prompts.add(r['prompt_id'])
        for e in r['expert_ids'].split():
            use[(int(r['layer']), int(e))] += 1

    slices = collections.defaultdict(list)
    for r in rows(os.path.join(MAPS, 'expert_map_olmoe.csv')):
        key = (int(r['layer']), int(r['expert_id']))
        slices[key].append((f"blk.{key[0]}.ffn_{r['tensor']}_exps.{key[1]}", int(r['file_offset']), int(r['length'])))

    chosen, total = [], 0
    for r in rows(os.path.join(MAPS, 'tensor_map_olmoe.csv')):
        if '_exps' in r['tensor'] or r['tensor'] == 'token_embd.weight':
            continue
        chosen.append((r['tensor'], int(r['file_offset']), int(r['length'])))
        total += int(r['length'])
    budget = int(a.budget_mib * MIB)
    if total > budget:
        raise SystemExit(f'the dense tensors alone are {total / MIB:.0f} MiB, over the {a.budget_mib:.0f} MiB budget')

    dense_mib = total / MIB
    n_exp = 0
    # ties broken by (layer, expert) so the list is the same on every machine
    for key, _ in sorted(use.items(), key=lambda kv: (-kv[1], kv[0])):
        size = sum(s[2] for s in slices[key])
        if total + size > budget:
            continue
        chosen += slices[key]
        total += size
        n_exp += 1

    cum = 0
    with open(a.out, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['tensor', 'file_offset', 'length', 'cum_mib'])
        for name, off, length in chosen:
            cum += length
            w.writerow([name, off, length, round(cum / MIB, 3)])
    print(f'wrote {a.out}: {dense_mib:.0f} MiB dense + {n_exp} experts = {total / MIB:.1f} MiB, '
          f'from {len(prompts)} prompts, excluded {" ".join(a.exclude)}')


if __name__ == '__main__':
    main()
