"""Two list page cache model, close to Linux classic LRU (MGLRU off).

Rules taken from mm/workingset.c and mm/vmscan.c (Linux master, Oct 2026):
  - new pages go to the head of the inactive list, reclaim scans its tail
  - a mapped page needs two references seen by reclaim to be activated
    (page table young bit, then PG_referenced), otherwise it gets one more trip
  - an evicted page leaves a shadow entry with the current nonresident_age
  - on refault it goes straight to the active list if
    refault distance <= size of the active file list (no swap in file mode)
  - nonresident_age grows by one on every eviction and every activation
  - the active list is shrunk when inactive * ratio < active, ratio 1 below 1 GiB
  - pages leaving the active list go to the head of the inactive list

Not modelled: readahead, batching of 32 pages, anon pages, exec pages.

Example
  python simulator/sim_linux.py --model-mib 637 --caps 80 60 40
"""

import argparse
import sys
from collections import OrderedDict

NONE, INACTIVE, ACTIVE = 0, 1, 2


def linux_lru(n_pages, cap_pages, n_tokens, page_kib=16, multi_ref=False):
    state = bytearray(n_pages)
    young = bytearray(n_pages)
    referenced = bytearray(n_pages)
    shadow = [-1] * n_pages
    inactive = OrderedDict()  # first item is the tail
    active = OrderedDict()
    age = 0
    gib_pages = (1 << 20) // page_kib
    stats = {"faults": [], "activated_on_refault": [], "active_end": [], "inactive_end": []}

    def ratio():
        gb = (len(inactive) + len(active)) // gib_pages
        return max(1, int((10 * gb) ** 0.5)) if gb else 1

    def deactivate_one():
        p, _ = active.popitem(last=False)
        young[p] = 0
        state[p] = INACTIVE
        inactive[p] = True

    def evict_one():
        nonlocal age
        while True:
            # the kernel keeps the lists balanced while it scans
            while active and len(inactive) * ratio() < len(active):
                deactivate_one()
            p, _ = inactive.popitem(last=False)
            if young[p]:
                young[p] = 0
                # large folio touched through several page table entries
                if referenced[p] or multi_ref:
                    referenced[p] = 0
                    state[p] = ACTIVE
                    active[p] = True
                    age += 1
                else:
                    referenced[p] = 1
                    inactive[p] = True
                continue
            referenced[p] = 0
            state[p] = NONE
            shadow[p] = age
            age += 1
            return

    def reclaim():
        evict_one()

    for _ in range(n_tokens):
        faults = 0
        act = 0
        for p in range(n_pages):
            if state[p]:
                young[p] = 1
                continue
            faults += 1
            if len(inactive) + len(active) >= cap_pages:
                reclaim()
            young[p] = 1
            if shadow[p] >= 0 and age - shadow[p] <= len(active):
                state[p] = ACTIVE
                active[p] = True
                age += 1
                act += 1
            else:
                state[p] = INACTIVE
                inactive[p] = True
            shadow[p] = -1
        stats["faults"].append(faults)
        stats["activated_on_refault"].append(act)
        stats["active_end"].append(len(active))
        stats["inactive_end"].append(len(inactive))
    return stats


def steady_read(model_mib, space_mib, tokens=40, page_kib=16, skip=10, multi_ref=False):
    page_mib = page_kib / 1024
    n = round(model_mib / page_mib)
    cap = max(1, int(space_mib / page_mib))
    st = linux_lru(n, cap, tokens, page_kib, multi_ref)
    tail = st["faults"][skip:]
    return {
        "read_mib": sum(tail) / len(tail) * page_mib,
        "active_mib": st["active_end"][-1] * page_mib,
        "inactive_mib": st["inactive_end"][-1] * page_mib,
        "faults": st["faults"],
    }


def main():
    ap = argparse.ArgumentParser(description="Linux classic two list model on a looping access pattern")
    ap.add_argument("--model-mib", type=float, default=637)
    ap.add_argument("--overhead-mib", type=float, default=48, help="non model memory inside the cap")
    ap.add_argument("--caps", type=float, nargs="+", default=[80, 60, 40])
    ap.add_argument("--tokens", type=int, default=40)
    ap.add_argument("--page-kib", type=int, default=16)
    args = ap.parse_args()
    for c in args.caps:
        cap_mib = c * args.model_mib / 100 + 68
        space = cap_mib - args.overhead_mib
        r = steady_read(args.model_mib, space, args.tokens, args.page_kib)
        print(f"cap {c:5.1f}% {cap_mib:6.0f} MiB  read/token {r['read_mib']:6.1f}  "
              f"active {r['active_mib']:6.1f}  inactive {r['inactive_mib']:6.1f}")


if __name__ == "__main__":
    sys.exit(main())
