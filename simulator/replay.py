"""Replay decode through page cache models and compare with the page traces.

The access stream is built from tensor_map_<model>.csv in the order the model uses its
tensors, not in file order: every weight page once per token, one embedding row per token,
optionally split across threads the way llama.cpp splits a matrix. Each model gets the
cache size measured in the trace (file pages in memory at the end of a steady token).

Models
  lru       textbook LRU
  mglru     multi-generational LRU as in mm/vmscan.c, for mapped file pages:
              a page brought in by a fault is added to the youngest generation
              aging walks the page tables and moves every young page to the youngest generation
              eviction checks the oldest page through rmap: young and not referenced gets
              PG_referenced and one more pass, young and referenced (or workingset) is activated
              look around: a young page found by eviction also promotes young neighbours
              a recent refault of a workingset page keeps the workingset flag
  mglru_addr    mglru, but aging walks the page tables in address order, so promoted pages
                enter the new generation in file order, not in the order they were used
  mglru_random  mglru, but eviction picks a random page of the oldest generation
  mglru_zones   mglru with one list per memory zone in every generation, as in the kernel
                (lrugen->folios[gen][type][zone]). A new page lands in the high zone (Normal)
                with probability 0.6, else in DMA32, and eviction empties the high zone list of
                the oldest generation first (scan_folios). mglru_zones_addr adds address order
                aging and no look around. Any mix: mglru:zones=0.6,order=address,la=0
  opt           Belady's optimal policy, the lower bound on reads for a given cache
  pinopt        a fixed kept set never leaves the cache, Belady's optimal policy for the rest:
                the lower bound on reads for any policy that keeps that set (pinopt:k=381,order=use)
  pin           pin K MiB, from the start of the file or of the order of use, LRU for the rest:
                pin:k=200,order=file
  lanes         two LRU lists of fixed size, a new page joins list A with probability q and
                list A holds a fixed share of the cache: lanes:q=0.65,share=0.3

Run
  python simulator/replay.py --model tinyllama --cache-mib 522.7 407.2 279.5
"""

import argparse
import csv
import os
import random
import sys
from collections import Counter, OrderedDict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'analysis'))
import pagetrace  # noqa: E402

MIB = 2 ** 20


