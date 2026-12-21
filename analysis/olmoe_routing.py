"""Expert routing of OLMoE per token and layer.

Runs the Hugging Face model on CPU, greedy, one token at a time, and records
which experts the router picks in every MoE layer. Columns are defined in
docs/data-format.md (routing.csv).

Example
  python analysis/olmoe_routing.py --limit 1 --tokens 16
  python analysis/olmoe_routing.py
  python olmoe_routing.py --device cuda --dtype float16 --prompts prompts.csv --out out
"""

import argparse
import csv
import os
import re
import sys
import time
from collections import defaultdict

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

GATE_RE = re.compile(r"layers\.(\d+)\.mlp\.gate$")


def router_logits(out, n_expert):
    """Router output to logits of shape (tokens, n_expert), any transformers version."""
    cands = [out] if torch.is_tensor(out) else [t for t in out if torch.is_tensor(t)]
    for t in cands:
        if t.is_floating_point() and t.shape[-1] == n_expert:
            return t.reshape(-1, n_expert).float()
    raise RuntimeError("router output has no tensor with one value per expert")


class Recorder:
    def __init__(self, model):
        self.n_expert = model.config.num_experts
        self.k = model.config.num_experts_per_tok
        self.norm = bool(getattr(model.config, "norm_topk_prob", False))
        self.logits = {}
        self.layers = []
        for name, mod in model.named_modules():
            m = GATE_RE.search(name)
            if m:
                layer = int(m.group(1))
                self.layers.append(layer)
                mod.register_forward_hook(self._hook(layer))
        if len(self.layers) != model.config.num_hidden_layers:
            sys.exit(f"found {len(self.layers)} router modules, expected {model.config.num_hidden_layers}")

    def _hook(self, layer):
        def f(_mod, _inp, out):
            self.logits[layer] = router_logits(out, self.n_expert)
        return f

    def take(self):
        """Top k experts and weights per layer for the last forward pass."""
        if sorted(self.logits) != sorted(self.layers):
            sys.exit("a router did not fire in the last forward pass")
        res = {}
        for layer, lg in self.logits.items():
            p = torch.softmax(lg, dim=-1)
            w, idx = torch.topk(p, self.k, dim=-1)
            if self.norm:
                w = w / w.sum(dim=-1, keepdim=True)
            res[layer] = (idx.tolist(), w.tolist())
        self.logits = {}
        return res


def run_prompt(model, tok, rec, prompt_id, text, n_tokens, writer):
    ids = tok(text, return_tensors="pt").input_ids.to(model.device)
    n_prompt = ids.shape[1]
    out = model(input_ids=ids, use_cache=True)
    past = out.past_key_values
    routes = rec.take()
    for pos in range(n_prompt):
        for layer in rec.layers:
            idx, w = routes[layer][0][pos], routes[layer][1][pos]
            writer.writerow([prompt_id, pos, layer, " ".join(map(str, idx)), "prefill",
                             int(ids[0, pos]), " ".join(f"{x:.4f}" for x in w)])
    nxt = out.logits[0, -1].argmax()
    gen = []
    for step in range(n_tokens):
        pos = n_prompt + step
        gen.append(int(nxt))
        out = model(input_ids=nxt.view(1, 1), past_key_values=past, use_cache=True)
        past = out.past_key_values
        routes = rec.take()
        for layer in rec.layers:
            idx, w = routes[layer][0][0], routes[layer][1][0]
            writer.writerow([prompt_id, pos, layer, " ".join(map(str, idx)), "decode",
                             gen[-1], " ".join(f"{x:.4f}" for x in w)])
        nxt = out.logits[0, -1].argmax()
    return n_prompt, tok.decode(gen)


