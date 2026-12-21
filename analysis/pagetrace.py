"""Read a page_reads.csv.gz in chunks.

A full trace holds tens of millions of rows, too many to load at once on a 15 GB laptop.
scan() reads the file once and keeps only per-token counts, the page cache state rebuilt
from add and evict rows, the order of faults against the order of use, and the rows of a
few tokens for the staircase plot.

Use
  from pagetrace import scan, load_tensor_map
  tmap = load_tensor_map('experiments/page-traces/results', 'tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf')
  res = scan('experiments/page-traces/data/<run_id>/page_reads.csv.gz', tmap, phase_of, keep_tokens={2, 3, 4})
"""

import csv
import glob
import os

import numpy as np
import pandas as pd

PAGE = 4096

# Results from the trace study on are split into topic folders. runs.csv and the trace summaries stay at the top.
RESULT_DIRS = [('tensor_map_', 'maps'), ('expert_map_', 'maps'), ('gguf_', 'maps'), ('routing_', 'maps'),
               ('per_token_', 'tokens'), ('trace_tokens_', 'tokens'), ('speed_', 'tokens'),
               ('staircase_', 'order'),
               ('kept_', 'kept'), ('by_offset_', 'kept'), ('by_slot_', 'kept'),
               ('age_', 'evictions'), ('heat_', 'evictions'), ('evictors_', 'evictions'),
               ('folios_', 'evictions'), ('ahead_', 'evictions'),
               ('replay_', 'simulator'), ('bounds_', 'simulator'), ('dropbehind_', 'simulator'),
               ('experts_', 'olmoe'), ('olmoe_', 'olmoe'),
               ('zone_', 'zones'), ('evict_groups_', 'zones'),
               ('predictors_', 'olmoe')]


def result_path(results, name):
    """Path of a results file inside its topic folder (created if missing)."""
    for prefix, sub in RESULT_DIRS:
        if name.startswith(prefix):
            os.makedirs(os.path.join(results, sub), exist_ok=True)
            return os.path.join(results, sub, name)
    return os.path.join(results, name)
COLS = ['timestamp_ns', 'token_index', 'file_offset', 'length', 'tid', 'kind']
KINDS = ['add', 'mmap_fault', 'evict']

# Order of use inside one layer. Covers the llama, qwen3 and olmoe tensors in the maps.
LAYER_ORDER = ['attn_norm', 'attn_q', 'attn_q_norm', 'attn_k', 'attn_k_norm', 'attn_v', 'attn_output',
               'ffn_norm', 'ffn_gate_inp', 'ffn_up', 'ffn_gate', 'ffn_down',
               'ffn_up_exps', 'ffn_gate_exps', 'ffn_down_exps']


def use_rank(name, n_layers):
    """Position of a tensor in the order one decode step uses it."""
    if name.startswith('token_embd'):
        return -1
    if name.startswith('blk.'):
        layer, rest = name.split('.')[1:3]
        k = LAYER_ORDER.index(rest) if rest in LAYER_ORDER else len(LAYER_ORDER)
        return int(layer) * 100 + k
    if name.startswith('output_norm'):
        return n_layers * 100
    return n_layers * 100 + 1


def load_tensor_map(results, model):
    """Tensor map of one model file, sorted by offset, with use order and layer per tensor."""
    for path in glob.glob(os.path.join(results, 'maps', 'tensor_map_*.csv')) + glob.glob(os.path.join(results, 'tensor_map_*.csv')):
        rows = list(csv.DictReader(open(path, encoding='utf-8')))
        if not rows or rows[0]['model'] != model:
            continue
        n_layers = max(int(r['layer']) for r in rows if r['layer'] != '') + 1
        rows.sort(key=lambda r: int(r['file_offset']))
        return {
            'name': [r['tensor'] for r in rows],
            'start': np.array([int(r['file_offset']) for r in rows], dtype=np.int64),
            'end': np.array([int(r['file_offset']) + int(r['length']) for r in rows], dtype=np.int64),
            'layer': np.array([int(r['layer']) if r['layer'] != '' else
                               (-1 if r['tensor'].startswith('token_embd') else n_layers) for r in rows]),
            'rank': np.array([use_rank(r['tensor'], n_layers) for r in rows]),
            'n_layers': n_layers,
        }
    return None