def build_stream(tmap, page_kib, threads=1):
    """Page numbers (page_kib units) touched by one decode token, in order of use."""
    g = page_kib * 1024
    order = sorted(range(len(tmap['name'])), key=lambda i: tmap['rank'][i])
    out = []
    for i in order:
        s, e = int(tmap['start'][i]) // g, -(-int(tmap['end'][i]) // g)
        if tmap['name'][i].startswith('token_embd'):
            e = s + 1                                   # one row per token
        pages = list(range(s, e))
        if threads > 1 and len(pages) >= threads:
            n = len(pages)
            slices = [pages[k * n // threads:(k + 1) * n // threads] for k in range(threads)]
            pages = [p for group in zip(*slices) for p in group] + [p for sl in slices for p in sl[min(map(len, slices)):]]
        out.extend(pages)
    seen, uniq = set(), []
    for p in out:                                       # neighbour tensors can share a page
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


class LRU:
    def __init__(self, cap, n_pages, readahead=1):
        self.cap, self.ra, self.n = cap, readahead, n_pages
        self.c = OrderedDict()
        self.reads = 0
        self.read_log = set()
        self.clock, self.last_use, self.ages = 0, [0] * n_pages, []

    def access(self, p):
        self.clock += 1
        self.last_use[p] = self.clock
        if p in self.c:
            self.c.move_to_end(p)
            return
        for q in range(p, min(p + self.ra, self.n)):
            if q in self.c:
                continue
            while len(self.c) >= self.cap:
                v, _ = self.c.popitem(last=False)
                self.ages.append(self.clock - self.last_use[v])
            self.c[q] = True
            self.reads += 1
            self.read_log.add(q)
        self.c.move_to_end(p)

    def resident(self):
        return set(self.c)


class MGLRU:
    MIN_GENS, MAX_GENS = 2, 4

    def __init__(self, cap, n_pages, readahead=1, look_around=8, second_chance=True, aging_order='use',
                 evict_order='oldest', high_zone=None, seed=1):
        """high_zone: None for one list per generation, else the share of new pages placed in the
        high zone (Normal). Every generation then has one list per zone, and eviction empties the
        high zone list of the oldest generation before it touches the low zone (DMA32)."""
        self.cap, self.ra, self.n, self.la, self.sc = cap, readahead, n_pages, look_around, second_chance
        self.aging_order, self.evict_order, self.high = aging_order, evict_order, high_zone
        self.nz = 1 if high_zone is None else 2
        self.rng = random.Random(seed)
        self.gen = [-1] * n_pages
        self.zone = bytearray(n_pages)
        self.young = bytearray(n_pages)
        self.ref = bytearray(n_pages)
        self.ws = bytearray(n_pages)
        self.shadow = [-1] * n_pages
        self.shadow_ws = bytearray(n_pages)
        self.gens = {k: self._lists() for k in (0, 1, 2)}
        self.min_seq, self.max_seq = 0, 2
        self.size = self.reads = self.agings = 0
        self.read_log = set()
        self.clock, self.last_use, self.ages = 0, [0] * n_pages, []

    def _lists(self):
        return [OrderedDict() for _ in range(self.nz)]

    def _put(self, p, seq):
        seq = max(seq, self.min_seq)
        self.gens[seq][self.zone[p]][p] = True
        self.gen[p] = seq

    def _move(self, p, seq):
        del self.gens[self.gen[p]][self.zone[p]][p]
        self._put(p, seq)

    def _aging(self):
        self.max_seq += 1
        self.gens[self.max_seq] = self._lists()
        self.agings += 1
        young = [p for seq in range(self.min_seq, self.max_seq) for z in self.gens[seq] for p in z if self.young[p]]
        if self.aging_order == 'address':
            young.sort()                                # page table walk goes by address
        for p in young:
            self.young[p] = 0
            self._move(p, self.max_seq)

    def _look_around(self, p):
        b = (p // self.la) * self.la
        for q in range(b, min(b + self.la, self.n)):
            if q != p and self.gen[q] >= 0 and self.young[q]:
                self.young[q] = 0
                self._move(q, self.max_seq)

    def _evict_one(self):
        while True:
            if self.max_seq - self.min_seq + 1 <= self.MIN_GENS:
                self._aging()
            lists = self.gens[self.min_seq]
            old = next((z for z in lists if z), None)   # high zone first
            if old is None:
                del self.gens[self.min_seq]
                self.min_seq += 1
                continue
            if self.evict_order == 'random' and len(old) > 1:
                old.move_to_end(self.rng.choice(list(old)), last=False)
            p = next(iter(old))
            if self.young[p]:
                self.young[p] = 0
                if self.la:
                    self._look_around(p)
                if self.ref[p] or self.ws[p] or not self.sc:
                    self.ref[p], self.ws[p] = 0, 1
                    self._move(p, self.max_seq)
                else:
                    self.ref[p] = 1
                    old.move_to_end(p)
                continue
            del old[p]
            self.ages.append(self.clock - self.last_use[p])
            self.gen[p] = -1
            self.shadow[p], self.shadow_ws[p] = self.min_seq, self.ws[p]
            self.ref[p] = self.ws[p] = 0
            self.size -= 1
            return

    def access(self, p):
        self.clock += 1
        self.last_use[p] = self.clock
        if self.gen[p] >= 0:
            self.young[p] = 1
            return
        for q in range(p, min(p + self.ra, self.n)):
            if self.gen[q] >= 0:
                continue
            if self.size >= self.cap:
                self._evict_one()
            if self.shadow[q] >= 0 and self.max_seq - self.shadow[q] < self.MAX_GENS and self.shadow_ws[q]:
                self.ws[q] = 1
            self.shadow[q] = -1
            if self.nz > 1:
                self.zone[q] = 0 if self.rng.random() < self.high else 1
            self._put(q, self.max_seq)                  # added during a fault: youngest generation
            self.size += 1
            self.reads += 1
            self.read_log.add(q)
        self.young[p] = 1

    def resident(self):
        return {p for g in self.gens.values() for z in g for p in z}


class Lanes:
    """Two LRU lists of fixed size. A page read from disk joins list A with probability q, and
    A holds share of the cache. A list that gets fewer new pages than its size keeps them longer
    than a token. Fitted to the traces, not taken from kernel code (docs/report.md, section 5)."""

    def __init__(self, cap, n_pages, q, share, seed=1):
        self.cap_a = int(cap * share)
        self.cap_b = cap - self.cap_a
        self.q = q
        self.rng = random.Random(seed)
        self.a, self.b, self.where = OrderedDict(), OrderedDict(), {}
        self.reads = 0
        self.read_log = set()
        self.clock, self.last_use, self.ages = 0, [0] * n_pages, []

    def access(self, p):
        self.clock += 1
        self.last_use[p] = self.clock
        lst = self.where.get(p)
        if lst is not None:
            lst.move_to_end(p)
            return
        lst, cap = (self.a, self.cap_a) if self.rng.random() < self.q else (self.b, self.cap_b)
        if len(lst) >= cap:
            v, _ = lst.popitem(last=False)
            del self.where[v]
            self.ages.append(self.clock - self.last_use[v])
        lst[p] = True
        self.where[p] = lst
        self.reads += 1
        self.read_log.add(p)

    def resident(self):
        return set(self.where)


class OPT:
    """Belady's optimal policy. Every page of the stream is used once per token in the same order,
    so the page used again furthest in the future is always the one used most recently: on this
    stream OPT is MRU among the other resident pages."""

    def __init__(self, cap, n_pages):
        self.cap = cap
        self.c = OrderedDict()
        self.reads = 0
        self.read_log = set()
        self.clock, self.last_use, self.ages = 0, [0] * n_pages, []

    def access(self, p):
        self.clock += 1
        if p in self.c:
            self.c.move_to_end(p)
        else:
            if len(self.c) >= self.cap:
                v, _ = self.c.popitem(last=True)          # most recently used
                self.ages.append(self.clock - self.last_use[v])
            self.c[p] = True
            self.reads += 1
            self.read_log.add(p)
        self.last_use[p] = self.clock

    def resident(self):
        return set(self.c)


class Pin(LRU):
    """A fixed set of pinned pages never leaves the cache, the rest of the cache is LRU."""

    def __init__(self, cap, n_pages, pinned, readahead=1):
        super().__init__(max(cap - len(pinned), 1), n_pages, readahead)
        self.pinned = set(pinned)

    def access(self, p):
        if p in self.pinned:
            self.clock += 1
            self.last_use[p] = self.clock
            return
        super().access(p)

    def resident(self):
        return set(self.c) | self.pinned


class PinOPT(OPT):
    """A fixed set of kept pages never leaves the cache, the rest of the cache follows Belady's
    optimal policy. The pages outside the kept set are still used in the same order every token,
    so OPT stays MRU on them."""

    def __init__(self, cap, n_pages, pinned):
        super().__init__(max(cap - len(set(pinned)), 1), n_pages)
        self.pinned = set(pinned)

    def access(self, p):
        if p in self.pinned:
            self.clock += 1
            self.last_use[p] = self.clock
            return
        super().access(p)

    def resident(self):
        return set(self.c) | self.pinned


def pin_set(stream, n_pages, k_pages, order):
    """The k pages to pin: the start of the file (order=file) or the start of the order of use."""
    if order == 'file':
        return list(range(min(k_pages, n_pages)))
    return stream[:k_pages]


ALIASES = {'mglru_addr': 'mglru:order=address', 'mglru_random': 'mglru:evict=random',
           'mglru_zones': 'mglru:zones=0.6', 'mglru_zones_addr': 'mglru:zones=0.6,order=address,la=0'}


def make_model(spec, cap, n_pages, page_kib, ra_pages, la_kib):
    """lru, opt, pin:k=<MiB>,order=file|use, lanes:q=<share of new pages in list A>,share=<share of
    the cache in list A>, or mglru
    with options after a colon: order=use|address, evict=oldest|random, la=<look around KiB,
    0 is off>, zones=<share of pages in the high zone>."""
    spec = ALIASES.get(spec, spec)
    name, _, opts = spec.partition(':')
    o = dict(kv.split('=') for kv in opts.split(',') if kv)
    if name == 'lru':
        return LRU(cap, n_pages, ra_pages)
    if name == 'opt':
        return OPT(cap, n_pages)
    if name == 'pin':
        k = int(float(o.get('k', 0)) * 1024 // page_kib)
        return Pin(cap, n_pages, pin_set(make_model.stream, n_pages, k, o.get('order', 'use')), ra_pages)
    if name == 'pinopt':
        k = int(float(o.get('k', 0)) * 1024 // page_kib)
        return PinOPT(cap, n_pages, pin_set(make_model.stream, n_pages, k, o.get('order', 'use')))
    if name == 'lanes':
        return Lanes(cap, n_pages, float(o.get('q', 0.65)), float(o.get('share', 0.3)))
    la = int(o.get('la', la_kib))
    return MGLRU(cap, n_pages, ra_pages, look_around=la // page_kib if la else 0,
                 aging_order=o.get('order', 'use'), evict_order=o.get('evict', 'oldest'),
                 high_zone=float(o['zones']) if 'zones' in o else None)


def run(model, stream, n_pages, tokens, steady_from, ages=None):
    """Mean reads, kept and hits per steady token, in pages. ages, if given, collects the time
    since last use of every page evicted in a steady token, in pages of the stream."""
    reads, hits, kept = [], [], []
    need = set(stream)
    for t in range(tokens):
        a0 = len(model.ages)
        before = model.resident()
        r0 = model.reads
        model.read_log = set()
        for p in stream:
            model.access(p)
        after = model.resident()
        reads.append(model.reads - r0)
        kept.append(len((before & after & need) - model.read_log))
        hits.append(len(stream) - (model.reads - r0))
        if ages is not None and t >= steady_from:
            ages.extend(model.ages[a0:])
        model.ages = model.ages[-1:] if len(model.ages) > 100000 else model.ages
    s = slice(steady_from, None)
    mean = lambda x: sum(x[s]) / len(x[s])
    return mean(reads), mean(kept), mean(hits)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model', default='tinyllama', help='tensor_map_<model>.csv in --results')
    ap.add_argument('--results', default=os.path.join('experiments', 'page-traces', 'results'))
    ap.add_argument('--cache-mib', type=float, nargs='+', required=True, help='measured file cache per run')
    ap.add_argument('--label', nargs='*', default=None, help='name per cache size, e.g. the cap')
    ap.add_argument('--page-kib', type=int, default=32)
    ap.add_argument('--readahead-kib', type=int, default=128)
    ap.add_argument('--look-around-kib', type=int, default=256)
    ap.add_argument('--threads', type=int, default=6)
    ap.add_argument('--tokens', type=int, default=30)
    ap.add_argument('--steady-from', type=int, default=10)
    ap.add_argument('--models', nargs='+', default=['lru', 'mglru', 'mglru_addr', 'mglru_random', 'mglru_zones',
                                                     'mglru_zones_addr'],
                    help='lru, mglru, or mglru with options, e.g. mglru:zones=0.6,order=address,la=0')
    ap.add_argument('--out', default='')
    ap.add_argument('--ages-out', default='', help='evicted MiB per token by time since last use, per run and model')
    a = ap.parse_args()
    path = pagetrace.result_path(a.results, f'tensor_map_{a.model}.csv')
    model_file = next(csv.DictReader(open(path, encoding='utf-8')))['model']
    tmap = pagetrace.load_tensor_map(a.results, model_file)
    page_mib = a.page_kib / 1024
    n_pages = -(-int(tmap['end'].max()) // (a.page_kib * 1024))
    stream = build_stream(tmap, a.page_kib, a.threads)
    make_model.stream = stream
    ra = max(1, a.readahead_kib // a.page_kib)
    la = a.look_around_kib // a.page_kib
    print(f'{model_file}: {len(stream) * page_mib:.1f} MiB touched per token, page {a.page_kib} KiB, '
          f'readahead {ra} pages, look around {la} pages, {a.threads} threads')
    labels = a.label or [f'{c:g}' for c in a.cache_mib]
    rows, age_rows = [], []
    steady = a.tokens - a.steady_from
    for lab, cmib in zip(labels, a.cache_mib):
        cap = int(cmib / page_mib)
        for name in a.models:
            m = make_model(name, cap, n_pages, a.page_kib, ra, a.look_around_kib)
            ages = []
            r, k, h = run(m, stream, n_pages, a.tokens, a.steady_from, ages)
            hist = Counter(int(x * page_mib // 4) for x in ages)
            for b in sorted(hist):
                age_rows.append({'run': lab, 'policy': name, 'age_from_mib': b * 4,
                                 'evicted_mib_per_token': round(hist[b] * page_mib / steady, 3)})
            row = {'run': lab, 'cache_mib': cmib, 'policy': name, 'read_mib_per_token': round(r * page_mib, 1),
                   'kept_mib_per_token': round(k * page_mib, 1), 'hit_mib_per_token': round(h * page_mib, 1)}
            rows.append(row)
            print(f'{lab:>8} cache {cmib:7.1f} MiB  {name:<18} read {row["read_mib_per_token"]:7.1f}  '
                  f'kept {row["kept_mib_per_token"]:7.1f}  hit {row["hit_mib_per_token"]:7.1f}', flush=True)
    if a.ages_out:
        with open(a.ages_out, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(age_rows[0]))
            w.writeheader()
            w.writerows(age_rows)
    if a.out:
        with open(a.out, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)


if __name__ == '__main__':
    main()
