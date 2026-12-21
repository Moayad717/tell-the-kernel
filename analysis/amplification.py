""". Eviction amplification table and plot, file mode, official runs, no stress.

TinyLlama comes from pilot-cap-sweep (200 tokens), Qwen3-8B from cliff-and-amplification (100 tokens).
Each model keeps its own token count, rows are not mixed.

Writes amplification.csv, amplification.md and amplification.png to experiments/cliff-and-amplification/results/.

Example
  python analysis/amplification.py
"""

import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from runlib import ROOT, load_experiment, summarize  # noqa: E402

OUT = ROOT / "experiments" / "cliff-and-amplification" / "results"


def build():
    parts = []
    for phase in ("pilot-cap-sweep", "cliff-and-amplification"):
        runs = load_experiment(phase)
        s = summarize(runs, "official")
        s = s[(s["mode"] == "file") & (s["stress"] == 0) & (s["nice"] == 0) & s["missing_mib"].notna()].copy()
        load = runs.groupby("model")["load_mib"].max()
        peak = runs[runs["mode"] == "file"].groupby("model")["peak_mib"].max()
        s["phase"] = phase
        s["model_mib"] = s["model"].map(load)
        s["peak_mib"] = s["model"].map(peak)
        parts.append(s)
    t = pd.concat(parts, ignore_index=True)
    t["cap_pct_of_peak"] = 100 * t["cap_mib"] / t["peak_mib"]
    t["read_share_of_model"] = t["net_read_per_tok"] / t["model_mib"]
    t["kept_mib"] = t["model_mib"] - t["net_read_per_tok"]
    t["min_read_mib"] = t["missing_mib"]
    t["extra_read_mib"] = t["net_read_per_tok"] - t["missing_mib"]
    cols = ["phase", "model", "model_mib", "peak_mib", "cap", "cap_mib", "cap_pct_of_peak", "n_tokens", "runs", "tok_s",
            "faults_per_tok", "net_read_per_tok", "missing_mib", "extra_read_mib",
            "amplification", "amp_min", "amp_max", "read_share_of_model", "kept_mib"]
    return t[cols].sort_values(["model", "cap_mib"], ascending=[True, False]).reset_index(drop=True)


def to_md(t):
    head = ["Model", "Cap", "Cap (MiB)", "Cap, % of peak", "Tokens", "Runs", "tok/s",
            "Read per token (MiB)", "Missing (MiB)", "Extra read (MiB)", "Amplification (min to max)",
            "Share of model read"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for _, r in t.iterrows():
        lines.append("| " + " | ".join([
            r["model"].split("-Q4")[0].split(".Q4")[0], f"{r['cap']}%", f"{r['cap_mib']:.0f}",
            f"{r['cap_pct_of_peak']:.0f}%", f"{r['n_tokens']}", f"{r['runs']}", f"{r['tok_s']:.2f}",
            f"{r['net_read_per_tok']:.0f}", f"{r['missing_mib']:.0f}", f"{r['extra_read_mib']:.0f}",
            f"{r['amplification']:.2f} ({r['amp_min']:.2f} to {r['amp_max']:.2f})",
            f"{100 * r['read_share_of_model']:.0f}%",
        ]) + " |")
    return "\n".join(lines)


def plot(t, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (a, b) = plt.subplots(1, 2, figsize=(11, 4))
    colors = ["#2a6fdb", "#e07b00", "#2a9d5c", "#b23a48"]
    for i, (model, g) in enumerate(t.groupby("model")):
        c = colors[i % len(colors)]
        name = model.split("-Q4")[0].split(".Q4")[0]
        g = g.sort_values("cap_pct_of_peak")
        err = [g["amplification"] - g["amp_min"], g["amp_max"] - g["amplification"]]
        a.errorbar(g["cap_pct_of_peak"], g["amplification"], yerr=err, marker="o", capsize=3, color=c, label=name)
        b.plot(g["cap_pct_of_peak"], 100 * g["read_share_of_model"], marker="o", color=c, label=f"{name}, real")
        b.plot(g["cap_pct_of_peak"], 100 * g["missing_mib"] / g["model_mib"], ls="--", marker=".",
               color=c, alpha=0.6, label=f"{name}, minimum (pin)")
    a.axhline(1, color="grey", ls="--", lw=1)
    a.set_xlabel("Cap, % of uncapped peak")
    a.set_ylabel("Read per token / missing")
    a.set_title("Eviction amplification, file mode")
    a.set_ylim(bottom=0)
    a.invert_xaxis()
    a.grid(alpha=0.3)
    a.legend(fontsize=8)
    b.axhline(100, color="grey", ls=":", lw=1)
    b.text(0.02, 0.93, "dotted line: LRU, whole model every token", transform=b.transAxes, fontsize=7, color="grey")
    b.set_xlabel("Cap, % of uncapped peak")
    b.set_ylabel("Read per token, % of model")
    b.set_title("How much of the model is reread")
    b.set_ylim(0, 110)
    b.invert_xaxis()
    b.grid(alpha=0.3)
    b.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(path, dpi=160)


def main():
    t = build()
    OUT.mkdir(parents=True, exist_ok=True)
    t.to_csv(OUT / "amplification.csv", index=False)
    md = ("# Eviction amplification, file mode\n\n"
          "Official runs, no stress. Read per token has the one time model load taken out. "
          "Missing = uncapped peak minus cap (research-log.md, 2026-10-18). "
          "TinyLlama rows are 200 token runs from pilot-cap-sweep, Qwen3-8B rows are 100 token runs from cliff-and-amplification.\n\n"
          + to_md(t) + "\n")
    (OUT / "amplification.md").write_text(md)
    plot(t, OUT / "amplification.png")
    print(md)


if __name__ == "__main__":
    main()
