#!/usr/bin/env python3
"""GSM8K accuracy client for run_acc.sh.

  acc_client.py ask ARM START END     send questions START..END-1 of the fixed sample to the server on
                                      $PORT, append one JSON line per question to data/acc/ARM.jsonl
                                      (questions already there are skipped)
  acc_client.py summary               write results/accuracy.md from data/acc/*.jsonl
  acc_client.py summary2              round 2 (plan_round2.md): write results/accuracy_round2.md
  acc_client.py identity              round 2 check: is KHU (no memory limit) text identical to KH?

TASK=gsm8k (default) or TASK=humaneval (164 problems in their original order, scored by running the
problem's own tests on the answer in a separate process with no network, 20 s limit).
Arms whose name ends in U run without the memory limit (run_acc.sh). Only arms without a bias may
do that: their output does not depend on memory, which the identity check tests.

The sample: GSM8K test set (1,319 problems, ~/.cache/pinwheel-moe-acc/gsm8k/test.jsonl), shuffled
with random.Random(0). Greedy decoding, thinking off (empty thought channel), at most N_PREDICT
tokens. Scoring: the number after the last "Answer:" (else the last number in the text) against
the number after "####" in the reference.
"""
import json
import math
import os
import random
import re
import sys
import time
import urllib.request

here = os.path.dirname(os.path.abspath(__file__))
GSM = os.path.expanduser(os.environ.get("GSM8K", "~/.cache/pinwheel-moe-acc/gsm8k/test.jsonl"))
TASK = os.environ.get("TASK", "gsm8k")
HUMANEVAL = os.path.expanduser(os.environ.get("HUMANEVAL", "~/.cache/pinwheel-moe-acc/humaneval/HumanEval.jsonl.gz"))
MOE_MODEL = os.environ.get("MOE_MODEL", "gemma4_26b")
DATA = os.path.join(here, "data") if MOE_MODEL == "gemma4_26b" else os.path.join(here, "data", MOE_MODEL)
OUT = os.environ.get("ACC_OUT") or os.path.join(DATA, "acc" if TASK == "gsm8k" else f"acc_{TASK}")  # ACC_OUT: plan_remeasure.md
STOP = ["<|im_end|>"] if MOE_MODEL == "qwen3_30b" else ["<turn|>"]
PORT = int(os.environ.get("PORT", "8091"))
N_PREDICT = int(os.environ.get("N_PREDICT", "512" if TASK == "gsm8k" else "768"))
ORDER = ["KH", "KHB0.5", "KHB1", "KHB2", "KHB4"]

INSTR = ("Solve the following math problem. Reason briefly, step by step, then give the final "
         "answer on its own last line in the form \"Answer: <number>\".\n\n")


CODE_INSTR = ("Complete the following Python function. Write the whole function, with its signature and any "
              "imports it needs, in one ```python code block. Do not add tests or explanations.\n\n")


def sample():
    if TASK == "humaneval":
        import gzip
        rows = [json.loads(l) for l in gzip.open(HUMANEVAL, "rt", encoding="utf-8")]
        return list(enumerate(rows))
    rows = [json.loads(l) for l in open(GSM, encoding="utf-8")]
    idx = list(range(len(rows)))
    random.Random(0).shuffle(idx)
    return [(i, rows[i]) for i in idx]


def chat(text):
    if MOE_MODEL == "qwen3_30b":  # Instruct-2507 has no thinking mode
        return f"<|im_start|>user\n{text}<|im_end|>\n<|im_start|>assistant\n"
    return f"<|turn>user\n{text}<turn|>\n<|turn>model\n<|channel>thought\n<channel|>"


NUM = r"-?\$?\s*\d[\d,]*(?:\.\d+)?"


def to_num(s):
    s = s.replace("$", "").replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def extract(text):
    m = re.findall(r"Answer:\s*\**\s*(" + NUM + ")", text)
    if m:
        return to_num(m[-1]), "answer_line"
    m = re.findall(NUM, text)
    return (to_num(m[-1]), "last_number") if m else (None, "none")


def gold(ans):
    return to_num(ans.split("####")[-1])


def code_of(text):
    m = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    if m:
        return max(m, key=len), "code_block"
    m = re.search(r"```(?:python|py)?\s*\n(.*)", text, re.S)  # block cut by the token limit
    return (m.group(1), "open_block") if m else (text, "raw")


_SANDBOX = None


def sandbox():
    """["unshare", "-rn"] (no network) where user namespaces are allowed, else [] (plain subprocess)."""
    global _SANDBOX
    if _SANDBOX is None:
        import subprocess
        try:
            ok = subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=10).returncode == 0
        except Exception:
            ok = False
        _SANDBOX = ["unshare", "-rn"] if ok else []
    return _SANDBOX


def run_tests(row, code):
    import resource
    import subprocess
    import tempfile
    prog = row["prompt"] + "    pass\n\n" + code + "\n\n" + row["test"] + f"\ncheck({row['entry_point']})\n"

    def limits():
        resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "prog.py")
        open(f, "w", encoding="utf-8").write(prog)
        try:
            r = subprocess.run(sandbox() + [sys.executable, "-I", f], cwd=d, capture_output=True, text=True,
                               timeout=20, preexec_fn=limits)
            return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:200]
        except subprocess.TimeoutExpired:
            return False, "timeout"


