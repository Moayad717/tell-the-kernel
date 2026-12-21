""". Compare simulator v0 with the real TinyLlama cliff (file mode).

Real read per token comes from analysis/runlib.py (read_mib, else file
system inputs in time.txt), official runs only. Writes a table and a plot
to experiments/cliff-and-amplification/results/.

Example
  python simulator/check_cliff.py
  python simulator/check_cliff.py --experiment cliff-and-amplification --model-mib 4794 --name qwen3
"""

import argparse
import csv
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "analysis"))
from sim_v0 import POLICIES, steady  # noqa: E402
from runlib import load_experiment, summarize  # noqa: E402


def sim_read(policy, model_mib, space_mib, page_kib, tokens, **kw):
    page_mib = page_kib / 1024
    n_pages = round(model_mib / page_mib)
    cap_pages = max(1, int(space_mib / page_mib))
    faults = POLICIES[policy](n_pages, cap_pages, tokens, **kw)
    return steady(faults, 1) * page_mib


def main():
    ap = argparse.ArgumentParser(description="Simulator v0 against the real cliff")
    ap.add_argument("--experiment", default="pilot-cap-sweep")
    ap.add_argument("--out-dir", default=os.path.join(ROOT, "experiments", "cliff-and-amplification", "results"))
    ap.add_argument("--model-mib", type=float, default=637)
    ap.add_argument("--name", default="", help="suffix for the output files, for example qwen3")
    ap.add_argument("--page-kib", type=float, default=256)
    ap.add_argument("--sim-tokens", type=int, default=5)
    ap.add_argument("--frac", type=float, default=0.5, help="kept share for the partial policy")
    args = ap.parse_args()

    s = summarize(load_experiment(args.experiment), "official")
    s = s[(s["mode"] == "file") & (s["stress"] == 0) & (s["nice"] == 0) & s["missing_mib"].notna()]

    rows = []
    for _, p in s.iterrows():
        missing = p["missing_mib"]
        space = args.model_mib - missing
        # model load already taken out by runlib
        real = p["net_read_per_tok"]
        sim = {name: sim_read(name, args.model_mib, space, args.page_kib, args.sim_tokens)
               for name in ("lru", "pin", "opt")}
        sim["partial"] = sim_read("partial", args.model_mib, space, args.page_kib,
                                  args.sim_tokens, frac=args.frac)
        kept = args.model_mib - real
        rows.append({
            "model": p["model"],
            "cap_pct": p["cap"],
            "cap_mib": int(p["cap_mib"]),
            "n_tokens": int(p["n_tokens"]),
            "model_space_mib": round(space, 1),
            "missing_mib": round(missing, 1),
            "real_read_mib": round(real, 1),
            "lru_read_mib": round(sim["lru"], 1),
            "partial_read_mib": round(sim["partial"], 1),
            "pin_read_mib": round(sim["pin"], 1),
            "opt_read_mib": round(sim["opt"], 1),
            "real_amp": round(real / missing, 2),
            "lru_amp": round(sim["lru"] / missing, 2),
            "partial_amp": round(sim["partial"] / missing, 2),
            "real_kept_mib": round(kept, 1),
            "real_kept_share": round(kept / space, 2),
        })

    os.makedirs(args.out_dir, exist_ok=True)
    csv_path = os.path.join(args.out_dir, f"sim_vs_real{'_' + args.name if args.name else ''}.csv")
    with open(csv_path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print(r)
    print(f"saved {csv_path}")

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib missing, no plot")
        return

    x = [r["cap_mib"] for r in rows]
    fig, ax = plt.subplots(figsize=(6.5, 4))
    ax.plot(x, [r["lru_read_mib"] for r in rows], "o-", label="sim LRU")
    ax.plot(x, [r["partial_read_mib"] for r in rows], "s-", label=f"sim partial ({args.frac:.0%} kept)")
    ax.plot(x, [r["real_read_mib"] for r in rows], "k^-", lw=2, label=f"real (file mode, {rows[0]['n_tokens']} tokens)")
    ax.plot(x, [r["pin_read_mib"] for r in rows], "d--", label="sim pin (about the minimum)")
    ax.set_xlabel("Cap (MiB)")
    ax.set_ylabel("Read per token (MiB)")
    ax.set_title(f"{rows[0]['model'].split('.Q4')[0].split('-Q4')[0]}, simulator v0 against real runs")
    ax.set_ylim(0, args.model_mib * 1.1)
    ax.invert_xaxis()
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    png = os.path.join(args.out_dir, f"sim_vs_real{'_' + args.name if args.name else ''}.png")
    fig.savefig(png, dpi=150)
    print(f"saved {png}")


if __name__ == "__main__":
    main()
