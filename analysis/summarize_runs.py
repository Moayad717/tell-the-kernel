#!/usr/bin/env python3
# summarize_runs.py - build cap_table.md from runs.csv (official rows only)
#
# usage: python3 analysis/summarize_runs.py

import csv
import statistics
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
RUNS_CSV = REPO_DIR / "experiments" / "pilot-cap-sweep" / "results" / "runs.csv"
CAP_TABLE = REPO_DIR / "experiments" / "pilot-cap-sweep" / "results" / "cap_table.md"

N_TOKENS = 200  # -n 200 in pilot_cap_sweep.sh
CAP_ORDER = ["none", "100", "80", "60", "40"]


def cap_sort_key(cap):
    return CAP_ORDER.index(cap) if cap in CAP_ORDER else len(CAP_ORDER)


def load_official_rows():
    with open(RUNS_CSV, newline="") as f:
        return [row for row in csv.DictReader(f) if row["tag"] == "official"]


def main():
    rows = load_official_rows()
    if not rows:
        print("No official rows in runs.csv - nothing to summarize.")
        return

    groups = {}
    for row in rows:
        groups.setdefault((row["mode"], row["cap"]), []).append(row)

    lines = ["# Cap table", "", "Built from `runs.csv`, `tag == official` only.", ""]

    for mode in sorted({r["mode"] for r in rows}):
        lines.append(f"## {mode} mode")
        lines.append("")
        lines.append("| Cap | Cap (MiB) | tok/s mean | tok/s min | tok/s max | major faults mean | faults per token |")
        lines.append("|---|---|---|---|---|---|---|")

        caps = sorted({c for (m, c) in groups if m == mode}, key=cap_sort_key)
        for cap in caps:
            group = groups[(mode, cap)]
            tok_vals = [float(r["tok_per_s"]) for r in group if r["tok_per_s"] != "NA"]
            fault_vals = [float(r["major_faults"]) for r in group if r["major_faults"] != "NA"]
            cap_mib = group[0]["cap_mib"]

            if tok_vals:
                tok_mean, tok_min, tok_max = statistics.mean(tok_vals), min(tok_vals), max(tok_vals)
            else:
                tok_mean = tok_min = tok_max = float("nan")

            if fault_vals:
                fault_mean = statistics.mean(fault_vals)
                faults_per_token = fault_mean / N_TOKENS
            else:
                fault_mean = faults_per_token = float("nan")

            lines.append(
                f"| {cap} | {cap_mib} | {tok_mean:.2f} | {tok_min:.2f} | {tok_max:.2f} "
                f"| {fault_mean:.0f} | {faults_per_token:.1f} |"
            )
        lines.append("")

    CAP_TABLE.write_text("\n".join(lines) + "\n")
    print(f"wrote {CAP_TABLE}")


if __name__ == "__main__":
    main()
