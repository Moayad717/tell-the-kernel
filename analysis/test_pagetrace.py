"""Checks for pagetrace.py on small traces built here.

Run: python analysis/test_pagetrace.py
"""

import csv
import gzip
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import pagetrace as pg  # noqa: E402

MODEL = 'test-model.gguf'
P = pg.PAGE


def write_map(root):
    # file order: output, blk.1.attn_q, blk.0.attn_q, blk.0.attn_norm. Use order is the reverse.
    rows = [('output.weight', '', 0, 4 * P), ('blk.1.attn_q.weight', 1, 4 * P, 4 * P),
            ('blk.0.attn_q.weight', 0, 8 * P, 4 * P), ('blk.0.attn_norm.weight', 0, 12 * P, 4 * P)]
    path = os.path.join(root, 'tensor_map_test.csv')
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['model', 'tensor', 'layer', 'file_offset', 'length', 'dtype', 'shape'])
        for name, layer, off, ln in rows:
            w.writerow([MODEL, name, layer, off, ln, 'F32', '1'])
    return pg.load_tensor_map(root, MODEL)


def write_trace(path, events, pfn=None):
    # pfn, if given, maps a file offset to a page frame number, written for add and evict rows
    with gzip.open(path, 'wt', newline='') as f:
        w = csv.writer(f)
        w.writerow(['run_id', 'timestamp_ns', 'token_index', 'file_offset', 'length', 'tid', 'kind', 'phase']
                   + (['pfn'] if pfn else []))
        for i, ev in enumerate(events):
            tok, off, ln, kind = ev[:4]
            row = ['r', 1000 + i, tok, off, ln, ev[4] if len(ev) > 4 else 5, kind, 'decode']
            if pfn:
                row.append(0 if kind == 'mmap_fault' else pfn(off))
            w.writerow(row)


def test_use_order():
    with tempfile.TemporaryDirectory() as root:
        tm = write_map(root)
        assert tm['n_layers'] == 2
        order = [tm['name'][i] for i in np.argsort(tm['rank'])]
        assert order == ['blk.0.attn_norm.weight', 'blk.0.attn_q.weight', 'blk.1.attn_q.weight', 'output.weight'], order
        assert list(pg.tensor_of(tm, np.array([0, 5 * P, 15 * P, 16 * P]))) == [0, 1, 3, -1]
    print('ok  tensor map sorted, use order and offset lookup')


def test_cache_state_and_kept():
    with tempfile.TemporaryDirectory() as root:
        tm = write_map(root)
        tr = os.path.join(root, 'page_reads.csv.gz')
        ev = [(-1, 0, 16 * P, 'add'),                        # load: whole file cached
              (0, 0, 4 * P, 'evict'), (0, 0, 2 * P, 'add'),   # token 0: output evicted, half read back
              (1, 12 * P, P, 'mmap_fault'), (1, 8 * P, P, 'mmap_fault'), (1, 4 * P, P, 'mmap_fault'),
              (1, 2 * P, 2 * P, 'add')]                       # token 1: faults in use order, 2 pages read
        write_trace(tr, ev)
        res = pg.scan(tr, tm, lambda t: 'decode', steady_from=1, chunksize=2)   # tiny chunks split tokens
        t = res['tokens'].set_index('token_index')
        assert res['timestamps_back'] == 0
        assert t.loc[-1, 'resident_bytes'] == 16 * P and t.loc[-1, 'phase'] == 'load'
        assert t.loc[0, 'add_bytes'] == 2 * P and t.loc[0, 'evict_bytes'] == 4 * P
        assert t.loc[0, 'kept_bytes'] == 12 * P and t.loc[0, 'resident_bytes'] == 14 * P
        assert t.loc[1, 'kept_bytes'] == 14 * P and t.loc[1, 'resident_bytes'] == 16 * P
        assert t.loc[1, 'faults'] == 3 and t.loc[1, 'fault_forward'] == 1.0 and t.loc[1, 'fault_rho'] == 1.0
        tab = pg.tensor_table(res, tm).set_index('tensor')
        assert tab.loc['output.weight', 'kept_share'] == 0.5 and tab.loc['output.weight', 'reads_per_token'] == 0.5
        assert tab.loc['blk.0.attn_norm.weight', 'kept_share'] == 1.0
        assert t.loc[1, 'kept_again_bytes'] == 12 * P                 # the 12 pages kept in token 0 again
        h = pg.kept_histogram(res)
        assert abs(h['mib'].sum() - 0.0625) < 0.01 and abs(h['mib'].iloc[-1] - 14 * P / 2 ** 20) < 0.01
    print('ok  cache state, kept bytes and fault order rebuilt across chunk borders')


def test_backward_faults():
    with tempfile.TemporaryDirectory() as root:
        tm = write_map(root)
        tr = os.path.join(root, 'page_reads.csv.gz')
        write_trace(tr, [(3, 0, P, 'mmap_fault'), (3, 4 * P, P, 'mmap_fault'), (3, 12 * P, P, 'mmap_fault')])
        t = pg.scan(tr, tm, lambda t: 'decode')['tokens'].set_index('token_index')
        assert t.loc[3, 'fault_forward'] == 0.0 and t.loc[3, 'fault_rho'] == -1.0
    print('ok  faults in file order, against the order of use, are scored backward')


