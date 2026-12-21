"""Emulated expert hints for OLMoE: the lead time and accuracy sweep.

The hardware evaluation mechanism groups the pages of each expert and gives every group a live probability of
being needed soon. This replay asks what that is worth before any kernel code exists. A hint names
k experts for one layer of one token. Each named slot is a really used expert with probability a,
otherwise a random expert the token does not use. The hint arrives L layers before that layer runs
(L = 16 is one token ahead on OLMoE).

The decode is replayed page by page (4 KiB) from the real routing, in the order llama.cpp reads it:
the embedding row, then per layer the attention tensors, the router, and the up, gate and down
slices of the chosen experts in expert order, and output.weight at the end. Each prompt starts with
a cold cache, prefill runs once as the union of its experts per layer, and only decode tokens from
--steady on are counted.

Policies (the cache holds --cache-mib of the file):
  lru     one LRU list, read-around window on every fault (the stock baseline, as in readahead.py)
  pin     the first --pin-share of the cache pinned in the order of use (make_pin_list.py ranks
          whole tensors), LRU and read-around for the rest
  group   as lru, but an expert leaves the cache as a whole, never in part
  prob    group, plus two classes: dense pages (probability 1) are evicted only when no expert
          page is left to evict
  freq    the group mechanism with a live probability per expert and no hints: the decayed count
          of its use (--beta per token). Reclaim evicts the resident expert with the lowest
          probability, whole, dense pages last
  hint    freq, plus the hints: a named expert gets probability a while its hint is pending, is
          protected from the moment the hint arrives until its layer has run, and its missing
          pages are fetched ahead
  opt     Belady's optimal policy on the true stream, one page per miss (the floor for reads)

Fetch ahead (--fetch): none (the hint only raises the probability and protects), idle (the fetch
shares one disk with the faults and only moves while the model computes, at --bw-mibs, so a hint
that comes too late leaves the model to fault on the rest), instant (the upper bound).

Speed is estimated from faults (time per token follows major faults, the watcher study):
time = --compute-ms + faults * --fault-us. The defaults come from one OLMoE dev run at 1,254 MiB
and the uncapped speed, and are provisional until official OLMoE runs give a fit.

Writes <out>/hints_olmoe.csv and, with --grid, hints_olmoe.md and hints_olmoe.png.

Run
  python simulator/hints.py --grid --prompts 6 --jobs 2
  python simulator/hints.py --check-run experiments/hardware-evaluation/data/<run>   (replay one llama.cpp run, its own routing)
"""

import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

try:
    from numba import njit
except ImportError:                                        # pure Python fallback, very slow
    def njit(*a, **k):
        return (lambda f: f) if not (len(a) == 1 and callable(a[0])) else a[0]

PAGE = 4096
MIB = 2 ** 20
N_EXP, TOP, N_LAYERS = 64, 8, 16
POLICIES = ['lru', 'pin', 'group', 'prob', 'freq', 'hint', 'opt']
CODES = {'lru': 0, 'pin': 0, 'group': 1, 'prob': 2, 'freq': 3, 'hint': 3}
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
MAPS = os.path.join(ROOT, 'experiments', 'page-traces', 'results', 'maps')
LAYER_ORDER = ['attn_norm', 'attn_q', 'attn_k', 'attn_v', 'attn_q_norm', 'attn_k_norm', 'attn_output',
               'ffn_norm', 'ffn_gate_inp']
EXP_ORDER = ['up', 'gate', 'down']                         # build_moe_ffn reads up, then gate, then down


# ---------------------------------------------------------------- layout

