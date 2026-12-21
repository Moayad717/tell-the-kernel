#!/usr/bin/env python3
"""Predictions for the Pi 4 runs, and the comparison after them.

Rule (plan.md): reads per token at a cap of 70% of the file and a lock of 75% of the cap are taken
from the laptop's measured reads in the same setting (experiments/hardware-evaluation, 5 runs each),
because they are set by the model's access order and the page cache, not by the machine. Speed is
then set by the Pi's own drive and compute:

    seconds per token = 1 / fast + reads_per_token / drive_speed

fast = uncapped tok/s with a warm cache on the Pi, drive_speed = single-thread read MiB/s on the
cold model file (the laptop's numbers were made the same way). The number of tokens per run is
chosen so that a stock run takes about 10 minutes, between 20 and 100.

  predict_pi.py --results results --laptop laptop_models_summary.csv --models "tinyllama qwen3_1_7b"
  predict_pi.py --results results --summary
"""
import argparse
import csv
import os
import re
import statistics as st


def read_csv(p):
    return list(csv.DictReader(open(p, encoding="utf-8"))) if os.path.exists(p) else []


ap = argparse.ArgumentParser()
ap.add_argument("--results", required=True)
ap.add_argument("--laptop")
ap.add_argument("--models", default="")
ap.add_argument("--summary", action="store_true")
ap.add_argument("--data", help="run folders (default: ../data next to --results); exact tok/s is read from their stderr")
a = ap.parse_args()

pred_csv = os.path.join(a.results, "predictions.csv")

if not a.summary:
    drive = {r["model"]: float(r["mib_per_s"]) for r in read_csv(os.path.join(a.results, "drive.csv")) if r["threads"] == "1" and r["mib_per_s"]}
    fast = {r["model"]: float(r["tok_per_s"]) for r in read_csv(os.path.join(a.results, "fast.csv")) if r["tok_per_s"]}
    lap = {(r["model"], r["arm"]): r for r in read_csv(a.laptop)}
    rows = []
    for m in a.models.split():
        if m not in drive or m not in fast:
            raise SystemExit(f"missing drive or fast number for {m}: run './run_pi.sh drive' and './run_pi.sh fast'")
        rs, rk = float(lap[(m, "S")]["read_mib_per_token"]), float(lap[(m, "K")]["read_mib_per_token"])
        ps = 1 / (1 / fast[m] + rs / drive[m])
        pk = 1 / (1 / fast[m] + rk / drive[m])
        n = int(min(100, max(20, round(600 * ps))))
        rows.append([m, f"{drive[m]:.0f}", f"{fast[m]:.2f}", f"{rs:.0f}", f"{rk:.0f}", f"{ps:.3f}", f"{pk:.3f}", f"{pk / ps:.2f}", n])
    with open(pred_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["model", "drive_mib_s", "fast_tok_s", "reads_S", "reads_K", "pred_S", "pred_K", "pred_ratio", "n_tokens"])
        w.writerows(rows)
    print("| Model | Drive MiB/s | Fast tok/s | Reads S | Reads K | S pred | K pred | Ratio pred | Tokens |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print("| " + " | ".join(str(x) for x in r) + " |")
    print(f"\nwritten to {pred_csv}. Paste the table into plan.md, commit and push it, THEN run './run_pi.sh run'.")
else:
    pred = {r["model"]: r for r in read_csv(pred_csv)}
    runs = [r for r in read_csv(os.path.join(a.results, "runs.csv")) if r["exit_code"] == "0" and r["tok_per_s"] not in ("", "NA")]
    data = a.data or os.path.join(a.results, "..", "data")
    for r in runs:  # runs.csv keeps llama.cpp's 2-decimal tok/s; recompute it exactly from the eval time line
        f = os.path.join(data, r["run_id"], "stderr.txt")
        if os.path.exists(f):
            for line in open(f, encoding="utf-8", errors="replace"):
                m_ = re.search(r" eval time =\s*([0-9.]+) ms /\s*([0-9]+) runs", line)
                if m_ and "prompt" not in line:
                    r["tok_per_s"] = str(int(m_.group(2)) / (float(m_.group(1)) / 1000))
    print("| Model | S tok/s | K tok/s | Ratio | S pred | K pred | Ratio pred | S read MiB/token | K read MiB/token |")
    print("|---|---|---|---|---|---|---|---|---|")
    for m in pred:
        s = [float(r["tok_per_s"]) for r in runs if r["model"] == m and r["arm"] == "S"]
        k = [float(r["tok_per_s"]) for r in runs if r["model"] == m and r["arm"] == "K"]
        rs = [float(r["disk_read_mib"]) / float(r["n_tokens"]) for r in runs if r["model"] == m and r["arm"] == "S"]
        rk = [float(r["disk_read_mib"]) / float(r["n_tokens"]) for r in runs if r["model"] == m and r["arm"] == "K"]
        if not s or not k:
            continue
        p = pred[m]
        print(f"| {m} | {st.mean(s):.4f} ± {(max(s) - min(s)) / 2:.4f} | {st.mean(k):.4f} ± {(max(k) - min(k)) / 2:.4f} | "
              f"{st.mean(k) / st.mean(s):.2f} | {p['pred_S']} | {p['pred_K']} | {p['pred_ratio']} | {st.mean(rs):.0f} | {st.mean(rk):.0f} |")
    print("\nRead MiB/token is the whole run's disk reads (load and prompt included) over the generated tokens, so it is an upper bound.")
    print("Pass rules (plan.md): cliff = S below half of fast; lock helps = K/S >= 1.2 on two models; prediction = within 25%.")
