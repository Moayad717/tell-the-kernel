"""Checks for olmoe_routing.py on a tiny random OLMoE, no download needed.

Run: python analysis/test_olmoe_routing.py
"""

import csv
import io
import os
import sys

import torch
from transformers import OlmoeConfig, OlmoeForCausalLM

sys.path.insert(0, os.path.dirname(__file__))
import olmoe_routing as orr  # noqa: E402

N_LAYERS, N_EXPERT, K = 3, 8, 2


class FakeTok:
    def __call__(self, text, return_tensors=None):
        ids = torch.tensor([[1 + (ord(c) % 90) for c in text]])
        return type("B", (), {"input_ids": ids})()

    def decode(self, ids):
        return " ".join(map(str, ids))


def tiny():
    torch.manual_seed(0)
    cfg = OlmoeConfig(vocab_size=100, hidden_size=32, intermediate_size=16, num_hidden_layers=N_LAYERS,
                      num_attention_heads=4, num_key_value_heads=4, num_experts=N_EXPERT,
                      num_experts_per_tok=K, max_position_embeddings=64,
                      eos_token_id=None, pad_token_id=None, bos_token_id=None)
    return OlmoeForCausalLM(cfg).eval()


def rows_for(model, text, n):
    rec = orr.Recorder(model)
    buf = io.StringIO()
    with torch.inference_mode():
        n_prompt, _ = orr.run_prompt(model, FakeTok(), rec, "t", text, n, csv.writer(buf))
    buf.seek(0)
    cols = ["prompt_id", "token_index", "layer", "expert_ids", "phase", "token_id", "expert_weights"]
    return n_prompt, [dict(zip(cols, r)) for r in csv.reader(buf)]


def test_shape():
    model = tiny()
    n_prompt, rows = rows_for(model, "hello", 6)
    assert len(rows) == (n_prompt + 6) * N_LAYERS
    assert sum(r["phase"] == "decode" for r in rows) == 6 * N_LAYERS
    for r in rows:
        assert len(r["expert_ids"].split()) == K
        w = list(map(float, r["expert_weights"].split()))
        assert w == sorted(w, reverse=True)
    print("ok  one row per token and layer, k experts, weights in order")


def test_cache_matches_full_pass():
    """Routing with the KV cache must equal routing from one pass over the whole sequence."""
    model = tiny()
    n_prompt, rows = rows_for(model, "hello", 6)
    ids = [int(r["token_id"]) for r in rows if r["layer"] == "0"]
    rec = orr.Recorder(model)
    with torch.inference_mode():
        out = model(input_ids=torch.tensor([ids]), output_router_logits=True)
    full = rec.take()
    for r in rows:
        pos, layer = int(r["token_index"]), int(r["layer"])
        assert sorted(full[layer][0][pos]) == sorted(map(int, r["expert_ids"].split())), (pos, layer)
    # the model's own router logits give the same top k
    if getattr(out, "router_logits", None):
        for layer, lg in enumerate(out.router_logits):
            top = torch.topk(torch.softmax(lg.float(), -1), K, dim=-1).indices.tolist()
            for pos in range(len(ids)):
                assert sorted(top[pos]) == sorted(full[layer][0][pos])
        print("ok  cached decode equals full pass, and equals the model's router_logits")
    else:
        print("ok  cached decode equals full pass (router_logits not returned by this version)")


def test_summary(tmp="test_routing_tmp.csv"):
    model = tiny()
    _, rows = rows_for(model, "hello", 10)
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    text = orr.summarize(tmp, N_EXPERT, K)
    os.remove(tmp)
    assert "decode reuse" in text and len(text.splitlines()) == 2 + N_LAYERS
    print("ok  summary runs")


if __name__ == "__main__":
    test_shape()
    test_cache_matches_full_pass()
    test_summary()
