#!/usr/bin/env python3
"""Tables for experiments/moe-streaming from results/speed_runs.csv and results/quality_runs.csv.

Speed: mean tok/s per arm and cap over the official repetitions (trace runs left out), half the
range as the spread, speed against stock S in the same cap, disk MiB read per generated token,
share of picked experts that were fully cached. Quality: per arm and cap, mean KL divergence and
top-1 agreement with the unchanged model over the three reference answers. Writes results/summary.md.
"""
import csv
import os
import statistics as st
from collections import defaultdict

here = os.path.dirname(os.path.abspath(__file__))
MOE_MODEL = os.environ.get("MOE_MODEL", "gemma4_26b")  # qwen3_30b: results/qwen3_30b and data/qwen3_30b
res = os.path.join(here, "results") if MOE_MODEL == "gemma4_26b" else os.path.join(here, "results", MOE_MODEL)
data = os.path.join(here, "data") if MOE_MODEL == "gemma4_26b" else os.path.join(here, "data", MOE_MODEL)


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def load(name):
    p = os.path.join(res, name)
    return list(csv.DictReader(open(p, encoding="utf-8"))) if os.path.exists(p) else []


out = []
speed = [r for r in load("speed_runs.csv") if r["trace"] == "0" and r["exit_code"] == "0" and num(r["tok_per_s"])]
order = ["S0", "S", "H", "K", "KH", "KHB0.5", "KHB1", "KHB2", "KHB4", "KHB8", "HB4"]
if speed:
    out.append("## Speed, prompt p00 (3 repetitions at 6144 MiB, 2 at 4096)\n")
    out.append("| Arm | Cap MiB | tok/s | spread | vs stock S0 | disk MiB/token | picked fully cached | picks changed |")
    out.append("|---|---|---|---|---|---|---|---|")
    g = defaultdict(list)
    for r in speed:
        if r["prompt_id"] == "p00":
            g[(r["arm"], r["cap_mib"])].append(r)
    for cap in ["6144", "4096"]:
        base = [num(r["tok_per_s"]) for r in g.get(("S0", cap), [])] or [num(r["tok_per_s"]) for r in g.get(("S", cap), [])]
        b = st.mean(base) if base else None
        for a in order:
            rs = g.get((a, cap))
            if not rs:
                continue
            t = [num(r["tok_per_s"]) for r in rs]
            n_tok = 128
            rd = [num(r["decode_read_mib_per_tok"]) for r in rs if num(r.get("decode_read_mib_per_tok")) is not None]
            pk = [(num(r["picked_cached"]), num(r["picked"])) for r in rs if num(r["picked"])]
            ch = [(num(r["changed"]) or 0) / num(r["picked"]) for r in rs if num(r["picked"]) and a.find("B") >= 0]
            out.append(
                f"| {a} | {cap} | {st.mean(t):.2f} | {(max(t) - min(t)) / 2:.2f} | "
                f"{(st.mean(t) / b) if b else float('nan'):.2f} | {f'{st.mean(rd):.0f}' if rd else 'n/a'} | "
                f"{(f'{sum(x for x, _ in pk) / sum(y for _, y in pk) * 100:.0f}%') if pk else 'n/a'} | "
                f"{(st.mean(ch) * 100) if ch else 0:.0f}% |"
            )
    out.append("\nDisk MiB per token: storage reads of the process from the first generated token on (/proc/self/io), "
               "measured by the engine, so S0 (no measurement) has none. Every arm except S0 carries the same measurement "
               "callback (sampling which picked experts are cached), and S against S0 shows what it costs. Ratios are "
               "against S0, so the callback's cost counts against every change tested.\n")
    out.append("## Speed on the other prompts (6144 MiB, one run each)\n")
    out.append("| Arm | p01 tok/s | p02 tok/s |")
    out.append("|---|---|---|")
    for a in order:
        cells = []
        for pid in ["p01", "p02"]:
            v = [num(r["tok_per_s"]) for r in speed if r["arm"] == a and r["prompt_id"] == pid and r["cap_mib"] == "6144"]
            cells.append(f"{st.mean(v):.2f}" if v else "")
        if any(cells):
            out.append(f"| {a} | " + " | ".join(cells) + " |")

    # output identity: arms without a bias must print the same text as S for the same prompt and cap
    out.append("\n## Output identity (arms without a bias against S)\n")
    texts = {}
    for r in speed:
        p = os.path.join(data, r["run_id"], "output.txt")
        if os.path.exists(p):
            texts.setdefault((r["arm"], r["cap_mib"], r["prompt_id"]), set()).add(open(p, encoding="utf-8", errors="replace").read())
    for (a, cap, pid), tx in sorted(texts.items()):
        if "B" in a:
            continue
        ref = texts.get(("S0", cap, pid)) or texts.get(("S", cap, pid))
        same = ref is not None and tx == ref and len(tx) == 1
        out.append(f"- {a} cap {cap} {pid}: {'identical to S' if same else 'DIFFERENT from S, check'}")