def test_eviction_age():
    with tempfile.TemporaryDirectory() as root:
        tm = write_map(root)
        # use order: blk.0.attn_norm (pages 12-15), blk.0.attn_q (8-11), blk.1.attn_q (4-7), output (0-3)
        use = [12, 13, 14, 15, 8, 9, 10, 11, 4, 5, 6, 7, 0, 1, 2, 3]
        cache, lru, ev = 10, [], []
        for tok in range(6):                          # LRU with room for 10 of 16 pages
            for p in use:
                if p in lru:
                    lru.remove(p)
                    lru.append(p)
                    continue
                ev.append((tok, p * P, P, 'mmap_fault'))
                if len(lru) >= cache:
                    ev.append((tok, lru.pop(0) * P, P, 'evict'))
                ev.append((tok, p * P, P, 'add'))
                lru.append(p)
        tr = os.path.join(root, 'page_reads.csv.gz')
        write_trace(tr, ev)
        res = pg.scan(tr, tm, lambda t: 'decode', steady_from=2, age_bin=P)
        a = pg.age_table(res)
        assert res['model_bytes'] == 16 * P
        hit = a[a['evicted_mib_per_token'] > 0]
        assert list(hit['age_from_mib'] * 2 ** 20 // P) == [10], hit     # every page evicted 10 pages after its use
        assert res['tokens']['evict_unused_bytes'].sum() == 0
        m = res['age_n'] > 0
        assert m.sum() == 16 and np.all(res['age_sum'][m] / res['age_n'][m] == 10 * P)
    print('ok  LRU evicts every page exactly one cache size after its last use')


def test_evictors_folios_heat_groups():
    with tempfile.TemporaryDirectory() as root:
        tm = write_map(root)
        use = [12, 13, 14, 15, 8, 9, 10, 11, 4, 5, 6, 7, 0, 1, 2, 3]
        cache, lru, ev = 10, [], []
        for tok in range(6):
            for p in use:
                if p in lru:
                    lru.remove(p)
                    lru.append(p)
                    continue
                ev.append((tok, p * P, P, 'mmap_fault'))
                if len(lru) >= cache:
                    ev.append((tok, lru.pop(0) * P, P, 'evict', 9 if tok % 2 else 5))   # tid 9 plays kswapd
                ev.append((tok, p * P, P, 'add'))
                lru.append(p)
        tr = os.path.join(root, 'page_reads.csv.gz')
        write_trace(tr, ev)
        group = np.repeat(np.arange(4), 4)                  # one group per tensor
        res = pg.scan(tr, tm, lambda t: 'decode', steady_from=2, heat_bins=4, page_group=group)
        e = pg.evictor_table(res).set_index('tid')
        assert e.loc[5, 'model_thread'] and not e.loc[9, 'model_thread']
        assert abs(e['evicted_mib_per_token'].sum() - 16 * P / 2 ** 20) < 0.01
        f = pg.folio_table(res)
        assert set(f['length_kib']) == {4} and f['rows_per_token'].tolist() == [16.0, 16.0]
        h = pg.heat_table(res)
        assert np.allclose(h.loc[3].sum(), 16 * P / 2 ** 20, atol=0.01) and h.shape[1] == 4
        t = res['tokens'].set_index('token_index')
        assert t.loc[3, 'evict_overlap'] == 1.0 and t.loc[3, 'evict_by_model_bytes'] == 0
        assert t.loc[4, 'evict_by_model_bytes'] == 16 * P
        g = pg.group_table(res)
        assert (g[g['token_index'] == 3].groupby('group')['read_kib'].sum() == 16).all()
    print('ok  evicting threads, folio sizes, eviction heatmap, overlap and page groups')


def test_zones():
    with tempfile.TemporaryDirectory() as root:
        tm = write_map(root)
        use = [12, 13, 14, 15, 8, 9, 10, 11, 4, 5, 6, 7, 0, 1, 2, 3]
        cache, lru, ev = 10, [], []
        for tok in range(6):                          # same LRU as above
            for p in use:
                if p in lru:
                    lru.remove(p)
                    lru.append(p)
                    continue
                ev.append((tok, p * P, P, 'mmap_fault'))
                if len(lru) >= cache:
                    ev.append((tok, lru.pop(0) * P, P, 'evict'))
                ev.append((tok, p * P, P, 'add'))
                lru.append(p)
        tr = os.path.join(root, 'page_reads.csv.gz')
        # pages 8 to 15 sit in zone 0 (pfn 100 up), pages 0 to 7 in zone 1 (pfn 2000 up)
        write_trace(tr, ev, pfn=lambda off: 100 + off // P if off >= 8 * P else 2000 + off // P)
        res = pg.scan(tr, tm, lambda t: 'decode', steady_from=2, age_bin=P, zones=([100, 1000], 5000))
        assert list(pg.zone_of(np.array([0, 99, 100, 999, 1000, 4999, 5000]), np.array([100, 1000]), 5000)) == \
            [-1, -1, 0, 0, 1, 1, -1]
        h = res['age_hist_zone'] // P
        assert h[0, 10] == 8 * 4 and h[1, 10] == 8 * 4 and h.sum() == 16 * 4    # 4 steady tokens, all at age 10
        t = res['tokens'].set_index('token_index')
        assert t.loc[3, 'evict_bytes_z0'] == 8 * P and t.loc[3, 'add_bytes_z1'] == 8 * P
        # the last 10 pages used end each token in cache: 10, 11 in zone 0 and 0 to 7 in zone 1
        assert t.loc[3, 'resident_bytes_z0'] == 2 * P and t.loc[3, 'resident_bytes_z1'] == 8 * P
        z = pg.zone_age_table(res, ['A', 'B'])
        assert z['A_mib_per_token'].sum() == z['B_mib_per_token'].sum() > 0
    print('ok  reads, evictions, cache and eviction ages split by memory zone')


if __name__ == '__main__':
    test_use_order()
    test_cache_state_and_kept()
    test_backward_faults()
    test_eviction_age()
    test_evictors_folios_heat_groups()
    test_zones()