def post(payload, timeout=1800):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/completion", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def ask(arm, start, end):
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"{arm}.jsonl")
    done = set()
    if os.path.exists(path):
        done = {json.loads(l)["qid"] for l in open(path, encoding="utf-8") if l.strip()}
    for pos, (qid, row) in enumerate(sample()[start:end], start):
        if qid in done:
            continue
        t0 = time.time()
        q = INSTR + row["question"] if TASK == "gsm8k" else CODE_INSTR + "```python\n" + row["prompt"] + "```"
        r = post({"prompt": chat(q), "n_predict": N_PREDICT, "temperature": 0, "top_k": 1,
                  "seed": 1, "stop": STOP, "cache_prompt": False})
        if TASK == "gsm8k":
            pred, how = extract(r.get("content", ""))
            g = gold(row["answer"])
            ok = pred is not None and g is not None and abs(pred - g) < 1e-6
        else:
            code, how = code_of(r.get("content", ""))
            ok, err = run_tests(row, code)
            g, pred = row["task_id"], ("pass" if ok else err)
            how += "+netns" if sandbox() else "+plain"
        tm = r.get("timings", {})
        rec = {"arm": arm, "pos": pos, "qid": qid, "gold": g, "pred": pred, "how": how,
               "correct": ok,
               "n_gen": tm.get("predicted_n"), "gen_tok_s": tm.get("predicted_per_second"),
               "n_prompt": tm.get("prompt_n"), "prompt_tok_s": tm.get("prompt_per_second"),
               "hit_limit": bool(r.get("stop_type") == "limit" or r.get("stopped_limit")),
               "wall_s": round(time.time() - t0, 2), "text": r.get("content", "")}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"  {arm:7s} #{pos:3d} q{qid:4d} {'ok ' if rec['correct'] else 'BAD'} gold={g} pred={pred} "
              f"n={rec['n_gen']} {rec['gen_tok_s'] or 0:.2f} tok/s {rec['wall_s']}s", flush=True)


def binom_two_sided(k, n):
    # exact McNemar: discordant pairs k of n under p = 1/2
    if n == 0:
        return 1.0
    lo = min(k, n - k)
    p = sum(math.comb(n, i) for i in range(lo + 1)) / 2 ** n
    return min(1.0, 2 * p)