def load_layout(maps=MAPS):
    """Pages of every dense tensor and every expert slice."""
    t = pd.read_csv(os.path.join(maps, 'tensor_map_olmoe.csv'))
    e = pd.read_csv(os.path.join(maps, 'expert_map_olmoe.csv'))
    n_pages = -(-int((t.file_offset + t.length).max()) // PAGE)

    def pages(off, length):
        return np.arange(int(off) // PAGE, -(-(int(off) + int(length)) // PAGE), dtype=np.int32)

    tens = {r.tensor: (int(r.file_offset), int(r.length)) for r in t.itertuples()}
    dense = []
    for layer in range(N_LAYERS):
        dense.append(np.concatenate([pages(*tens[f'blk.{layer}.{n}.weight']) for n in LAYER_ORDER]))
    exp = {}
    for r in e.itertuples():
        exp[(int(r.layer), int(r.expert_id), r.tensor)] = pages(r.file_offset, r.length)
    group = np.full(n_pages, -1, dtype=np.int32)
    for (layer, ex, _), p in exp.items():
        group[p] = layer * N_EXP + ex
    for d in dense:                                        # a page shared with a dense tensor counts as dense
        group[d] = -1
    emb_off, emb_len = tens['token_embd.weight']
    out = np.concatenate([pages(*tens['output_norm.weight']), pages(*tens['output.weight'])])
    return dict(n_pages=n_pages, dense=dense, exp=exp, group=group, emb=(emb_off, emb_len // 50304),
                out=out, tensors=t)


def group_pages(lay):
    """Flattened page list per expert group (gid = layer * 64 + expert), CSR style."""
    n_g = N_LAYERS * N_EXP
    lists = [[] for _ in range(n_g)]
    for (layer, ex, _), p in lay['exp'].items():
        lists[layer * N_EXP + ex].append(p[lay['group'][p] == layer * N_EXP + ex])
    ptr = np.zeros(n_g + 1, dtype=np.int64)
    flat = []
    for g in range(n_g):
        a = np.unique(np.concatenate(lists[g])) if lists[g] else np.zeros(0, np.int32)
        flat.append(a)
        ptr[g + 1] = ptr[g] + len(a)
    return ptr, np.concatenate(flat).astype(np.int32)


def pin_pages(lay, pin_mib):
    """First pin_mib of whole tensors in the order of use, as make_pin_list.py ranks them."""
    t = lay['tensors']
    names = ['token_embd.weight']
    for layer in range(N_LAYERS):
        names += [f'blk.{layer}.{n}.weight' for n in LAYER_ORDER]
        names += [f'blk.{layer}.ffn_{x}_exps.weight' for x in EXP_ORDER]
    names += ['output_norm.weight', 'output.weight']
    off = dict(zip(t.tensor, zip(t.file_offset, t.length)))
    keep, total = [], 0
    for n in names:
        o, ln = off[n]
        if total + ln > pin_mib * MIB:
            break
        keep.append(np.arange(o // PAGE, -(-(o + ln) // PAGE), dtype=np.int32))
        total += ln
    return np.unique(np.concatenate(keep)) if keep else np.zeros(0, np.int32)


# ---------------------------------------------------------------- routing

def load_routing(path, skip=('p13',)):
    """{prompt: (prefill sets [layer] -> experts, decode list [token][layer] -> 8 experts, token ids)}.
    Takes the trace study routing (prompt_id) or a llama.cpp --log-experts file (one run)."""
    df = pd.read_csv(path)
    if 'prompt_id' not in df:
        df = df[df.phase != 'warmup'].copy()
        df['prompt_id'] = 'run'
    out = {}
    for pid, d in df.groupby('prompt_id', sort=True):
        if pid in skip:
            continue
        ids = d.expert_ids.str.split().map(lambda x: [int(v) for v in x])
        pre = [set() for _ in range(N_LAYERS)]
        for layer, x in zip(d.layer[d.phase == 'prefill'], ids[d.phase == 'prefill']):
            pre[int(layer)].update(x)
        dec = d[d.phase == 'decode']
        toks = sorted(dec.token_index.unique())
        tab = {(int(t), int(l)): x for t, l, x in zip(dec.token_index, dec.layer, ids[d.phase == 'decode'])}
        steps = [[tab[(t, l)] for l in range(N_LAYERS)] for t in toks if all((t, l) in tab for l in range(N_LAYERS))]
        tid = dec.groupby('token_index').token_id.first().reindex(toks).fillna(0).astype(int).tolist() \
            if 'token_id' in dec else [0] * len(toks)
        out[pid] = (pre, steps, tid)
    return out


def build_stream(lay, pre, steps, tid):
    """Pages in order of use and the index where each layer step starts. Step 0 to 15 is prefill,
    then 16 steps per decode token. Also the true expert groups per step."""
    seq, bounds, used = [], [], []
    emb_off, row = lay['emb']
    for t, sets in enumerate([[sorted(s) for s in pre]] + [[sorted(x) for x in tok] for tok in steps]):
        for layer in range(N_LAYERS):
            bounds.append(sum(len(s) for s in seq))
            if layer == 0:
                tok = tid[t - 1] if t > 0 and t - 1 < len(tid) else 0
                seq.append(np.array([(emb_off + tok * row) // PAGE], dtype=np.int32))
            seq.append(lay['dense'][layer])
            for x in EXP_ORDER:
                for ex in sets[layer]:
                    seq.append(lay['exp'][(layer, ex, x)])
            if layer == N_LAYERS - 1:
                seq.append(lay['out'])
            used.append(sets[layer])
    s = np.concatenate(seq)
    bounds.append(len(s))
    return s, np.array(bounds, dtype=np.int64), used


def make_hints(used, n_pre, k, acc, lead, rng):
    """Hint list per issue step, CSR: (target step, group). Prefill gets no hints."""
    issue = [[] for _ in range(len(used))]
    for s in range(n_pre, len(used)):
        layer = s % N_LAYERS
        true = list(used[s])
        rng.shuffle(true)
        others = [e for e in range(N_EXP) if e not in used[s]]
        rng.shuffle(others)
        named, ti, oi = [], 0, 0
        for _ in range(k):
            if ti < len(true) and rng.random() < acc:
                named.append(true[ti])
                ti += 1
            else:
                named.append(others[oi])
                oi += 1
        at = max(s - lead, n_pre)
        for e in named:
            issue[at].append((s, layer * N_EXP + e))
    ptr = np.zeros(len(used) + 1, dtype=np.int64)
    for i, h in enumerate(issue):
        ptr[i + 1] = ptr[i] + len(h)
    flat = np.array([x for h in issue for x in h], dtype=np.int64).reshape(-1, 2)
    return ptr, flat


SOURCES = {'prev': 'previous layer', 'last': 'last token', 'here': 'most used here'}
SOURCE_LEAD = {'prev': 1, 'last': N_LAYERS - 1, 'here': N_LAYERS - 1}
HIT = {'prev': {8: 0.5, 16: 0.699}, 'last': {8: 0.385, 16: 0.549}, 'here': {8: 0.352, 16: 0.541}}   # hit rates


def use_counts(routing):
    """Per prompt: decode use counts [layer, expert] and co-use counts [layer, expert at l - 1, expert at l]."""
    out = {}
    for pid, (_, steps, _) in routing.items():
        u = np.zeros((N_LAYERS, N_EXP))
        c = np.zeros((N_LAYERS, N_EXP, N_EXP))
        for tok in steps:
            for layer in range(N_LAYERS):
                u[layer, tok[layer]] += 1
                if layer:
                    c[layer][np.ix_(tok[layer - 1], tok[layer])] += 1
        out[pid] = (u, c)
    return out


def predicted_sets(pid, steps, counts, source, k, rng):
    """The k experts a real predictor of names for every decode layer step. Tables counted on
    the other prompts leave this one out, as in analysis/expert_predictors.py."""
    rest = [v for q, v in counts.items() if q != pid]
    use_rest = sum(v[0] for v in rest)
    co_rest = sum(v[1] for v in rest)
    last_seen = np.full((N_LAYERS, N_EXP), -1.0)
    here = np.zeros((N_LAYERS, N_EXP))
    out = []
    for t, tok in enumerate(steps):
        for layer in range(N_LAYERS):
            if source == 'prev':
                score = co_rest[layer][tok[layer - 1]].sum(axis=0) if layer else use_rest[layer]
            elif source == 'last':
                score = last_seen[layer]
            else:
                score = here[layer]
            order = np.lexsort((rng.random(N_EXP), -score))
            out.append([int(e) for e in order[:k]] if (source == 'prev' or t > 0) else [])
        for layer in range(N_LAYERS):
            last_seen[layer, tok[layer]] = t
            here[layer, tok[layer]] += 1
    return out


def sets_to_hints(sets, n_pre, n_steps, lead):
    """Hint list per issue step, CSR: (target step, group), from named sets per decode step."""
    issue = [[] for _ in range(n_steps)]
    for i, named in enumerate(sets):
        s = n_pre + i
        at = max(s - lead, n_pre)
        issue[at] += [(s, (s % N_LAYERS) * N_EXP + e) for e in named]
    ptr = np.zeros(n_steps + 1, dtype=np.int64)
    for i, h in enumerate(issue):
        ptr[i + 1] = ptr[i] + len(h)
    return ptr, np.array([x for h in issue for x in h], dtype=np.int64).reshape(-1, 2)


# ---------------------------------------------------------------- cache kernels

@njit(cache=True)
def _unlink(p, prv, nxt, head, tail):
    a, b = prv[p], nxt[p]
    if a >= 0:
        nxt[a] = b
    else:
        head[0] = b
    if b >= 0:
        prv[b] = a
    else:
        tail[0] = a
    prv[p] = -1
    nxt[p] = -1


@njit(cache=True)
def _push(p, prv, nxt, head, tail):
    prv[p] = -1
    nxt[p] = head[0]
    if head[0] >= 0:
        prv[head[0]] = p
    head[0] = p
    if tail[0] < 0:
        tail[0] = p


@njit(cache=True)
def _drop_group(g, mode, gptr, gflat, inc, used, prv, nxt, head, tail, res_n, cnt, acc):
    L = 1 if mode >= 2 else 0
    for i in range(gptr[g], gptr[g + 1]):
        q = gflat[i]
        if inc[q] == 1:
            _unlink(q, prv, nxt, head[L], tail[L])
            inc[q] = 0
            acc[2] += 1 - used[q]
            cnt -= 1
    res_n[g] = 0
    return cnt


@njit(cache=True)
def _evict(mode, group, gptr, gflat, prot, prob, last, inc, used, prv, nxt, head, tail, res_n, cnt, acc):
    """Free room for one page. mode 0 evicts the LRU page, 1 the whole expert of the LRU page,
    2 the same with dense pages evicted only when no expert is left, 3 the resident expert with the
    lowest probability (oldest first on a tie), dense pages last. Protected experts are skipped
    while any other choice is left."""
    if mode == 3:
        best, bp, bl = -1, 2.0, 0
        for g in range(len(res_n)):
            if res_n[g] > 0 and prot[g] == 0:
                if prob[g] < bp or (prob[g] == bp and last[g] < bl):
                    best, bp, bl = g, prob[g], last[g]
        if best >= 0:
            return _drop_group(best, mode, gptr, gflat, inc, used, prv, nxt, head, tail, res_n, cnt, acc)
        if tail[0][0] < 0:                                 # only protected experts left
            for g in range(len(res_n)):
                if res_n[g] > 0:
                    return _drop_group(g, mode, gptr, gflat, inc, used, prv, nxt, head, tail, res_n, cnt, acc)
        v = tail[0][0]
        _unlink(v, prv, nxt, head[0], tail[0])
        inc[v] = 0
        acc[2] += 1 - used[v]
        return cnt - 1
    L = 1 if (mode == 2 and tail[1][0] >= 0) else 0
    first = -1
    while True:
        v = tail[L][0]
        if v < 0:
            L = 0
            v = tail[0][0]
        g = group[v]
        if g >= 0 and prot[g] > 0:
            if v == first:                                 # every page of this list is protected
                if L == 1:
                    L, first = 0, -1
                    continue
                break
            if first < 0:
                first = v
            _unlink(v, prv, nxt, head[L], tail[L])
            _push(v, prv, nxt, head[L], tail[L])
            continue
        break
    if mode >= 1 and g >= 0:
        return _drop_group(g, mode, gptr, gflat, inc, used, prv, nxt, head, tail, res_n, cnt, acc)
    _unlink(v, prv, nxt, head[L], tail[L])
    inc[v] = 0
    acc[2] += 1 - used[v]
    if g >= 0:
        res_n[g] -= 1
    return cnt - 1


@njit(cache=True)
def run_cache(stream, bounds, n_pages, cap, window, mode, group, gptr, gflat, kept, step_groups,
              hptr, hint, hint_p, prefetch, bw_pages, beta, steps_per_tok, n_pre_steps):
    """One prompt. Modes as in _evict. In mode 3 every expert carries a live probability: the
    decayed count of its use (beta per token), raised to hint_p while a hint for it is pending.
    Hints also protect an expert from issue until its target step has run and, with prefetch,
    fetch its missing pages at bw_pages per step (-1 = at once).
    Returns per decode token: faults, pages read, pages wasted, pages fetched ahead, faults on pages
    whose fetch was still queued (late hints), faults on dense pages."""
    n_steps = len(bounds) - 1
    n_tok = (n_steps - n_pre_steps) // steps_per_tok
    res = np.zeros((n_tok, 6), dtype=np.int64)
    prv = np.full(n_pages, -1, dtype=np.int64)
    nxt = np.full(n_pages, -1, dtype=np.int64)
    head = np.full((2, 1), -1, dtype=np.int64)
    tail = np.full((2, 1), -1, dtype=np.int64)
    inc = np.zeros(n_pages, dtype=np.int8)
    used = np.zeros(n_pages, dtype=np.int8)
    keep = np.zeros(n_pages, dtype=np.int8)
    for p in kept:
        keep[p] = 1
    cap = max(cap - len(kept), 1)
    n_g = len(gptr) - 1
    prot = np.zeros(n_g, dtype=np.int32)
    freq = np.zeros(n_g, dtype=np.float64)
    hp = np.zeros(n_g, dtype=np.float64)
    prob = np.zeros(n_g, dtype=np.float64)
    last = np.zeros(n_g, dtype=np.int64)
    res_n = np.zeros(n_g, dtype=np.int64)
    queue = np.empty(len(gflat) * 4 + 16, dtype=np.int64)
    qh, qt = 0, 0
    queued = np.zeros(n_pages, dtype=np.int8)
    cnt = 0
    acc = np.zeros(6, dtype=np.int64)
    n_lay = steps_per_tok
    for s in range(n_steps):
        layer = s % n_lay
        for h in range(hptr[s], hptr[s + 1]):
            g = hint[h, 1]
            prot[g] += 1
            hp[g] = max(hp[g], hint_p)
            prob[g] = max(freq[g] * (1 - beta), hp[g])
            if prefetch:
                for i in range(gptr[g], gptr[g + 1]):
                    q = gflat[i]
                    if inc[q] == 0 and keep[q] == 0 and queued[q] == 0 and qt < len(queue):
                        queue[qt] = q
                        qt += 1
                        queued[q] = 1
        for j in range(step_groups.shape[1]):              # mode 3: the experts of this step are in use
            g = step_groups[s, j]
            if g >= 0 and mode == 3:
                prot[g] += 1
        budget = bw_pages if bw_pages >= 0 else qt - qh
        while budget > 0 and qh < qt:
            q = queue[qh]
            qh += 1
            if queued[q] == 0:
                continue
            queued[q] = 0
            if inc[q] == 1:
                continue
            budget -= 1
            while cnt >= cap:
                cnt = _evict(mode, group, gptr, gflat, prot, prob, last, inc, used, prv, nxt, head, tail, res_n, cnt, acc)
            inc[q] = 1
            used[q] = 0
            Lq = 1 if (mode >= 2 and group[q] >= 0) else 0
            _push(q, prv, nxt, head[Lq], tail[Lq])
            if group[q] >= 0:
                res_n[group[q]] += 1
            cnt += 1
            acc[1] += 1
            acc[3] += 1
        if qh == qt:
            qh, qt = 0, 0
        for i in range(bounds[s], bounds[s + 1]):
            p = stream[i]
            if keep[p] == 1:
                continue
            L = 1 if (mode >= 2 and group[p] >= 0) else 0
            if inc[p] == 1:
                used[p] = 1
                _unlink(p, prv, nxt, head[L], tail[L])
                _push(p, prv, nxt, head[L], tail[L])
                continue
            acc[0] += 1
            acc[5] += group[p] < 0
            if queued[p] == 1:
                acc[4] += 1
            a = max(0, p - window // 2)
            b = min(a + window, n_pages)
            for q in range(a, b):
                if inc[q] == 1 or keep[q] == 1:
                    continue
                while cnt >= cap:
                    cnt = _evict(mode, group, gptr, gflat, prot, prob, last, inc, used, prv, nxt, head, tail, res_n, cnt, acc)
                inc[q] = 1
                used[q] = 1 if q == p else 0
                queued[q] = 0
                Lq = 1 if (mode >= 2 and group[q] >= 0) else 0
                _push(q, prv, nxt, head[Lq], tail[Lq])
                if group[q] >= 0:
                    res_n[group[q]] += 1
                cnt += 1
                acc[1] += 1
        # after the layer: live probabilities and the end of protection
        for e in range(n_g // n_lay):
            g = layer * (n_g // n_lay) + e
            freq[g] *= beta
        for j in range(step_groups.shape[1]):
            g = step_groups[s, j]
            if g >= 0:
                freq[g] += 1.0
                last[g] = s
                if mode == 3:
                    prot[g] -= 1
        for s2 in range(max(0, s - 4 * n_lay), s + 1):
            for h in range(hptr[s2], hptr[s2 + 1]):
                if hint[h, 0] == s:
                    g = hint[h, 1]
                    prot[g] -= 1
                    if prot[g] == 0:
                        hp[g] = 0.0
        for e in range(n_g // n_lay):
            g = layer * (n_g // n_lay) + e
            prob[g] = max(freq[g] * (1 - beta), hp[g])
        if s >= n_pre_steps and (s - n_pre_steps + 1) % steps_per_tok == 0:
            res[(s - n_pre_steps) // steps_per_tok, :] = acc
            acc[:] = 0
        elif s == n_pre_steps - 1:
            acc[:] = 0
    return res


@njit(cache=True)
def run_opt(stream, bounds, n_pages, cap, steps_per_tok, n_pre_steps):
    """Belady on the true stream, one page per miss. Pages read per decode token."""
    n = len(stream)
    nxt_use = np.empty(n, dtype=np.int64)
    last = np.full(n_pages, n + 1, dtype=np.int64)
    for i in range(n - 1, -1, -1):
        nxt_use[i] = last[stream[i]]
        last[stream[i]] = i
    cur = np.full(n_pages, -1, dtype=np.int64)             # next use of each resident page
    heap_k = np.empty(n + 1, dtype=np.int64)
    heap_p = np.empty(n + 1, dtype=np.int64)
    hn = 0
    cnt = 0
    n_steps = len(bounds) - 1
    n_tok = (n_steps - n_pre_steps) // steps_per_tok
    res = np.zeros(n_tok, dtype=np.int64)
    reads = 0
    for s in range(n_steps):
        for i in range(bounds[s], bounds[s + 1]):
            p = stream[i]
            if cur[p] < 0:
                reads += 1
                while cnt >= cap:
                    # pop the largest next use that is still current
                    k, v = heap_k[0], heap_p[0]
                    hn -= 1
                    heap_k[0], heap_p[0] = heap_k[hn], heap_p[hn]
                    j = 0
                    while True:
                        l, r, m = 2 * j + 1, 2 * j + 2, j
                        if l < hn and heap_k[l] > heap_k[m]:
                            m = l
                        if r < hn and heap_k[r] > heap_k[m]:
                            m = r
                        if m == j:
                            break
                        heap_k[j], heap_k[m] = heap_k[m], heap_k[j]
                        heap_p[j], heap_p[m] = heap_p[m], heap_p[j]
                        j = m
                    if cur[v] == k:
                        cur[v] = -1
                        cnt -= 1
                cnt += 1
            cur[p] = nxt_use[i]
            heap_k[hn], heap_p[hn] = nxt_use[i], p
            j = hn
            hn += 1
            while j > 0 and heap_k[(j - 1) // 2] < heap_k[j]:
                q = (j - 1) // 2
                heap_k[j], heap_k[q] = heap_k[q], heap_k[j]
                heap_p[j], heap_p[q] = heap_p[q], heap_p[j]
                j = q
            if hn >= len(heap_k) - 1:                      # rebuild from the resident pages
                hn = 0
                for q in range(n_pages):
                    if cur[q] >= 0:
                        heap_k[hn], heap_p[hn] = cur[q], q
                        j = hn
                        hn += 1
                        while j > 0 and heap_k[(j - 1) // 2] < heap_k[j]:
                            u = (j - 1) // 2
                            heap_k[j], heap_k[u] = heap_k[u], heap_k[j]
                            heap_p[j], heap_p[u] = heap_p[u], heap_p[j]
                            j = u
        if s >= n_pre_steps and (s - n_pre_steps + 1) % steps_per_tok == 0:
            res[(s - n_pre_steps) // steps_per_tok] = reads
            reads = 0
        elif s == n_pre_steps - 1:
            reads = 0
    return res


# ---------------------------------------------------------------- driver

_STREAMS = {}
_COUNTS = {}

def simulate(lay, gp, routing, policy, cache_mib, window_kib=256, steady=10, k=TOP, acc=1.0, lead=1,
             prefetch=True, bw_mibs=1000.0, compute_ms=25.7, pin_share=0.75, beta=0.9, seed=0, source=None):
    """Mean per steady decode token over all prompts: faults, MiB read, MiB wasted, MiB fetched
    ahead, late faults, and the estimated time."""
    cap = int(cache_mib * MIB) // PAGE
    window = max(1, window_kib * 1024 // PAGE)
    kept = pin_pages(lay, pin_share * cache_mib) if policy == 'pin' else np.zeros(0, np.int32)
    rng = np.random.default_rng(seed)
    rows = []
    for pid, (pre, steps, tid) in routing.items():
        if pid not in _STREAMS:
            _STREAMS[pid] = build_stream(lay, pre, steps, tid)
        stream, bounds, used = _STREAMS[pid]
        if policy == 'opt':
            r = run_opt(stream, bounds, lay['n_pages'], cap, N_LAYERS, N_LAYERS)
            rows.append(np.c_[np.zeros(len(r)), r, np.zeros((len(r), 4))][steady:])
            continue
        if policy == 'hint' and source:
            if 'c' not in _COUNTS:
                _COUNTS['c'] = use_counts(routing)
            sets = predicted_sets(pid, steps, _COUNTS['c'], source, k, rng)
            hptr, hint = sets_to_hints(sets, N_LAYERS, len(used), lead)
        elif policy == 'hint':
            hptr, hint = make_hints(used, N_LAYERS, k, acc, lead, rng)
        else:
            hptr, hint = np.zeros(len(used) + 1, np.int64), np.zeros((0, 2), np.int64)
        step_ms = compute_ms / N_LAYERS
        bw_pages = -1 if bw_mibs <= 0 else int(bw_mibs * MIB / PAGE * step_ms / 1000)
        sg = np.full((len(used), N_EXP), -1, dtype=np.int64)
        for i, x in enumerate(used):
            sg[i, :len(x)] = [(i % N_LAYERS) * N_EXP + e for e in x]
        r = run_cache(stream, bounds, lay['n_pages'], cap, window, CODES[policy], lay['group'], gp[0], gp[1],
                      kept, sg, hptr, hint, float(acc), policy == 'hint' and prefetch, bw_pages, beta,
                      N_LAYERS, N_LAYERS)
        rows.append(r[steady:].astype(float))
    m = np.concatenate(rows).mean(axis=0)
    pg = PAGE / MIB
    return dict(faults=m[0], read_mib=m[1] * pg, wasted_mib=m[2] * pg, ahead_mib=m[3] * pg, late=m[4],
                dense_faults=m[5])


def add_speed(d, compute_ms, fault_us):
    d['ms_per_token'] = compute_ms + d['faults'] * fault_us / 1000 if d['faults'] else float('nan')
    d['tok_s'] = 1000 / d['ms_per_token']
    return d


FETCH = {'none': (False, 0.0), 'idle': (True, None), 'instant': (True, 0.0)}


def _job(args):
    pol, kw, base = args
    lay, gp, routing, cfg = _CTX
    fetch = kw.pop('fetch', None)
    if fetch:
        pf, bw = FETCH[fetch]
        kw.update(prefetch=pf, bw_mibs=cfg['bw_mibs'] if bw is None else bw)
    kw.setdefault('k', cfg['k'])
    d = simulate(lay, gp, routing, pol, cfg['cache_mib'], cfg['window_kib'], cfg['steady'],
                 seed=cfg['seed'], compute_ms=cfg['compute_ms'], beta=cfg['beta'], **kw)
    if pol != 'opt':
        d = add_speed(d, cfg['compute_ms'], cfg['fault_us'])
    d.update(base)
    return d


def _init(routing_path, prompts, cfg):
    global _CTX
    lay = load_layout()
    routing = load_routing(routing_path)
    if prompts:
        routing = dict(list(routing.items())[:prompts])
    _CTX = (lay, group_pages(lay), routing, cfg)


def report(df, out, cfg):
    """Markdown tables and a heatmap of faults per token against LRU."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    base = df[df.policy != 'hint'].set_index('policy')
    lru = base.loc['lru']
    lines = ['# hint sweep, OLMoE at a 1,254 MiB cap (simulator/hints.py)', '',
             f"Replay of {cfg['n_prompts']} prompts of the trace study routing, decode tokens from {cfg['steady']} on, "
             f"page cache {cfg['cache_mib']:.0f} MiB, {cfg['window_kib']} KiB read-around, {cfg['k']} experts named per hint, "
             f"beta {cfg['beta']}. Speed is estimated as {cfg['compute_ms']} ms plus {cfg['fault_us']:.0f} us per fault "
             '(provisional, from one dev run) and is given only to rank the policies.', '',
             '## Policies without hints', '',
             '| Policy | Faults per token | Read per token (MiB) | Wasted (MiB) | Estimated tok/s |', '|---|---|---|---|---|']
    for pol, r in base.iterrows():
        sp = '' if pol == 'opt' else f"{r.tok_s:.2f}"
        fa = '' if pol == 'opt' else f"{r.faults:,.0f}"
        lines.append(f"| {pol} | {fa} | {r.read_mib:.1f} | {r.wasted_mib:.1f} | {sp} |")
    src = df['source'] if 'source' in df else pd.Series([np.nan] * len(df), index=df.index)
    real = df[(df.policy == 'hint') & src.notna()]
    h = df[(df.policy == 'hint') & src.isna()]
    modes = [m for m in ['none', 'idle', 'instant'] if m in set(h.fetch)]
    title = {'none': 'no fetch ahead (probability and protection only)',
             'idle': f"fetch ahead while the model computes, {cfg['bw_mibs']:.0f} MiB/s",
             'instant': 'fetch ahead completes at once (upper bound)'}
    if len(real):
        lines += ['', '## Hints from the real predictors of ', '',
                  'Previous layer is known 1 layer ahead, last token and most used here 15 layers ahead. '
                  'The probability given to a named expert is the hit rate of the predictor at that k.', '',
                  '| Predictor | k | Hit rate | Fetch ahead | Faults per token | Against LRU | Read per token (MiB) | Fetched ahead (MiB) | Estimated tok/s |',
                  '|---|---|---|---|---|---|---|---|---|']
        for _, r in real.sort_values(['source', 'k', 'fetch']).iterrows():
            lines.append(f"| {SOURCES[r.source]} | {int(r.k)} | {r.acc:g} | {r.fetch} | {r.faults:,.0f} | "
                         f"{r.faults / lru.faults:.2f} | {r.read_mib:.0f} | {r.ahead_mib:.0f} | {r.tok_s:.2f} |")
    for m in modes:
        t = h[h.fetch == m]
        for col, name, fmt in [('faults', 'Faults per token', '{:,.0f}'), ('read_mib', 'Read per token (MiB)', '{:.0f}')]:
            pv = t.pivot_table(index='lead', columns='acc', values=col)
            lines += ['', f"## Hints, {title[m]}: {name[0].lower() + name[1:]}", '',
                      f"LRU: {fmt.format(lru[col])}. Rows: lead time in layers (16 is one token). Columns: accuracy.", '',
                      '| Lead | ' + ' | '.join(f'{a:g}' for a in pv.columns) + ' |', '|---' * (len(pv.columns) + 1) + '|']
            for lead, row in pv.iterrows():
                lines.append(f'| {int(lead)} | ' + ' | '.join(fmt.format(v) for v in row) + ' |')
    open(os.path.join(out, 'hints_olmoe.md'), 'w').write('\n'.join(lines) + '\n')
    fig, axs = plt.subplots(1, len(modes), figsize=(4.2 * len(modes), 3.6), squeeze=False)
    for ax, m in zip(axs[0], modes):
        pv = h[h.fetch == m].pivot_table(index='lead', columns='acc', values='faults') / lru.faults
        im = ax.imshow(pv.values, cmap='RdBu', vmin=0, vmax=2, origin='lower', aspect='auto')
        ax.set_xticks(range(len(pv.columns)), [f'{a:g}' for a in pv.columns])
        ax.set_yticks(range(len(pv.index)), [int(x) for x in pv.index])
        for i in range(pv.shape[0]):
            for j in range(pv.shape[1]):
                ax.text(j, i, f'{pv.values[i, j]:.2f}', ha='center', va='center', fontsize=8)
        ax.set_xlabel('hint accuracy')
        ax.set_ylabel('lead time (layers)')
        ax.set_title({'none': 'no fetch ahead', 'idle': 'fetch while computing', 'instant': 'instant fetch'}[m], fontsize=10)
    fig.colorbar(im, ax=axs[0].tolist(), label='faults per token / LRU')
    fig.savefig(os.path.join(out, 'hints_olmoe.png'), dpi=150, bbox_inches='tight')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--routing', default=os.path.join(MAPS, 'routing_olmoe.csv'))
    ap.add_argument('--check-run', help='a hardware-evaluation run folder: replay its own experts.csv and compare')
    ap.add_argument('--cache-mib', type=float, default=1076.0, help='page cache at the 1,254 MiB cap (the trace study)')
    ap.add_argument('--window-kib', type=int, default=256)
    ap.add_argument('--steady', type=int, default=10)
    ap.add_argument('--prompts', type=int, default=0, help='use the first n prompts only (0 = all)')
    ap.add_argument('--grid', action='store_true')
    ap.add_argument('--acc', type=float, nargs='*', default=[0.125, 0.25, 0.385, 0.5, 0.75, 1.0])
    ap.add_argument('--lead', type=int, nargs='*', default=[1, 4, 16])
    ap.add_argument('--fetch', nargs='*', default=['none', 'idle', 'instant'])
    ap.add_argument('--k', type=int, default=TOP)
    ap.add_argument('--beta', type=float, default=0.9)
    ap.add_argument('--bw-mibs', type=float, default=1000.0, help='fetch ahead rate while the model computes')
    ap.add_argument('--compute-ms', type=float, default=25.7, help='uncapped OLMoE time per token')
    ap.add_argument('--fault-us', type=float, default=194.0, help='dev run 20261130_012329, provisional')
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('--jobs', type=int, default=1)
    ap.add_argument('--out', default=os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'results', 'modeling'))
    ap.add_argument('--report-only', action='store_true', help='redo the .md and .png from the csv')
    ap.add_argument('--resume', action='store_true', help='keep the settings already in the .partial.jsonl')
    a = ap.parse_args()

    if a.check_run:
        lay = load_layout()
        gp = group_pages(lay)
        routing = load_routing(os.path.join(a.check_run, 'experts.csv'))
        pt = pd.read_csv(os.path.join(a.check_run, 'per_token.csv'))
        pt = pt[pt.phase == 'decode'].iloc[a.steady:]
        print(f"measured  faults {pt.major_faults.mean():.0f}  read {pt.bytes_read.mean() / MIB:.1f} MiB  "
              f"{pt.latency_ns.mean() / 1e6:.0f} ms per token")
        for pol in ['lru', 'opt']:
            d = simulate(lay, gp, routing, pol, a.cache_mib, a.window_kib, a.steady)
            print(f"{pol:6s}    faults {d['faults']:.0f}  read {d['read_mib']:.1f} MiB  wasted {d['wasted_mib']:.1f}")
        return

    n_prompts = len(load_routing(a.routing)) if not a.prompts else a.prompts
    cfg = dict(cache_mib=a.cache_mib, window_kib=a.window_kib, steady=a.steady, k=a.k, seed=a.seed, beta=a.beta,
               compute_ms=a.compute_ms, fault_us=a.fault_us, bw_mibs=a.bw_mibs, n_prompts=n_prompts)
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, 'hints_olmoe.csv')
    if a.report_only:
        report(pd.read_csv(path), a.out, cfg)
        return
    jobs = [(pol, {}, dict(policy=pol)) for pol in ['lru', 'pin', 'group', 'prob', 'freq', 'opt']]
    if a.grid:
        for f in a.fetch:
            for src in ['prev', 'last', 'here']:
                for k in [TOP, 2 * TOP]:
                    p = HIT[src][k]
                    jobs.append(('hint', dict(source=src, acc=p, lead=SOURCE_LEAD[src], fetch=f, k=k),
                                 dict(policy='hint', source=src, acc=p, lead=SOURCE_LEAD[src], fetch=f, k=k)))
            for lead in a.lead:
                for acc in a.acc:
                    jobs.append(('hint', dict(acc=acc, lead=lead, fetch=f),
                                 dict(policy='hint', acc=acc, lead=lead, fetch=f)))
    part = path.replace('.csv', '.partial.jsonl')
    done = []
    if a.resume and os.path.exists(part):
        done = pd.read_json(part, lines=True).to_dict('records')
    def key(d):
        out = []
        for c in ['policy', 'source', 'acc', 'lead', 'fetch', 'k']:
            v = d.get(c)
            out.append(f'{float(v):g}' if isinstance(v, (int, float, np.number)) and not isinstance(v, bool) else str(v))
        return tuple(out)

    have = {key({c: (None if pd.isna(v) else v) for c, v in d.items()}) for d in done}
    todo = [j for j in jobs if key(j[2]) not in have]
    print(f'{len(jobs)} settings, {len(todo)} to run', flush=True)

    def save(d):
        with open(part, 'a') as f:
            f.write(json.dumps({x: (float(y) if isinstance(y, (float, np.floating)) else y) for x, y in d.items()}) + '\n')
        print({x: (round(float(y), 2) if isinstance(y, (float, np.floating)) else y) for x, y in d.items()}, flush=True)

    if a.jobs > 1:
        from multiprocessing import Pool
        with Pool(a.jobs, initializer=_init, initargs=(a.routing, a.prompts, cfg)) as pool:
            for d in pool.imap_unordered(_job, todo):
                save(d)
    else:
        _init(a.routing, a.prompts, cfg)
        for j in todo:
            save(_job(j))
    rows = pd.read_json(part, lines=True).to_dict('records') if os.path.exists(part) else []
    df = pd.DataFrame(rows)
    df.to_csv(path, index=False, float_format='%.4f')
    if a.grid:
        report(df, a.out, cfg)
    print('wrote', path)


if __name__ == '__main__':
    main()