# Official rerun (OFFICIAL=1: record_run.sh, drop_caches, recorder). record_run.sh does not store the arm,
# so runs are matched to data/done_official.txt in run order, then checked against each run's moe report.
off = [r for r in load("runs.csv") if r["tag"] == "official" and "gemma-4-26B" in r["run_id"]] if MOE_MODEL == "gemma4_26b" else []
done_off = os.path.join(here, "data", "done_official.txt")
if off and os.path.exists(done_off):
    jobs = [l.split() for l in open(done_off) if l.startswith("speed ")]
    off.sort(key=lambda r: r["run_id"][:15])
    bad = []
    rows = []
    for r, j in zip(off, jobs):
        _, a, cap, pid, rep = j
        if r["cap_mib"] != cap:
            bad.append(r["run_id"])
        rep_line = ""
        p = os.path.join(here, "data", r["run_id"], "output.txt")
        if os.path.exists(p):
            rep_line = next((l for l in open(p, encoding="utf-8", errors="replace") if l.startswith("moe: decode")), "")
        f = dict(zip(rep_line.split()[1::2], rep_line.split()[2::2])) if rep_line else {}
        ok = (a == "S0") == (not f) and (not f or ((num(f.get("changed_by_bias")) or 0) > 0) == ("B" in a)
                                         and ((num(f.get("hinted_experts")) or 0) > 0) == ("H" in a))
        if not ok:
            bad.append(r["run_id"])
        rows.append((a, cap, pid, num(r["tok_per_s"]), num(f.get("decode_read_mib_per_token")), r["exit_code"]))
    out.append("\n## Official rerun (drop_caches + recorder, sudo), prompt p00\n")
    out.append("| Arm | Cap MiB | tok/s | spread | vs stock S0 | disk MiB/token |")
    out.append("|---|---|---|---|---|---|")
    for cap in ["6144", "4096"]:
        g = defaultdict(list)
        for a, c, pid, t, rd, rc in rows:
            if c == cap and pid == "p00" and rc == "0" and t:
                g[a].append((t, rd))
        b = st.mean(t for t, _ in g["S0"]) if g.get("S0") else None
        for a in order:
            if a not in g:
                continue
            t = [x for x, _ in g[a]]
            rd = [y for _, y in g[a] if y is not None]
            out.append(f"| {a} | {cap} | {st.mean(t):.2f} | {(max(t) - min(t)) / 2:.2f} | "
                       f"{(st.mean(t) / b) if b else float('nan'):.2f} | {f'{st.mean(rd):.0f}' if rd else 'n/a'} |")
    out.append("\n| Arm | p01 tok/s | p02 tok/s |")
    out.append("|---|---|---|")
    for a in order:
        cells = [next((f"{t:.2f}" for x, c, pid, t, _, rc in rows if x == a and c == "6144" and pid == q and rc == "0"), "")
                 for q in ["p01", "p02"]]
        if any(cells):
            out.append(f"| {a} | " + " | ".join(cells) + " |")
    out.append(f"\nArm match check against each run's moe report: "
               f"{'all ' + str(len(rows)) + ' runs consistent' if not bad else 'MISMATCH in ' + ', '.join(bad)}.\n")

qual = [r for r in load("quality_runs.csv") if r["exit_code"] == "0"]
if qual:
    out.append("\n## Quality: teacher-forced on the unchanged model's own answers (3 prompts, first 512 tokens, last 256 scored)\n")
    out.append("| Arm | Cap MiB | mean KLD | KLD 99% | same top token | picks changed |")
    out.append("|---|---|---|---|---|---|")
    g = defaultdict(list)
    for r in qual:
        if r["arm"] != "base":
            g[(r["arm"], r["cap_mib"])].append(r)
    for (a, cap), rs in sorted(g.items(), key=lambda x: (x[0][1] != "6144", float(x[0][0].split("B")[-1]) if "B" in x[0][0] else 0)):
        k = [num(r["mean_kld"]) for r in rs if num(r["mean_kld"]) is not None]
        k99 = [num(r["kld_99"]) for r in rs if num(r["kld_99"]) is not None]
        t = [num(r["same_top_pct"]) for r in rs if num(r["same_top_pct"]) is not None]
        ch = [num(r["changed"]) / num(r["picked"]) for r in rs if num(r["picked"]) and num(r["changed"]) is not None]
        out.append(
            f"| {a} | {cap} | {st.mean(k):.4f} | {st.mean(k99):.3f} | {st.mean(t):.1f}% | "
            f"{(st.mean(ch) * 100) if ch else 0:.0f}% |" if k and t else f"| {a} | {cap} | NA | NA | NA | |"
        )
    out.append("\nKH has no bias, so its KLD should be about 0: it checks the method. For scale, Q4_K_M against the "
               "full-precision model is commonly a KLD of a few hundredths and 90 to 97% same top token.\n")

text = "\n".join(out) if out else "no results yet"
os.makedirs(res, exist_ok=True)
open(os.path.join(res, "summary.md"), "w", encoding="utf-8").write(f"# MoE streaming results ({MOE_MODEL})\n\n" + text + "\n")
print(text)