def load_expert_groups(results, model, n_pages):
    """Group per 4 KiB page from expert_map_<model>.csv: layer * experts + expert, -1 elsewhere.
    Returns (group array, list of {layer, expert} per group), or (None, None) without a map."""
    for path in glob.glob(os.path.join(results, 'maps', 'expert_map_*.csv')) + glob.glob(os.path.join(results, 'expert_map_*.csv')):
        df = pd.read_csv(path)
        if df.empty or df['model'].iloc[0] != model:
            continue
        n_exp = int(df['expert_id'].max()) + 1
        group = np.full(n_pages, -1, dtype=np.int32)
        for r in df.itertuples():
            g = int(r.layer) * n_exp + int(r.expert_id)
            a, b = int(r.file_offset) // PAGE, -(-(int(r.file_offset) + int(r.length)) // PAGE)
            group[a:min(b, n_pages)] = g
        names = [{'layer': g // n_exp, 'expert': g % n_exp} for g in range(int(df['layer'].max() + 1) * n_exp)]
        return group, names
    return None, None


def tensor_of(tmap, offsets):
    """Index into the tensor map for each offset, -1 for the header and padding."""
    i = np.searchsorted(tmap['start'], offsets, side='right') - 1
    ok = (i >= 0) & (offsets < tmap['end'][np.clip(i, 0, None)])
    return np.where(ok, i, -1)


def use_layout(tmap, n_pages):
    """Position of every 4 KiB page in the order of use, in bytes, and the position where its
    tensor ends. -1 for the header, padding and the embedding table (one row used per token)."""
    size = np.where(tmap['layer'] >= 0, tmap['end'] - tmap['start'], 0)   # the embedding table is left out
    order = np.argsort(tmap['rank'], kind='stable')
    cum = np.zeros(len(size), dtype=np.int64)
    cum[order] = np.r_[0, np.cumsum(size[order])[:-1]]
    t = tensor_of(tmap, np.arange(n_pages, dtype=np.int64) * PAGE)
    ok = t >= 0
    ok[ok] = tmap['layer'][t[ok]] >= 0
    tc = np.clip(t, 0, None)
    pos = np.where(ok, cum[tc] + np.arange(n_pages, dtype=np.int64) * PAGE - tmap['start'][tc], -1)
    end = np.where(ok, cum[tc] + size[tc], -1)
    return pos, end, int(size.sum())


AGE_BIN = 4 * 2 ** 20
SLOTS = 32                                               # 4 KiB pages in a 128 KiB readahead window
AHEAD_EDGES_MIB = [-1e9, -1, 0, 0.5, 1, 2, 4, 8, 16, 32, 64, 128, 256, 1e9]


def expand_pages(offsets, lengths):
    """One entry per 4 KiB page covered by each (offset, length) range."""
    first = offsets // PAGE
    n = np.maximum(1, -(-(offsets + lengths) // PAGE) - first)
    rep = np.repeat(np.arange(len(first)), n)
    step = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    return first[rep] + step, rep


def token_groups(path, chunksize=2_000_000, cols=COLS):
    """Yields (token_index, rows) in file order. Rows of one token never span two yields."""
    carry = None
    for chunk in pd.read_csv(path, usecols=cols, chunksize=chunksize,
                             dtype={'timestamp_ns': np.int64, 'token_index': np.int64,
                                    'file_offset': np.int64, 'length': np.int64, 'tid': np.int64,
                                    'kind': 'category', 'pfn': np.int64}):
        if carry is not None:
            chunk = pd.concat([carry, chunk], ignore_index=True)
        tok = chunk['token_index'].to_numpy()
        cuts = np.flatnonzero(np.diff(tok)) + 1
        starts = np.r_[0, cuts]
        ends = np.r_[cuts, len(chunk)]
        for s, e in zip(starts[:-1], ends[:-1]):
            yield int(tok[s]), chunk.iloc[s:e]
        carry = chunk.iloc[starts[-1]:ends[-1]]
    if carry is not None and len(carry):
        yield int(carry['token_index'].iloc[0]), carry


def order_stats(layers, ranks):
    """How closely a sequence of events follows the order of use."""
    if len(layers) < 2:
        return np.nan, np.nan
    forward = float(np.mean(np.diff(layers) >= 0))
    r = pd.Series(ranks).rank().to_numpy()
    if r.std() == 0:
        return forward, np.nan
    rho = np.corrcoef(np.arange(len(r)), r)[0, 1]   # Spearman: Pearson on ranks, no scipy needed
    return forward, float(rho)


def zone_of(pfn, zone_starts, zone_end):
    """Zone index of each pfn from the zone start pfns (sorted), -1 outside every zone or for pfn 0."""
    z = np.searchsorted(zone_starts, pfn, side='right') - 1
    return np.where((pfn < zone_starts[0]) | (pfn >= zone_end), -1, z)


def scan(path, tmap, phase_of, file_size=None, keep_tokens=(), steady_from=10, chunksize=2_000_000, windows=None,
         age_bin=AGE_BIN, heat_bins=128, page_group=None, zones=None, on_token=None):
    """One pass over a page trace. phase_of maps token_index to warmup, prefill or decode.
    windows maps token_index to the (start_ns, end_ns) of its call, to count reads between calls.
    page_group, if given, is an int array with a group per 4 KiB page (-1 for none), for example
    the expert of every OLMoE page. Bytes read and evicted per group and token are then counted.
    zones, if given, is (start pfns, end pfn) of the memory zones (docs/setup.md). The trace then
    needs its pfn column, and reads, evictions, cache size, kept pages and eviction ages are also
    counted per zone.
    on_token, if given, is called after every token as on_token(tok, rows, evicted, steady), where
    evicted holds the page, age, time and length of each evicted page of a steady token (or None)."""
    if file_size is None:
        file_size = int(tmap['end'].max())
    n_pages = -(-file_size // PAGE)
    resident = np.zeros(n_pages, dtype=bool)
    page_pos, page_end, model_bytes = use_layout(tmap, n_pages)
    st = {
        'n_pages': n_pages, 'model_bytes': model_bytes, 'age_bin': age_bin, 'heat_bins': heat_bins,
        'page_pos': page_pos, 'page_end': page_end,
        'kept_count': np.zeros(n_pages, dtype=np.int32),     # steady decode tokens a page stayed in cache through
        'add_count': np.zeros(n_pages, dtype=np.int32),      # times a page was read in steady decode tokens
        'last_add': np.full(n_pages, -1, dtype=np.int64),    # time of the last add of each page
        'last_add_cls': np.zeros(n_pages, dtype=np.int8),    # 1 if that add came after its tensor was done
        'age_hist': np.zeros(-(-model_bytes // age_bin), dtype=np.int64),   # evicted bytes by time since last use
        'ahead_hist': np.zeros(len(AHEAD_EDGES_MIB) - 1, dtype=np.int64),  # added bytes by distance ahead of use
        'age_sum': np.zeros(n_pages, dtype=np.float64),      # per page: summed age at eviction, steady tokens
        'age_n': np.zeros(n_pages, dtype=np.int32),
        'slot_sum': np.zeros(SLOTS, dtype=np.float64),       # age at eviction by page slot in a 128 KiB window
        'slot_young': np.zeros(SLOTS, dtype=np.int64),
        'slot_n': np.zeros(SLOTS, dtype=np.int64),
        'model_tids': set(),                                 # threads that fault on the model, the model's own
        'evictors': {},                                      # tid: [pages, age sum, young pages], steady tokens
        'folios': {},                                        # (kind, length): [rows, bytes], steady tokens
        'folio_age': {},                                     # evict length: [pages, age sum, young pages]
        'heat': {},                                          # token: (added bytes, evicted bytes) per order-of-use bin
        'groups': {},                                        # token: (added bytes, evicted bytes) per page group
        'page_group': page_group,
        'prev_front': None, 'steady_tokens': 0,
    }
    nz = 0
    if zones is not None:
        z_starts, z_end = np.asarray(zones[0], dtype=np.int64), int(zones[1])
        nz = len(z_starts)
        st['n_zones'] = nz
        st['page_zone'] = np.full(n_pages, -1, dtype=np.int8)   # zone of each cached page, -1 if not cached
        st['age_hist_zone'] = np.zeros((nz, len(st['age_hist'])), dtype=np.int64)
    kept_prev = np.zeros(n_pages, dtype=bool)            # kept through the previous decode token
    ev_prev = None                                       # pages evicted in the previous decode token
    page_tensor = tensor_of(tmap, np.arange(n_pages, dtype=np.int64) * PAGE)
    keep_tokens = set(keep_tokens)
    per_tok, kept_rows = {}, []
    last_ts = -1
    back_n, back_max = 0, 0                              # rows earlier than the row before them
    for tok, g in token_groups(path, chunksize, COLS + ['pfn'] if nz else COLS):
        ts = g['timestamp_ns'].to_numpy()
        step = np.diff(np.r_[last_ts, ts]) if last_ts >= 0 else np.diff(ts)
        back = step[step < 0]
        back_n += len(back)
        back_max = max(back_max, int(-back.min()) if len(back) else 0)
        last_ts = max(last_ts, int(ts.max()))
        kind = g['kind'].astype(str).to_numpy()
        off = g['file_offset'].to_numpy()
        ln = g['length'].to_numpy()
        tid = g['tid'].to_numpy()
        phase = 'load' if tok == -1 else phase_of(tok)
        if tok not in per_tok:
            per_tok[tok] = {'token_index': tok, 'phase': phase, 'add_bytes': 0, 'evict_bytes': 0,
                            'faults': 0, 'kept_bytes': 0, 'kept_again_bytes': 0, 'resident_bytes': 0,
                            'add_bytes_outside': 0, 'evict_unused_bytes': 0,
                            'evict_unused_behind_bytes': 0, 'add_far_ahead_bytes': 0,
                            'evict_age_sum_mib': 0.0, 'evict_aged_pages': 0, 'evict_young_bytes': 0,
                            'evict_by_model_bytes': 0, 'evict_overlap': np.nan,
                            'fault_forward': np.nan, 'fault_rho': np.nan, 'threads': 0}
            for z in range(nz):
                per_tok[tok].update({f'add_bytes_z{z}': 0, f'evict_bytes_z{z}': 0,
                                     f'kept_bytes_z{z}': 0, f'resident_bytes_z{z}': 0})
        rec = per_tok[tok]
        is_add, is_ev, is_f = kind == 'add', kind == 'evict', kind == 'mmap_fault'
        rec['add_bytes'] += int(ln[is_add].sum())
        if windows and tok in windows:
            w0, w1 = windows[tok]
            out = is_add & ((ts < w0) | (ts > w1))
            rec['add_bytes_outside'] += int(ln[out].sum())
        rec['evict_bytes'] += int(ln[is_ev].sum())
        rec['faults'] += int(is_f.sum())
        rec['threads'] = max(rec['threads'], len(np.unique(tid[is_f])))
        st['model_tids'].update(np.unique(tid[is_f]).tolist())
        decode = phase == 'decode'
        steady = decode and tok >= steady_from

        # page cache state: the last add or evict of each page wins
        ae = is_add | is_ev
        pg, src = expand_pages(off[ae], ln[ae])
        inside = pg < n_pages
        pg, src = pg[inside], src[inside]
        was_add = is_add[ae][src]
        zpg = zone_of(g['pfn'].to_numpy()[ae], z_starts, z_end)[src] if nz else None   # zone per page event
        st['_evicted'] = None
        if len(pg):
            st['prev_front'] = page_ages(st, rec, decode, steady, ts, is_f, off, ae, pg, src, was_add, ln, tid, zpg)
        if on_token is not None:
            on_token(tok, g, st['_evicted'], steady)
        if steady:
            folio_counts(st, kind, ln)
        before = resident.copy()
        evicted = np.zeros(n_pages, dtype=bool)
        evicted[pg[~was_add]] = True
        added = np.zeros(n_pages, dtype=bool)
        added[pg[was_add]] = True
        kept = before & ~evicted & ~added
        if len(pg):
            rev = pg[::-1]
            u, first = np.unique(rev, return_index=True)
            resident[u] = was_add[::-1][first]
            if nz:
                st['page_zone'][u] = np.where(was_add[::-1][first], zpg[::-1][first], -1)
        rec['kept_bytes'] += int(kept.sum()) * PAGE
        if nz:
            pz = st['page_zone']
            for name, sel in (('add', zpg[was_add]), ('evict', zpg[~was_add]), ('kept', pz[kept])):
                c = np.bincount(sel[sel >= 0], minlength=nz)
                for z in range(nz):
                    rec[f'{name}_bytes_z{z}'] += int(c[z]) * PAGE
            c = np.bincount(pz[pz >= 0], minlength=nz)
            for z in range(nz):
                rec[f'resident_bytes_z{z}'] = int(c[z]) * PAGE
        if decode:
            rec['kept_again_bytes'] += int((kept & kept_prev).sum()) * PAGE    # same pages as last token
            kept_prev = kept
            if ev_prev is not None:
                union = int((evicted | ev_prev).sum())
                rec['evict_overlap'] = int((evicted & ev_prev).sum()) / union if union else np.nan
            ev_prev = evicted
            heat_counts(st, tok, pg, was_add)
        rec['resident_bytes'] = int(resident.sum()) * PAGE
        if steady:
            st['steady_tokens'] += 1
            st['kept_count'] += kept
            np.add.at(st['add_count'], pg[was_add], 1)

        # fault order against the order of use, decode tokens only
        if decode and is_f.any():
            t = tensor_of(tmap, off[is_f])
            t = t[t >= 0]
            rec['fault_forward'], rec['fault_rho'] = order_stats(tmap['layer'][t], tmap['rank'][t])

        if tok in keep_tokens:
            kept_rows.append(g.assign(kind=kind))
    tokens = pd.DataFrame(sorted(per_tok.values(), key=lambda r: r['token_index']))
    kept_df = pd.concat(kept_rows, ignore_index=True) if kept_rows else pd.DataFrame(columns=COLS)
    st.update({'tokens': tokens, 'events': kept_df, 'timestamps_back': back_n, 'timestamps_back_max_ns': back_max,
               'page_tensor': page_tensor})
    return st


def folio_counts(st, kind, ln):
    """Rows and bytes of add and evict events by length, one steady token."""
    for k in ('add', 'evict'):
        lengths, counts = np.unique(ln[kind == k], return_counts=True)
        for length, c in zip(lengths.tolist(), counts.tolist()):
            r = st['folios'].setdefault((k, length), [0, 0])
            r[0] += c
            r[1] += c * length


def heat_counts(st, tok, pg, was_add):
    """Bytes added and evicted in one decode token per bin of the order of use, and per page group."""
    pos = st['page_pos'][pg]
    ok = pos >= 0
    nb = st['heat_bins']
    b = np.minimum(pos[ok] * nb // max(st['model_bytes'], 1), nb - 1)
    a = was_add[ok]
    st['heat'][tok] = (np.bincount(b[a], minlength=nb) * PAGE, np.bincount(b[~a], minlength=nb) * PAGE)
    grp = st['page_group']
    if grp is not None:
        gi = grp[pg]
        ok = gi >= 0
        n = int(grp.max()) + 1
        st['groups'][tok] = (np.bincount(gi[ok & was_add], minlength=n) * PAGE,
                             np.bincount(gi[ok & ~was_add], minlength=n) * PAGE)


def page_ages(st, rec, decode, steady, ts, is_f, off, ae, pg, src, was_add, ln, tid, zpg=None):
    """Ages of evicted pages and distance of added pages from the read front, for one token.

    The read front is the furthest position in the order of use reached by the faults so far in
    the token, after a rolling median over 31 faults. A page counts as used once the front has
    reached the end of its tensor: llama.cpp finishes one operation on every thread before the next
    starts. An add that comes after its tensor is done is read behind the front (class 1).
    Returns this token's front."""
    page_pos, page_end, model_bytes = st['page_pos'], st['page_end'], st['model_bytes']
    front = None
    if decode:
        fpos = page_pos[np.minimum(off[is_f] // PAGE, len(page_pos) - 1)]
        fts = ts[is_f]
        keep = fpos >= 0
        fpos, fts = fpos[keep], fts[keep]
        if len(fpos):
            o = np.argsort(fts, kind='stable')
            # a rolling median drops single stray faults (a page shared with a neighbour tensor)
            w = min(31, len(o) // 10) | 1                  # 31 on a real token, 1 on a tiny one
            med = pd.Series(fpos[o]).rolling(w, min_periods=1, center=True).median().to_numpy().astype(np.int64)
            front = (fts[o], np.maximum.accumulate(med))
    t_ev = ts[ae][src]
    order = np.lexsort((np.arange(len(pg)), t_ev, pg))
    pgs, tss, adds = pg[order], t_ev[order], was_add[order]
    lens, tids = ln[ae][src][order], tid[ae][src][order]
    zz = zpg[order] if zpg is not None else None
    pos = page_pos[pgs]
    end = page_end[pgs]
    if front is not None:
        f_ts, f_val = front
        i = np.searchsorted(f_ts, tss, side='right') - 1
        f = np.where(i >= 0, f_val[np.clip(i, 0, None)], 0)
        cls = (adds & (pos >= 0) & (end <= f)).astype(np.int64)
    else:
        cls = np.zeros(len(pgs), dtype=np.int64)
    # last add before each row (time and class), inside this token, else from earlier tokens
    t0 = int(tss.min())
    _, grp = np.unique(pgs, return_inverse=True)
    base = grp.astype(np.int64) << 41
    run = np.maximum.accumulate(base + np.where(adds, ((tss - t0 + 1) << 1) | cls, 0))
    inside = run - base
    prev_add = np.where(inside > 0, (inside >> 1) - 1 + t0, st['last_add'][pgs])
    prev_cls = np.where(inside > 0, inside & 1, st['last_add_cls'][pgs])
    if adds.any():
        ap, at, ac = pgs[adds][::-1], tss[adds][::-1], cls[adds][::-1]
        u, first = np.unique(ap, return_index=True)
        st['last_add'][u] = at[first]                 # latest add of each page
        st['last_add_cls'][u] = ac[first]
    if front is None:
        return None
    valid = pos >= 0
    ev = valid & ~adds
    age = np.where(pos <= f, f - pos, f + model_bytes - pos)
    # when the read front last passed the end of the page's tensor
    passed_now = end <= f
    j = np.searchsorted(f_val, end, side='left')
    t_pass = np.where(passed_now, f_ts[np.clip(j, 0, len(f_ts) - 1)], -1)
    if st['prev_front'] is not None:
        p_ts, p_val = st['prev_front']
        k = np.searchsorted(p_val, end, side='left')
        # a token uses every tensor, so a tensor the front never passed was done by the end of that token
        t_prev = np.where(k < len(p_val), p_ts[np.minimum(k, len(p_ts) - 1)], f_ts[0])
        t_pass = np.where(passed_now, t_pass, t_prev)
    unused = ev & (prev_add >= 0) & (prev_add > t_pass)
    young = ev & (age < model_bytes // 2)                 # evicted less than half a token after use
    by_model = np.isin(tids, list(st['model_tids'])) if st['model_tids'] else np.zeros(len(tids), dtype=bool)
    rec['evict_age_sum_mib'] += float(age[ev].sum()) / 2 ** 20     # per evicted page, divide by evict_aged_pages
    rec['evict_aged_pages'] += int(ev.sum())
    rec['evict_young_bytes'] += int(young.sum()) * PAGE
    rec['evict_unused_bytes'] += int(unused.sum()) * PAGE
    rec['evict_unused_behind_bytes'] += int((unused & (prev_cls == 1)).sum()) * PAGE
    rec['evict_by_model_bytes'] += int((ev & by_model).sum()) * PAGE
    ad = valid & adds
    dist = pos - f
    dist = np.where(dist < -model_bytes // 2, dist + model_bytes, dist)
    rec['add_far_ahead_bytes'] += int((ad & (dist > 8 * 2 ** 20)).sum()) * PAGE
    if steady:
        a = age[ev]
        np.add.at(st['age_hist'], np.minimum(a // st['age_bin'], len(st['age_hist']) - 1), PAGE)
        st['_evicted'] = {'page': pgs[ev], 'age': a, 'ts': tss[ev], 'length': lens[ev]}
        if zz is not None:
            m = ev & (zz >= 0)
            np.add.at(st['age_hist_zone'], (zz[m], np.minimum(age[m] // st['age_bin'], len(st['age_hist']) - 1)), PAGE)
        np.add.at(st['age_sum'], pgs[ev], a)
        np.add.at(st['age_n'], pgs[ev], 1)
        sl = pgs[ev] % SLOTS
        np.add.at(st['slot_sum'], sl, a.astype(np.float64))
        np.add.at(st['slot_young'], sl, young[ev].astype(np.int64))
        np.add.at(st['slot_n'], sl, 1)
        b = np.searchsorted(np.array(AHEAD_EDGES_MIB) * 2 ** 20, dist[ad], side='right') - 1
        np.add.at(st['ahead_hist'], np.clip(b, 0, len(st['ahead_hist']) - 1), PAGE)
        for key, table, sel in (('tid', st['evictors'], tids[ev]), ('len', st['folio_age'], lens[ev])):
            df = pd.DataFrame({'k': sel, 'age': a, 'young': young[ev]}).groupby('k').agg(
                n=('age', 'size'), s=('age', 'sum'), y=('young', 'sum'))
            for k_, r in df.iterrows():
                acc = table.setdefault(int(k_), [0, 0.0, 0])
                acc[0] += int(r['n'])
                acc[1] += float(r['s'])
                acc[2] += int(r['y'])
    return front


def age_table(res):
    """Evicted MiB per steady token by how long ago the page was used, in MiB of the order of use."""
    n = max(res['steady_tokens'], 1)
    h = res['age_hist']
    edges = np.arange(len(h) + 1) * res['age_bin'] / 2 ** 20
    return pd.DataFrame({'age_from_mib': edges[:-1], 'age_to_mib': edges[1:],
                         'evicted_mib_per_token': (h / n / 2 ** 20).round(3)})


def zone_age_table(res, names):
    """Evicted MiB per steady token by zone and age at eviction, in MiB of the order of use."""
    n = max(res['steady_tokens'], 1)
    h = res['age_hist_zone']
    edges = np.arange(h.shape[1] + 1) * res['age_bin'] / 2 ** 20
    df = pd.DataFrame({'age_from_mib': edges[:-1], 'age_to_mib': edges[1:]})
    for z, name in enumerate(names):
        df[f'{name}_mib_per_token'] = (h[z] / n / 2 ** 20).round(3)
    return df


def ahead_table(res):
    """Added MiB per steady token by distance ahead of the read front, in MiB of the order of use."""
    n = max(res['steady_tokens'], 1)
    e = AHEAD_EDGES_MIB
    return pd.DataFrame({'ahead_from_mib': e[:-1], 'ahead_to_mib': e[1:],
                         'added_mib_per_token': (res['ahead_hist'] / n / 2 ** 20).round(3)})


def evictor_table(res):
    """Evicted MiB per steady token by thread, with the age at eviction. Threads that fault on the
    model are the model's own (direct reclaim), the others are kernel threads such as kswapd."""
    n = max(res['steady_tokens'], 1)
    rows = [{'tid': t, 'model_thread': t in res['model_tids'], 'evicted_mib_per_token': round(v[0] * PAGE / n / 2 ** 20, 2),
             'evict_age_mib': round(v[1] / max(v[0], 1) / 2 ** 20, 1), 'young_share': round(v[2] / max(v[0], 1), 4)}
            for t, v in res['evictors'].items()]
    return pd.DataFrame(rows).sort_values('evicted_mib_per_token', ascending=False) if rows else pd.DataFrame()


def folio_table(res):
    """Add and evict events by length (folio size), per steady token, and the age at eviction."""
    n = max(res['steady_tokens'], 1)
    rows = []
    for (k, length), (c, b) in sorted(res['folios'].items()):
        r = {'kind': k, 'length_kib': length // 1024, 'rows_per_token': round(c / n, 1),
             'mib_per_token': round(b / n / 2 ** 20, 2)}
        if k == 'evict' and length in res['folio_age']:
            v = res['folio_age'][length]
            r['evict_age_mib'] = round(v[1] / max(v[0], 1) / 2 ** 20, 1)
            r['young_share'] = round(v[2] / max(v[0], 1), 4)
        rows.append(r)
    return pd.DataFrame(rows)


def heat_table(res, which=1):
    """Evicted (which=1) or added (which=0) MiB per decode token and bin of the order of use."""
    nb = res['heat_bins']
    edge = res['model_bytes'] / nb / 2 ** 20
    rows = {t: (v[which] / 2 ** 20).round(3) for t, v in sorted(res['heat'].items())}
    df = pd.DataFrame.from_dict(rows, orient='index', columns=[f'{i * edge:.1f}' for i in range(nb)])
    df.index.name = 'token_index'
    return df


def group_table(res, names=None):
    """Bytes read and evicted per page group (e.g. expert) and decode token, rows with any traffic only."""
    rows = []
    for t, (a, e) in sorted(res['groups'].items()):
        for g in np.flatnonzero((a > 0) | (e > 0)):
            r = {'token_index': t, 'group': int(g), 'read_kib': int(a[g] // 1024), 'evict_kib': int(e[g] // 1024)}
            if names is not None:
                r.update(names[int(g)])
            rows.append(r)
    return pd.DataFrame(rows)


def kept_histogram(res, bins=20):
    """How many weight pages were kept through what share of the steady tokens."""
    n = max(res['steady_tokens'], 1)
    used = res['page_tensor'] >= 0
    share = res['kept_count'][used] / n
    counts, edges = np.histogram(share, bins=bins, range=(0, 1))
    return pd.DataFrame({'kept_share_from': edges[:-1].round(3), 'kept_share_to': edges[1:].round(3),
                         'mib': (counts * PAGE / 2 ** 20).round(2)})


def slot_table(res):
    """Age at eviction by the page's place inside its 128 KiB window of the file."""
    n = np.maximum(res['slot_n'], 1)
    return pd.DataFrame({'slot': np.arange(SLOTS), 'evicted_pages': res['slot_n'],
                         'evict_age_mib': (res['slot_sum'] / n / 2 ** 20).round(1),
                         'young_share': (res['slot_young'] / n).round(4)})


def offset_table(res, bin_mib=1):
    """Per 1 MiB of the file: mean age at eviction, share kept through a token, reads per token."""
    n = max(res['steady_tokens'], 1)
    per = int(bin_mib * 2 ** 20 // PAGE)
    nb = -(-res['n_pages'] // per)
    pad = nb * per - res['n_pages']
    f = lambda x: np.r_[x, np.zeros(pad, dtype=x.dtype)].reshape(nb, per).sum(axis=1)
    used = f((res['page_tensor'] >= 0).astype(np.int64))
    age_n = f(res['age_n'].astype(np.int64))
    return pd.DataFrame({'file_offset_mib': np.arange(nb) * bin_mib,
                         'evict_age_mib': np.where(age_n > 0, f(res['age_sum']) / np.maximum(age_n, 1) / 2 ** 20, np.nan).round(1),
                         'kept_share': (f(res['kept_count'].astype(np.int64)) / np.maximum(used, 1) / n).round(4),
                         'reads_per_token': (f(res['add_count'].astype(np.int64)) / np.maximum(used, 1) / n).round(4)})


def tensor_table(res, tmap):
    """Share of each tensor kept in cache through a steady decode token, and reads per token."""
    n = max(res['steady_tokens'], 1)
    pt = res['page_tensor']
    rows = []
    for i, name in enumerate(tmap['name']):
        m = pt == i
        if not m.any():
            continue
        rows.append({'tensor': name, 'layer': int(tmap['layer'][i]), 'use_rank': int(tmap['rank'][i]),
                     'file_offset': int(tmap['start'][i]), 'mib': round(m.sum() * PAGE / 2 ** 20, 2),
                     'kept_share': round(float(res['kept_count'][m].mean()) / n, 4),
                     'reads_per_token': round(float(res['add_count'][m].mean()) / n, 4),
                     'evict_age_mib': round(float(res['age_sum'][m].sum() / max(res['age_n'][m].sum(), 1)) / 2 ** 20, 1)})
    return pd.DataFrame(rows)