def summarize(path, n_expert, k):
    """Basic numbers for the report: expert use per layer and reuse between tokens."""
    seen = defaultdict(lambda: defaultdict(int))
    prev = {}
    same, total = 0, 0
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            layer = int(r["layer"])
            ex = set(map(int, r["expert_ids"].split()))
            if r["phase"] != "decode":
                prev[(r["prompt_id"], layer)] = ex
                continue
            for e in ex:
                seen[layer][e] += 1
            key = (r["prompt_id"], layer)
            if key in prev:
                same += len(ex & prev[key])
                total += k
            prev[key] = ex
    lines = [f"decode reuse: {100 * same / total:.1f}% of the experts at a token were also used "
             f"by the previous token in the same layer (random would be {100 * k / n_expert:.1f}%)"]
    lines.append("layer, experts used at least once in decode, share of picks taken by the top 8 experts")
    for layer in sorted(seen):
        c = sorted(seen[layer].values(), reverse=True)
        lines.append(f"  {layer}: {len(c)} of {n_expert}, {100 * sum(c[:8]) / sum(c):.1f}%")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="allenai/OLMoE-1B-7B-0125")
    ap.add_argument("--prompts", default="shared/prompts.csv")
    ap.add_argument("--tokens", type=int, default=128, help="decode tokens per prompt")
    ap.add_argument("--limit", type=int, default=0, help="only the first N prompts")
    ap.add_argument("--dtype", default="bfloat16", choices=["bfloat16", "float16", "float32"])
    ap.add_argument("--device", default="cpu", help="cpu or cuda")
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--name", default="olmoe")
    ap.add_argument("--out", default="experiments/page-traces/results/maps")
    a = ap.parse_args()

    if a.threads:
        torch.set_num_threads(a.threads)
    with open(a.prompts, newline="", encoding="utf-8") as f:
        prompts = list(csv.DictReader(f))
    if a.limit:
        prompts = prompts[:a.limit]

    t0 = time.time()
    tok = AutoTokenizer.from_pretrained(a.model)
    model = AutoModelForCausalLM.from_pretrained(a.model, dtype=getattr(torch, a.dtype),
                                                 low_cpu_mem_usage=True, device_map=a.device)
    model.eval()
    rec = Recorder(model)
    print(f"loaded {a.model} in {time.time() - t0:.0f} s, {len(rec.layers)} layers, "
          f"{rec.n_expert} experts, top {rec.k}, norm_topk_prob={rec.norm}")

    os.makedirs(a.out, exist_ok=True)
    rpath = os.path.join(a.out, f"routing_{a.name}.csv")
    ppath = os.path.join(a.out, f"routing_prompts_{a.name}.csv")
    with open(rpath, "w", newline="", encoding="utf-8") as rf, \
            open(ppath, "w", newline="", encoding="utf-8") as pf, torch.inference_mode():
        rw = csv.writer(rf)
        rw.writerow(["prompt_id", "token_index", "layer", "expert_ids", "phase", "token_id", "expert_weights"])
        pw = csv.writer(pf)
        pw.writerow(["prompt_id", "prompt_tokens", "decode_tokens", "seconds", "text", "output"])
        for p in prompts:
            t1 = time.time()
            n_prompt, gen = run_prompt(model, tok, rec, p["prompt_id"], p["text"], a.tokens, rw)
            dt = time.time() - t1
            pw.writerow([p["prompt_id"], n_prompt, a.tokens, f"{dt:.1f}", p["text"], gen])
            rf.flush()
            pf.flush()
            print(f"{p['prompt_id']}: {n_prompt} prompt tokens, {a.tokens} decode, "
                  f"{dt:.0f} s ({a.tokens / dt:.1f} tok/s)")

    text = summarize(rpath, rec.n_expert, rec.k)
    with open(os.path.join(a.out, f"routing_summary_{a.name}.txt"), "w", encoding="utf-8") as f:
        f.write(f"model: {a.model}\ndtype: {a.dtype}\ndevice: {a.device}\nprompts: {len(prompts)}\n"
                f"decode tokens per prompt: {a.tokens}\n{text}\n")
    print(text)


if __name__ == "__main__":
    main()
