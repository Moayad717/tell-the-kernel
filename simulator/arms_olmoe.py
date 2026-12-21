"""Predicted faults for the arms of the run plan, written before the runs (task B5).

The arms of experiments/hardware-evaluation/plans/olmoe-arms.md, replayed with the page cache of simulator/hints.py
(4 KiB pages, 256 KiB read-around, 1,076 MiB of cache at the 1,254 MiB cap):

  S      stock, no pinning (plain LRU)
  P      static pin: every dense tensor except the embedding table, plus the experts used most
         often on the other prompts, up to --budget-p MiB in all
  D<B>   at every token boundary, pin the experts with the highest live probability, up to B MiB.
         Plain pins: they stay until the next token boundary, whatever the pressure
  G<B>   the same pins, group bound: when the model faults and the unpinned part of the cache is
         below --reserve MiB, the pinned expert with the lowest probability is released first.
         With feedback (B2 of the plan) a released expert is not pinned again at the next token
         boundary, without it the controller pins it again and reads it back

The live probability is the one of (hints.py, policy freq): a count per expert, multiplied
by beta = 0.9 each time its layer runs and raised by 1 when the expert is used, probability =
count * (1 - beta). A pinned expert that is not in the cache is read whole by the controller,
counted as MiB read but not as a fault of the model. A released or unpinned expert goes back to
the LRU list as its most recent page.

The valve of the real module fires inside reclaim, which this replay cannot see, so the reserve
that triggers it is swept (--reserve). Each value is one guess of how early the valve fires.

Writes <out>/arms_olmoe_olmoe.csv and .md.

Run
  python simulator/arms_olmoe.py --routing experiments/hardware-evaluation/data/<run>/experts.csv
  python simulator/arms_olmoe.py --prompts 6
"""

import argparse
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hints as h  # noqa: E402
from hints import njit, _unlink, _push  # noqa: E402

PAGE, MIB = h.PAGE, h.MIB


