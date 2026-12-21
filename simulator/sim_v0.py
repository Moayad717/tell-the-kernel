"""Simulator v0.

Decode reads every weight page in the same order for each token.
This script replays that loop against a fixed size page cache and
counts page faults per token for a few eviction policies.

Policies
  lru   least recently used, close to what Linux does by default
  pin   pin as many pages as fit, stream the rest through a small window
  opt   best possible policy for a strict loop (MRU, same as Belady here)
  partial  keeps a fixed share of the cache, the rest never hits (Linux like)

Example
  python simulator/sim_v0.py --model-mib 637 --caps 100 80 60 40 --out sim_v0.csv
"""

import argparse
import csv
import sys
from collections import OrderedDict


def lru(n_pages, cap_pages, n_tokens):
    cache = OrderedDict()
    faults = []
    for _ in range(n_tokens):
        f = 0
        for p in range(n_pages):
            if p in cache:
                cache.move_to_end(p)
                continue
            f += 1
            if len(cache) >= cap_pages:
                cache.popitem(last=False)
            cache[p] = True
        faults.append(f)
    return faults


def pin(n_pages, cap_pages, n_tokens, window=1):
    # pinned pages are loaded once and never evicted
    if cap_pages >= n_pages:
        n_pin = n_pages
    else:
        n_pin = max(cap_pages - window, 0)
    stream_cap = cap_pages - n_pin
    stream = OrderedDict()
    faults = []
    for t in range(n_tokens):
        f = n_pin if t == 0 else 0
        for p in range(n_pin, n_pages):
            if p in stream:
                stream.move_to_end(p)
                continue
            f += 1
            if stream_cap == 0:
                continue
            if len(stream) >= stream_cap:
                stream.popitem(last=False)
            stream[p] = True
        faults.append(f)
    return faults


def opt(n_pages, cap_pages, n_tokens):
    # evict the most recently used page, optimal for a strict loop
    cache = OrderedDict()
    faults = []
    for _ in range(n_tokens):
        f = 0
        for p in range(n_pages):
            if p in cache:
                cache.move_to_end(p)
                continue
            f += 1
            if len(cache) >= cap_pages:
                cache.popitem(last=True)
            cache[p] = True
        faults.append(f)
    return faults


def partial(n_pages, cap_pages, n_tokens, frac=0.5):
    # keeps only frac of the cache, the rest is a window that never hits
    # steady state of a two list LRU (active and inactive) on a loop
    window = max(1, cap_pages - int(frac * cap_pages))
    return pin(n_pages, cap_pages, n_tokens, window=window)


POLICIES = {"lru": lru, "pin": pin, "opt": opt, "partial": partial}


def steady(faults, warmup):
    # skip the first tokens, they include the cold load of the model
    rest = faults[warmup:] or faults
    return sum(rest) / len(rest)


def run(model_mib, page_kib, caps, n_tokens, policies, warmup=1):
    page_mib = page_kib / 1024
    n_pages = max(1, round(model_mib / page_mib))
    rows = []
    for cap_pct in caps:
        cap_pages = max(1, int(n_pages * cap_pct / 100))
        cap_mib = cap_pages * page_mib
        missing_mib = max(n_pages - cap_pages, 0) * page_mib
        for name in policies:
            faults = POLICIES[name](n_pages, cap_pages, n_tokens)
            fpt = steady(faults, warmup)
            read_mib = fpt * page_mib
            amp = read_mib / missing_mib if missing_mib > 0 else None
            rows.append({
                "model_mib": model_mib,
                "page_kib": page_kib,
                "n_pages": n_pages,
                "n_tokens": n_tokens,
                "cap_pct": cap_pct,
                "cap_mib": round(cap_mib, 1),
                "policy": name,
                "faults_per_token": round(fpt, 2),
                "read_mib_per_token": round(read_mib, 1),
                "missing_mib": round(missing_mib, 1),
                "amplification": round(amp, 2) if amp is not None else "",
            })
    return rows


def print_table(rows, out=sys.stdout):
    cols = ["cap_pct", "cap_mib", "policy", "faults_per_token",
            "read_mib_per_token", "missing_mib", "amplification"]
    widths = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in cols}
    print("  ".join(c.ljust(widths[c]) for c in cols), file=out)
    for r in rows:
        print("  ".join(str(r[c]).ljust(widths[c]) for c in cols), file=out)


def main():
    ap = argparse.ArgumentParser(description="Simulator v0, looping access pattern")
    ap.add_argument("--model-mib", type=float, default=637)
    ap.add_argument("--page-kib", type=float, default=256,
                    help="size of one simulated page (real pages are 4 KiB, larger is faster to run)")
    ap.add_argument("--caps", type=float, nargs="+", default=[100, 80, 60, 40],
                    help="cache size as percent of model size")
    ap.add_argument("--tokens", type=int, default=100)
    ap.add_argument("--policies", nargs="+", default=["lru", "pin", "opt"],
                    choices=sorted(POLICIES))
    ap.add_argument("--out", help="optional csv path")
    args = ap.parse_args()

    rows = run(args.model_mib, args.page_kib, args.caps, args.tokens, args.policies)
    print_table(rows)
    if args.out:
        with open(args.out, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"\nsaved {args.out}")


if __name__ == "__main__":
    main()
