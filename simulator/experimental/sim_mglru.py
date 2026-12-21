"""Simplified MGLRU model (multi generational LRU) for mmap'd file pages.

Rules taken from mm/vmscan.c, mm/workingset.c and include/linux/mm_inline.h
(Linux master, Oct 2026), file pages only, no swap:
  - generations are numbered min_seq..max_seq, between 2 and 4 of them
  - a new page goes to the oldest generation (max_seq - 3, at least min_seq),
    or to max_seq - 2 when it refaults as part of the workingset
  - aging (new max_seq) walks the page tables: a young page that was not seen
    before only gets PG_referenced, a young page already referenced or in the
    workingset moves to the newest generation and gets PG_workingset
  - aging runs when only 2 generations are left
  - eviction takes pages from the oldest generation:
      young and not referenced -> PG_referenced, back to max_seq - 2
      young and referenced     -> workingset, back to max_seq - 1
      not young                -> evicted, shadow keeps min_seq and the workingset flag
  - a refault is recent when the shadow min_seq is within 4 of max_seq
  - optional look around: when eviction finds a young page, young neighbours
    in the same page table block are promoted too

Not modelled: tiers and the PID controller (they act on file descriptor
accesses, not mmap), readahead, batching.

Example
  python simulator/sim_mglru.py --caps 80 60 40
"""

import argparse
from collections import OrderedDict

MAX_GENS = 4


def mglru(n_pages, cap_pages, n_tokens, look_around=0):
    gen_of = [-1] * n_pages          # seq of the generation holding the page, -1 if out
    young = bytearray(n_pages)
    referenced = bytearray(n_pages)
    workingset = bytearray(n_pages)
    shadow_seq = [-1] * n_pages
    shadow_ws = bytearray(n_pages)
    gens = {0: OrderedDict(), 1: OrderedDict()}
    seqs = {"min": 0, "max": 1}
    size = 0
    st = {"faults": [], "agings": 0, "resident_ws": []}

    def put(p, seq):
        seq = max(seq, seqs["min"])
        gens[seq][p] = True
        gen_of[p] = seq

    def take(p):
        del gens[gen_of[p]][p]

    def aging():
        seqs["max"] += 1
        gens[seqs["max"]] = OrderedDict()
        st["agings"] += 1
        newest = seqs["max"]
        for seq in range(seqs["min"], newest):
            for p in list(gens[seq]):
                if not young[p]:
                    continue
                young[p] = 0
                if referenced[p] or workingset[p]:
                    take(p)
                    referenced[p] = 0
                    workingset[p] = 1
                    put(p, newest)
                else:
                    referenced[p] = 1

    def promote_neighbours(p):
        start = (p // look_around) * look_around
        for q in range(start, min(start + look_around, n_pages)):
            if q != p and gen_of[q] >= 0 and young[q]:
                young[q] = 0
                take(q)
                if referenced[q] or workingset[q]:
                    referenced[q] = 0
                    workingset[q] = 1
                    put(q, seqs["max"])
                else:
                    referenced[q] = 1
                    put(q, seqs["max"] - 2)

    def evict_one():
        nonlocal size
        while True:
            if seqs["max"] - seqs["min"] + 1 <= 2:
                aging()
            oldest = gens[seqs["min"]]
            if not oldest:
                del gens[seqs["min"]]
                seqs["min"] += 1
                continue
            p, _ = oldest.popitem(last=False)
            if young[p]:
                young[p] = 0
                if referenced[p] or workingset[p]:
                    referenced[p] = 0
                    workingset[p] = 1
                    put(p, seqs["max"] - 1)
                else:
                    referenced[p] = 1
                    put(p, seqs["max"] - 2)
                if look_around:
                    promote_neighbours(p)
                continue
            gen_of[p] = -1
            shadow_seq[p] = seqs["min"]
            shadow_ws[p] = workingset[p]
            referenced[p] = 0
            workingset[p] = 0
            size -= 1
            return

    for _ in range(n_tokens):
        faults = 0
        for p in range(n_pages):
            if gen_of[p] >= 0:
                young[p] = 1
                continue
            faults += 1
            if size >= cap_pages:
                evict_one()
            young[p] = 1
            ws = shadow_seq[p] >= 0 and abs(seqs["max"] - shadow_seq[p]) < MAX_GENS and shadow_ws[p]
            if ws:
                workingset[p] = 1
                put(p, seqs["max"] - 2)
            else:
                put(p, seqs["max"] - 3)
            shadow_seq[p] = -1
            size += 1
        st["faults"].append(faults)
        st["resident_ws"].append(sum(workingset))
    return st


def steady_read(model_mib, space_mib, tokens=30, page_kib=16, skip=10, look_around=0):
    page_mib = page_kib / 1024
    n = round(model_mib / page_mib)
    cap = max(1, int(space_mib / page_mib))
    st = mglru(n, cap, tokens, look_around)
    tail = st["faults"][skip:]
    return {"read_mib": sum(tail) / len(tail) * page_mib, "faults": st["faults"],
            "agings": st["agings"], "ws_mib": st["resident_ws"][-1] * page_mib}


def main():
    ap = argparse.ArgumentParser(description="Simplified MGLRU model on a looping access pattern")
    ap.add_argument("--model-mib", type=float, default=637)
    ap.add_argument("--overhead-mib", type=float, default=48)
    ap.add_argument("--caps", type=float, nargs="+", default=[80, 60, 40])
    ap.add_argument("--tokens", type=int, default=30)
    ap.add_argument("--page-kib", type=int, default=16)
    ap.add_argument("--look-around", type=int, default=0, help="neighbour block size in pages, 0 is off")
    args = ap.parse_args()
    for c in args.caps:
        cap_mib = c * args.model_mib / 100 + 68
        r = steady_read(args.model_mib, cap_mib - args.overhead_mib, args.tokens,
                        args.page_kib, look_around=args.look_around)
        print(f"cap {c:5.1f}% {cap_mib:6.0f} MiB  read/token {r['read_mib']:6.1f}  agings {r['agings']}")


if __name__ == "__main__":
    main()
