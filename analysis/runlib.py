"""Load any phase folder into one table, one row per run.

Sources per run
  runs.csv          tag, mode, cap, cap_mib, tok_per_s, major_faults, read_mib, n_tokens
  data/<run>/time.txt      peak RSS, file system inputs (512 byte blocks)
  data/<run>/run_card.txt  -n flag, used when runs.csv has no n_tokens

Read per run
  read_mib from runs.csv when present, else file system inputs from time.txt.
  The two agree within a few MiB on runs that have both.

Usage
  from runlib import load_experiment, summarize
  runs = load_experiment("cliff-and-amplification")
"""

import re
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TOKENS = 200  # The pilot sweep used -n 200 and had no n_tokens column
CAP_ORDER = {"none": 1000}


def experiment_dir(phase):
    p = Path(phase)
    return p if p.is_dir() else ROOT / "experiments" / phase


def parse_time(path):
    out = {"peak_rss_mib": None, "fs_read_mib": None}
    if not path.is_file():
        return out
    text = path.read_text(errors="ignore")
    m = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", text)
    if m:
        out["peak_rss_mib"] = int(m.group(1)) / 1024
    m = re.search(r"File system inputs:\s*(\d+)", text)
    if m:
        out["fs_read_mib"] = int(m.group(1)) * 512 / 2**20
    return out


def parse_card(path):
    out = {"card_tokens": None, "card_tag": None}
    if not path.is_file():
        return out
    text = path.read_text(errors="ignore")
    m = re.search(r"\s-n\s+(\d+)", text)
    if m:
        out["card_tokens"] = int(m.group(1))
    m = re.search(r"^tag:\s*(\S+)", text, re.M)
    if m:
        out["card_tag"] = m.group(1)
    return out


def model_from_run_id(run_id):
    # <date>_<time>_<model file>_cap<cap>_<mode>_r<rep>
    m = re.match(r"\d{8}_\d{6}_(.+)_cap[^_]+_[^_]+_r\d+$", run_id)
    name = m.group(1) if m else "unknown"
    return re.sub(r"\.gguf$", "", name)


def load_experiment(phase, default_tokens=DEFAULT_TOKENS):
    pdir = experiment_dir(phase)
    csv_path = pdir / "results" / "runs.csv"
    runs = pd.read_csv(csv_path, dtype={"cap": str, "cap_mib": str})
    data = pdir / "data"

    extra = []
    for rid in runs["run_id"]:
        row = {"model": model_from_run_id(rid)}
        row.update(parse_time(data / rid / "time.txt"))
        row.update(parse_card(data / rid / "run_card.txt"))
        extra.append(row)
    runs = pd.concat([runs, pd.DataFrame(extra)], axis=1)

    if "n_tokens" not in runs.columns:
        runs["n_tokens"] = pd.NA
    runs["n_tokens"] = (pd.to_numeric(runs["n_tokens"], errors="coerce")
                        .fillna(runs["card_tokens"])
                        .fillna(default_tokens)
                        .astype(int))

    for col in ("cap_mib", "tok_per_s", "major_faults", "read_mib"):
        if col not in runs.columns:
            runs[col] = pd.NA
        runs[col] = pd.to_numeric(runs[col], errors="coerce")
    # The cliff study added nice and stress, older rows mean 0
    for col in ("nice", "stress"):
        if col not in runs.columns:
            runs[col] = 0
        runs[col] = pd.to_numeric(runs[col], errors="coerce").fillna(0).astype(int)

    runs["read_source"] = runs["read_mib"].notna().map({True: "read_mib", False: "time.txt"})
    runs["read_mib"] = runs["read_mib"].fillna(runs["fs_read_mib"])
    runs.loc[runs["read_mib"].isna(), "read_source"] = "none"

    runs["faults_per_tok"] = runs["major_faults"] / runs["n_tokens"]
    runs["read_per_tok"] = runs["read_mib"] / runs["n_tokens"]
    runs["kib_per_fault"] = runs["read_mib"] * 1024 / runs["major_faults"]

    # uncapped peak per model and mode: cap none runs, else peak_mib_<key>_<mode>.txt
    unc = runs[(runs["cap"] == "none") & (runs["exit_code"] == 0)]
    peak = unc.groupby(["model", "mode"])["peak_rss_mib"].max().dropna().to_dict()
    for f in (pdir / "results").glob("peak_mib_*_*.txt"):
        key, mode = f.stem[len("peak_mib_"):].rsplit("_", 1)
        for m in runs["model"].unique():
            if key.lower() in m.lower() and (m, mode) not in peak:
                peak[(m, mode)] = float(f.read_text().strip())
    runs["peak_mib"] = [peak.get((m, md)) for m, md in zip(runs["model"], runs["mode"])]
    runs["missing_mib"] = runs["peak_mib"] - runs["cap_mib"]
    # nothing is missing when the cap is above the peak
    runs.loc[runs["missing_mib"] <= 0, "missing_mib"] = pd.NA

    # one time model load, from runs where nothing is missing
    full = runs[runs["missing_mib"].isna() & (runs["stress"] == 0) & (runs["exit_code"] == 0)]
    load = full.groupby(["model", "mode"])["read_mib"].median().to_dict()
    runs["load_mib"] = [load.get((m, md), 0) for m, md in zip(runs["model"], runs["mode"])]
    runs["net_read_per_tok"] = (runs["read_mib"] - runs["load_mib"]) / runs["n_tokens"]

    # DECISIONS 2026-10-18: file mode only, load taken out
    runs["amplification"] = runs["net_read_per_tok"] / runs["missing_mib"]
    runs.loc[runs["mode"] != "file", "amplification"] = pd.NA
    return runs


def summarize(runs, tag="official"):
    df = runs[runs["tag"] == tag] if tag else runs
    g = df.groupby(["model", "mode", "stress", "nice", "cap", "cap_mib", "n_tokens"], dropna=False)
    s = g.agg(
        runs=("run_id", "count"),
        tok_s=("tok_per_s", "mean"),
        tok_min=("tok_per_s", "min"),
        tok_max=("tok_per_s", "max"),
        faults_per_tok=("faults_per_tok", "mean"),
        read_per_tok=("read_per_tok", "mean"),
        net_read_per_tok=("net_read_per_tok", "mean"),
        missing_mib=("missing_mib", "mean"),
        amplification=("amplification", "mean"),
        amp_min=("amplification", "min"),
        amp_max=("amplification", "max"),
    ).reset_index()
    s["cap_sort"] = s["cap_mib"].fillna(1e9)
    s = s.sort_values(["model", "mode", "stress", "nice", "cap_sort"], ascending=[True, True, True, False, False])
    return s.drop(columns="cap_sort").reset_index(drop=True)


def to_markdown(summary):
    cols = ["model", "mode", "stress", "nice", "cap", "cap_mib", "n_tokens", "runs", "tok_s",
            "faults_per_tok", "net_read_per_tok", "missing_mib", "amplification"]
    head = ["Model", "Mode", "Stress", "Nice", "Cap", "Cap (MiB)", "Tokens", "Runs", "tok/s",
            "Faults per token", "Read per token, no load (MiB)", "Missing (MiB)", "Amplification"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for _, r in summary[cols].iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if pd.isna(v):
                cells.append("")
            elif isinstance(v, float):
                cells.append(f"{v:.2f}" if c in ("tok_s", "amplification") else f"{v:.1f}" if v % 1 else f"{v:.0f}")
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