@njit(cache=True)
def run_pinned(stream, bounds, n_pages, cap, window, group, gptr, gflat, static_keep, step_groups,
               budget_pages, valve, reserve_pages, feedback, beta, steps_per_tok, n_pre_steps):
    """One prompt. budget_pages < 0: no dynamic pins (arms S and P). valve: release the lowest
    probability pin when the model faults and the unpinned cache is below reserve_pages.
    Returns per decode token: model faults, MiB read by the model (pages), pages read to pin,
    pins released by the valve, pinned pages at the end of the token."""
    n_steps = len(bounds) - 1
    n_tok = (n_steps - n_pre_steps) // steps_per_tok
    res = np.zeros((n_tok, 5), dtype=np.int64)
    prv = np.full(n_pages, -1, dtype=np.int64)
    nxt = np.full(n_pages, -1, dtype=np.int64)
    head = np.full(1, -1, dtype=np.int64)
    tail = np.full(1, -1, dtype=np.int64)
    inc = np.zeros(n_pages, dtype=np.int8)        # in the LRU list
    pin = np.zeros(n_pages, dtype=np.int8)        # pinned (static or dynamic)
    for p in static_keep:
        pin[p] = 1
    n_static = len(static_keep)
    n_g = len(gptr) - 1
    gpin = np.zeros(n_g, dtype=np.int8)
    freed = np.zeros(n_g, dtype=np.int8)       # released since the last token boundary
    freq = np.zeros(n_g, dtype=np.float64)
    last = np.zeros(n_g, dtype=np.int64)
    gsize = np.zeros(n_g, dtype=np.int64)
    for g in range(n_g):
        gsize[g] = gptr[g + 1] - gptr[g]
    cnt = 0                                       # pages in the LRU list
    npin = 0                                      # dynamic pinned pages
    acc = np.zeros(5, dtype=np.int64)
    n_lay = steps_per_tok
    per_layer = n_g // n_lay

    for s in range(n_steps):
        layer = s % n_lay
        for i in range(bounds[s], bounds[s + 1]):
            p = stream[i]
            if pin[p] == 1:
                continue
            if inc[p] == 1:
                _unlink(p, prv, nxt, head, tail)
                _push(p, prv, nxt, head, tail)
                continue
            acc[0] += 1
            # valve: release lowest probability pins while the unpinned cache is short
            if valve:
                while npin > 0 and cap - n_static - npin < reserve_pages:
                    best, bp, bl = -1, 1e18, 0
                    for g in range(n_g):
                        if gpin[g] == 1:
                            pg = freq[g] * (1 - beta)
                            if pg < bp or (pg == bp and last[g] < bl):
                                best, bp, bl = g, pg, last[g]
                    gpin[best] = 0
                    freed[best] = 1
                    for j in range(gptr[best], gptr[best + 1]):
                        q = gflat[j]
                        if pin[q] == 1:
                            pin[q] = 0
                            npin -= 1
                            inc[q] = 1
                            _push(q, prv, nxt, head, tail)
                            cnt += 1
                    acc[3] += 1
            a = max(0, p - window // 2)
            b = min(a + window, n_pages)
            for q in range(a, b):
                if inc[q] == 1 or pin[q] == 1:
                    continue
                while cnt > 0 and cnt + npin + n_static >= cap:
                    v = tail[0]
                    _unlink(v, prv, nxt, head, tail)
                    inc[v] = 0
                    cnt -= 1
                inc[q] = 1
                _push(q, prv, nxt, head, tail)
                cnt += 1
                acc[1] += 1
            if inc[p] == 1:
                _unlink(p, prv, nxt, head, tail)
                _push(p, prv, nxt, head, tail)
        # live probabilities after the layer
        for e in range(per_layer):
            freq[layer * per_layer + e] *= beta
        for j in range(step_groups.shape[1]):
            g = step_groups[s, j]
            if g >= 0:
                freq[g] += 1.0
                last[g] = s
        # token boundary: the controller pins the top experts up to the budget
        if layer == n_lay - 1 and budget_pages >= 0:
            order = np.argsort(-(freq * (1 - beta)) - last * 1e-12)
            want = np.zeros(n_g, dtype=np.int8)
            tot = 0
            for g in order:
                if freq[g] <= 0:
                    break
                if tot + gsize[g] > budget_pages or (feedback and freed[g] == 1):
                    continue
                want[g] = 1
                tot += gsize[g]
            for g in range(n_g):                  # unpin what dropped out
                if gpin[g] == 1 and want[g] == 0:
                    gpin[g] = 0
                    for j in range(gptr[g], gptr[g + 1]):
                        q = gflat[j]
                        if pin[q] == 1:
                            pin[q] = 0
                            npin -= 1
                            inc[q] = 1
                            _push(q, prv, nxt, head, tail)
                            cnt += 1
            for g in range(n_g):                  # pin what came in, reading what is missing
                if want[g] == 1 and gpin[g] == 0:
                    gpin[g] = 1
                    for j in range(gptr[g], gptr[g + 1]):
                        q = gflat[j]
                        if inc[q] == 1:
                            _unlink(q, prv, nxt, head, tail)
                            inc[q] = 0
                            cnt -= 1
                        else:
                            acc[2] += 1
                        pin[q] = 1
                        npin += 1
            while cnt > 0 and cnt + npin + n_static > cap:
                v = tail[0]
                _unlink(v, prv, nxt, head, tail)
                inc[v] = 0
                cnt -= 1
            freed[:] = 0
        if s >= n_pre_steps and (s - n_pre_steps + 1) % steps_per_tok == 0:
            acc[4] = npin
            res[(s - n_pre_steps) // steps_per_tok, :] = acc
            acc[:] = 0
        elif s == n_pre_steps - 1:
            acc[:] = 0
    return res


def static_pin(lay, gp, held_out, budget_mib):
    """Arm P: dense tensors without the embedding table, then the most used experts of held_out."""
    t = lay['tensors']
    dense = t[~t.tensor.str.contains('_exps') & (t.tensor != 'token_embd.weight')]
    pages = [np.arange(int(r.file_offset) // PAGE, -(-(int(r.file_offset) + int(r.length)) // PAGE)) for r in dense.itertuples()]
    keep = set(np.concatenate(pages).tolist())
    use = sum(v[0] for v in held_out.values()).ravel()
    budget = int(budget_mib * MIB) // PAGE
    for g in np.argsort(-use):
        if use[g] <= 0:
            break
        q = gp[1][gp[0][g]:gp[0][g + 1]]
        if len(keep) + len(q) > budget:
            continue
        keep.update(q.tolist())
    return np.array(sorted(keep), dtype=np.int32)


def run_arm(lay, gp, routing, held_out, arm, budget, reserve, feedback=True, cache_mib=1076.0, window_kib=256,
            steady=10, beta=0.9, budget_p=465.0):
    cap = int(cache_mib * MIB) // PAGE
    window = window_kib * 1024 // PAGE
    keep = static_pin(lay, gp, held_out, budget_p) if arm == 'P' else np.zeros(0, np.int32)
    rows = []
    for pid, (pre, steps, tid) in routing.items():
        stream, bounds, used = h.build_stream(lay, pre, steps, tid)
        sg = np.full((len(used), h.N_EXP), -1, dtype=np.int64)
        for i, x in enumerate(used):
            sg[i, :len(x)] = [(i % h.N_LAYERS) * h.N_EXP + e for e in x]
        bp = int(budget * MIB) // PAGE if arm in ('D', 'G') else -1
        r = run_pinned(stream, bounds, lay['n_pages'], cap, window, lay['group'], gp[0], gp[1], keep, sg,
                       bp, arm == 'G', int(reserve * MIB) // PAGE, feedback, beta, h.N_LAYERS, h.N_LAYERS)
        rows.append(r[steady:].astype(float))
    m = np.concatenate(rows).mean(axis=0)
    pg = PAGE / MIB
    return dict(faults=m[0], model_mib=m[1] * pg, pin_mib=m[2] * pg, released=m[3], pinned_mib=m[4] * pg)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--routing', default=os.path.join(h.MAPS, 'routing_olmoe.csv'))
    ap.add_argument('--held-out', default=os.path.join(h.MAPS, 'routing_olmoe.csv'),
                    help='routing for the static list of arm P and nothing else')
    ap.add_argument('--prompts', type=int, default=0)
    ap.add_argument('--exclude', nargs='*', default=['p00'],
                    help='prompts kept out of the held-out list of arm P (the runner prompt is p00)')
    ap.add_argument('--budgets', type=float, nargs='*', default=[465.0, 930.0])
    ap.add_argument('--reserve', type=float, nargs='*', default=[128.0, 256.0, 512.0])
    ap.add_argument('--compute-ms', type=float, default=183.3, help='costbenefit.py, faults and MiB fit')
    ap.add_argument('--fault-ms', type=float, default=0.0643)
    ap.add_argument('--mib-ms', type=float, default=0.3291)
    ap.add_argument('--label', default='')
    ap.add_argument('--out', default=os.path.join(h.ROOT, 'experiments', 'hardware-evaluation', 'results', 'modeling'))
    a = ap.parse_args()

    lay = h.load_layout()
    gp = h.group_pages(lay)
    routing = h.load_routing(a.routing)
    if a.prompts:
        routing = dict(list(routing.items())[:a.prompts])
    held = h.use_counts(h.load_routing(a.held_out))
    held = {k: v for k, v in held.items() if k not in routing and k not in a.exclude}
    jobs = [('S', 0, 0, True), ('P', 0, 0, True)] + [('D', b, 0, True) for b in a.budgets] + \
        [('G', b, r, fb) for b in a.budgets for r in a.reserve for fb in (True, False)]
    rows = []
    for arm, b, r, fb in jobs:
        d = run_arm(lay, gp, routing, held, arm, b, r, fb)
        d['ms'] = a.compute_ms + a.fault_ms * d['faults'] + a.mib_ms * (d['model_mib'] + d['pin_mib'])
        d.update(arm=f'{arm}{int(b) if b else ""}', budget=b, reserve=r if arm == 'G' else '',
                 feedback=('yes' if fb else 'no') if arm == 'G' else '')
        rows.append(d)
        print({x: (round(float(y), 1) if isinstance(y, (float, np.floating)) else y) for x, y in d.items()}, flush=True)
    df = pd.DataFrame(rows)
    os.makedirs(a.out, exist_ok=True)
    tag = f'_{a.label}' if a.label else ''
    df.to_csv(os.path.join(a.out, f'arms_olmoe_olmoe{tag}.csv'), index=False, float_format='%.3f')
    s = df[df.arm == 'S'].iloc[0]
    lines = [f'# arms, predicted before the runs (simulator/arms_olmoe.py){", " + a.label if a.label else ""}', '',
             f'Routing: {a.routing}, {len(routing)} prompt(s). Static list of arm P from {len(held)} other prompts. '
             'Estimated time uses the faults and MiB fit of costbenefit.py and counts the MiB read to pin.', '',
             '| Arm | Reserve (MiB) | Feedback | Faults per token | Against S | MiB read by the model | MiB read to pin | Pins released per token | Pinned at token end (MiB) | Estimated ms per token | Against S |',
             '|---|---|---|---|---|---|---|---|---|---|---|']
    for _, r in df.iterrows():
        lines.append(f"| {r.arm} | {r.reserve} | {r.feedback} | {r.faults:,.0f} | {r.faults / s.faults:.2f} | {r.model_mib:.0f} | {r.pin_mib:.0f} | "
                     f"{r.released:.1f} | {r.pinned_mib:.0f} | {r.ms:.0f} | {r.ms / s.ms:.2f} |")
    open(os.path.join(a.out, f'arms_olmoe_olmoe{tag}.md'), 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