def summary():
    res = {}
    for a in ORDER:
        p = os.path.join(OUT, f"{a}.jsonl")
        if os.path.exists(p):
            res[a] = {json.loads(l)["qid"]: json.loads(l) for l in open(p, encoding="utf-8") if l.strip()}
    if not res:
        print("no accuracy results yet")
        return
    common = set.intersection(*(set(v) for v in res.values()))
    base = res.get("KH")
    lines = ["# GSM8K accuracy under a 6 GiB memory limit (Gemma-4-26B-A4B Q4_K_M)\n",
             f"Questions answered by every arm: {len(common)}. Accuracy below is on those questions only.\n",
             "| Arm | correct | accuracy | 95% CI | vs KH | KH right, arm wrong | KH wrong, arm right | McNemar p | "
             "gen tok/s (median) | tokens/answer (mean) | hit token limit |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for a, rs in res.items():
        rows = [rs[q] for q in common]
        n = len(rows)
        if n == 0:
            continue
        c = sum(r["correct"] for r in rows)
        p = c / n
        z = 1.96
        den = 1 + z * z / n
        mid = (p + z * z / (2 * n)) / den
        half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
        if base and a != "KH":
            b_ = sum(base[q]["correct"] and not rs[q]["correct"] for q in common)
            c_ = sum((not base[q]["correct"]) and rs[q]["correct"] for q in common)
            kb = sum(base[q]["correct"] for q in common)
            vs = f"{(c - kb) / n * 100:+.1f} pts"
            mc = f"{binom_two_sided(b_, b_ + c_):.3f}"
        else:
            b_ = c_ = "-"
            vs = mc = "-"
        sp = sorted(r["gen_tok_s"] for r in rows if r.get("gen_tok_s"))
        med = sp[len(sp) // 2] if sp else float("nan")
        ng = [r["n_gen"] for r in rows if r.get("n_gen")]
        lim = sum(r["hit_limit"] for r in rows)
        lines.append(f"| {a} | {c}/{n} | {p * 100:.1f}% | {(mid - half) * 100:.1f} to {(mid + half) * 100:.1f}% | {vs} | "
                     f"{b_} | {c_} | {mc} | {med:.2f} | {sum(ng) / len(ng) if ng else 0:.0f} | {lim} |")
    lines.append("\nKH has no bias, so its answers are those of the unchanged model (bit-identical output was checked "
                 "in the speed runs). The bias arms change which experts run during generation only (the prompt pass "
                 "is unchanged). Each arm runs as one long-lived llama-server under the memory limit, so the cache "
                 "carries over between questions, as in real use. McNemar: exact two-sided test on the questions where "
                 "KH and the arm disagree.\n")
    text = "\n".join(lines)
    open(os.path.join(here, "results", "accuracy.md"), "w", encoding="utf-8").write(text + "\n")
    print(text)


def load(arm, task_dir):
    p = os.path.join(DATA, task_dir, f"{arm}.jsonl")
    return {json.loads(l)["qid"]: json.loads(l) for l in open(p, encoding="utf-8") if l.strip()} if os.path.exists(p) else {}


def identity():
    """KHU (no memory limit) against KH (6 GiB limit) on the questions both answered: same text?"""
    rows = []
    for task_dir in ("acc", "acc_humaneval"):
        kh, khu = load("KH", task_dir), load("KHU", task_dir)
        both = sorted(set(kh) & set(khu))
        same = sum(kh[q]["text"] == khu[q]["text"] for q in both)
        if both:
            rows.append((task_dir, len(both), same))
            print(f"{task_dir}: {same}/{len(both)} identical")
    return rows


def wilson(c, n, z=1.96):
    p = c / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (mid - half) * 100, (mid + half) * 100


def med(xs):
    xs = sorted(x for x in xs if x)
    return xs[len(xs) // 2] if xs else float("nan")


def summary2():
    out = ["# Round 2: more GSM8K questions and HumanEval (plan_round2.md)\n" if MOE_MODEL == "gemma4_26b"
           else f"# {MOE_MODEL}: GSM8K accuracy, KH against KHB1 (plan_qwen3_30b.md)\n"]
    for task_dir, name in (("acc", "GSM8K"), ("acc_humaneval", "HumanEval (pass@1, greedy)")):
        kh, khu, b1 = load("KH", task_dir), load("KHU", task_dir), load("KHB1", task_dir)
        base = dict(khu)
        base.update(kh)  # KH (with the limit) where it exists, else KHU: same text where both ran
        common = sorted(set(base) & set(b1))
        if not common:
            continue
        n = len(common)
        cb = sum(base[q]["correct"] for q in common)
        c1 = sum(b1[q]["correct"] for q in common)
        lost = sum(base[q]["correct"] and not b1[q]["correct"] for q in common)
        won = sum((not base[q]["correct"]) and b1[q]["correct"] for q in common)
        lo0, hi0 = wilson(cb, n)
        lo1, hi1 = wilson(c1, n)
        out += [f"## {name}: {n} questions answered by both\n",
                "| Arm | correct | accuracy | 95% CI | gen tok/s (median) | tokens/answer (mean) | hit token limit |",
                "|---|---|---|---|---|---|---|",
                f"| KH (unchanged model) | {cb}/{n} | {cb / n * 100:.1f}% | {lo0:.1f} to {hi0:.1f}% | "
                f"{med(kh[q]['gen_tok_s'] for q in common if q in kh):.2f} (with the limit, {sum(q in kh for q in common)} answers) | "
                f"{sum(base[q]['n_gen'] or 0 for q in common) / n:.0f} | {sum(base[q]['hit_limit'] for q in common)} |",
                f"| KHB1 | {c1}/{n} | {c1 / n * 100:.1f}% | {lo1:.1f} to {hi1:.1f}% | "
                f"{med(b1[q]['gen_tok_s'] for q in common):.2f} | {sum(b1[q]['n_gen'] or 0 for q in common) / n:.0f} | "
                f"{sum(b1[q]['hit_limit'] for q in common)} |",
                f"\nKHB1 vs KH: {(c1 - cb) / n * 100:+.1f} points; KH right and KHB1 wrong {lost}, the reverse {won}; "
                f"exact McNemar p = {binom_two_sided(lost, lost + won):.3f}.\n"]
        # paired difference interval (Wald on the paired difference, for the size of a possible loss)
        d = (won - lost) / n
        var = ((won + lost) / n - d * d) / n
        out.append(f"95% interval for the difference (paired): {(d - 1.96 * math.sqrt(var)) * 100:+.1f} to "
                   f"{(d + 1.96 * math.sqrt(var)) * 100:+.1f} points.\n")
    ids = identity()
    if ids:
        out.append("Identity check, KHU (no memory limit) against KH (6 GiB limit), same questions: " +
                   "; ".join(f"{t}: {s}/{n} identical" for t, n, s in ids) + ".\n")
    text = "\n".join(out)
    name = "accuracy_round2.md" if MOE_MODEL == "gemma4_26b" else f"accuracy_{MOE_MODEL}.md"
    os.makedirs(os.path.join(here, "results"), exist_ok=True)
    open(os.path.join(here, "results", name), "w", encoding="utf-8").write(text + "\n")
    print(text)


if __name__ == "__main__":
    if sys.argv[1] == "ask":
        ask(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
    elif sys.argv[1] == "summary":
        summary()
    elif sys.argv[1] == "summary2":
        summary2()
    elif sys.argv[1] == "identity":
        rows = identity()
        sys.exit(0 if rows and all(s == n for _, n, s in rows) else 1)
