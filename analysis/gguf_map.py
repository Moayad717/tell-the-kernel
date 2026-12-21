"""Read a GGUF header and write tensor_map and expert_map.

Reads only the header, from a local file or a URL with HTTP range requests,
so the model file is never downloaded. Columns are defined in docs/data-format.md.

Example
  python analysis/gguf_map.py --name olmoe --url https://huggingface.co/allenai/OLMoE-1B-7B-0125-GGUF/resolve/main/OLMoE-1B-7B-0125-Q4_K_M.gguf
  python analysis/gguf_map.py --name qwen3 --file D:/models/Qwen3-8B-Q4_K_M.gguf
"""

import argparse
import csv
import os
import re
import struct
import sys
import urllib.request

# ggml type id: (name, elements per block, bytes per block)
GGML_TYPES = {
    0: ("F32", 1, 4), 1: ("F16", 1, 2), 2: ("Q4_0", 32, 18), 3: ("Q4_1", 32, 20),
    6: ("Q5_0", 32, 22), 7: ("Q5_1", 32, 24), 8: ("Q8_0", 32, 34), 9: ("Q8_1", 32, 36),
    10: ("Q2_K", 256, 84), 11: ("Q3_K", 256, 110), 12: ("Q4_K", 256, 144),
    13: ("Q5_K", 256, 176), 14: ("Q6_K", 256, 210), 15: ("Q8_K", 256, 292),
    16: ("IQ2_XXS", 256, 66), 17: ("IQ2_XS", 256, 74), 18: ("IQ3_XXS", 256, 98),
    19: ("IQ1_S", 256, 50), 20: ("IQ4_NL", 32, 18), 21: ("IQ3_S", 256, 110),
    22: ("IQ2_S", 256, 82), 23: ("IQ4_XS", 256, 136), 24: ("I8", 1, 1),
    25: ("I16", 1, 2), 26: ("I32", 1, 4), 27: ("I64", 1, 8), 28: ("F64", 1, 8),
    29: ("IQ1_M", 256, 56), 30: ("BF16", 1, 2),
}

# metadata value types
SCALARS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f",
           7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
T_STRING, T_ARRAY = 8, 9

EXPERT_RE = re.compile(r"^blk\.(\d+)\.ffn_(\w+?)_exps\.weight$")
LAYER_RE = re.compile(r"^blk\.(\d+)\.")


class Source:
    """Byte reader over a file or a URL, fetches chunks only when needed."""

    def __init__(self, path=None, url=None, chunk=4 << 20):
        self.path, self.url, self.chunk = path, url, chunk
        self.buf = b""
        self.pos = 0
        self.size = None
        self.fetched = 0
        if path:
            self.size = os.path.getsize(path)

    def _grow(self, need):
        while len(self.buf) < need:
            start = len(self.buf)
            end = start + max(self.chunk, need - start) - 1
            if self.path:
                with open(self.path, "rb") as f:
                    f.seek(start)
                    data = f.read(end - start + 1)
            else:
                req = urllib.request.Request(self.url, headers={"Range": f"bytes={start}-{end}"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    if r.status != 206:
                        sys.exit(f"server ignored the range request (HTTP {r.status})")
                    cr = r.headers.get("Content-Range", "")
                    if "/" in cr and cr.split("/")[1].isdigit():
                        self.size = int(cr.split("/")[1])
                    data = r.read()
            if not data:
                sys.exit("unexpected end of file in the header")
            self.buf += data
            self.fetched += len(data)

    def read(self, n):
        self._grow(self.pos + n)
        out = self.buf[self.pos:self.pos + n]
        self.pos += n
        return out

    def unpack(self, fmt):
        return struct.unpack(fmt, self.read(struct.calcsize(fmt)))[0]

    def string(self):
        n = self.unpack("<Q")
        return self.read(n).decode("utf-8", errors="replace")


def read_value(src, vtype):
    if vtype in SCALARS:
        return src.unpack(SCALARS[vtype])
    if vtype == T_STRING:
        return src.string()
    if vtype == T_ARRAY:
        itype = src.unpack("<I")
        n = src.unpack("<Q")
        return [read_value(src, itype) for _ in range(n)]
    sys.exit(f"unknown metadata type {vtype}")


def tensor_bytes(dims, ttype):
    if ttype not in GGML_TYPES:
        return None
    _, blck, size = GGML_TYPES[ttype]
    n = 1
    for d in dims:
        n *= d
    return n // blck * size


def read_header(src):
    if src.read(4) != b"GGUF":
        sys.exit("not a GGUF file")
    version = src.unpack("<I")
    if version < 2:
        sys.exit(f"GGUF version {version} not supported")
    n_tensors = src.unpack("<Q")
    n_kv = src.unpack("<Q")
    meta = {}
    for _ in range(n_kv):
        key = src.string()
        vtype = src.unpack("<I")
        meta[key] = read_value(src, vtype)
    tensors = []
    for _ in range(n_tensors):
        name = src.string()
        n_dims = src.unpack("<I")
        dims = [src.unpack("<Q") for _ in range(n_dims)]
        ttype = src.unpack("<I")
        rel = src.unpack("<Q")
        tensors.append({"name": name, "dims": dims, "type": ttype, "rel": rel})
    align = int(meta.get("general.alignment", 32))
    data_start = (src.pos + align - 1) // align * align
    for t in tensors:
        t["offset"] = data_start + t["rel"]
        t["length"] = tensor_bytes(t["dims"], t["type"])
    return version, meta, tensors, data_start


def build_maps(model, tensors, file_size):
    """Returns tensor rows, expert rows and a list of problems found."""
    problems = []
    trows, erows = [], []
    by_offset = sorted(tensors, key=lambda t: t["offset"])
    for i, t in enumerate(by_offset):
        nxt = by_offset[i + 1]["offset"] if i + 1 < len(by_offset) else file_size
        if t["length"] is None:
            problems.append(f"{t['name']}: unknown type {t['type']}")
        elif nxt is not None and t["offset"] + t["length"] > nxt:
            problems.append(f"{t['name']}: overlaps the next tensor")
        m = LAYER_RE.match(t["name"])
        trows.append({
            "model": model,
            "tensor": t["name"],
            "layer": m.group(1) if m else "",
            "file_offset": t["offset"],
            "length": t["length"] if t["length"] is not None else "",
            "dtype": GGML_TYPES.get(t["type"], (str(t["type"]),))[0],
            "shape": " ".join(str(d) for d in t["dims"]),
        })
        e = EXPERT_RE.match(t["name"])
        if not e or t["length"] is None:
            continue
        layer, part = int(e.group(1)), e.group(2)
        if len(t["dims"]) != 3:
            problems.append(f"{t['name']}: expected 3 dims, got {t['dims']}")
            continue
        n_expert = t["dims"][2]
        # experts are the outer dim, so expert e is one contiguous slice
        slice_len = tensor_bytes(t["dims"][:2], t["type"])
        if slice_len * n_expert != t["length"]:
            problems.append(f"{t['name']}: slices do not add up to the tensor size")
        for x in range(n_expert):
            erows.append({
                "model": model, "layer": layer, "expert_id": x,
                "file_offset": t["offset"] + x * slice_len,
                "length": slice_len, "tensor": part,
            })
    return trows, erows, problems


def write_csv(path, rows, cols):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def mib(n):
    return n / (1 << 20)


def summary(model, version, meta, tensors, trows, erows, data_start, file_size, fetched):
    arch = meta.get("general.architecture", "?")
    lines = [f"model: {model}", f"gguf version: {version}", f"architecture: {arch}"]
    for k in ("block_count", "expert_count", "expert_used_count", "embedding_length",
              "feed_forward_length", "expert_feed_forward_length"):
        v = meta.get(f"{arch}.{k}")
        if v is not None:
            lines.append(f"{k}: {v}")
    lines.append(f"tensors: {len(tensors)}")
    lines.append(f"data starts at byte: {data_start}")
    if file_size:
        lines.append(f"file size: {file_size} bytes ({mib(file_size):,.1f} MiB)")
    lines.append(f"header bytes fetched: {fetched} ({mib(fetched):.1f} MiB)")
    total = sum(r["length"] for r in trows if r["length"] != "")
    lines.append(f"tensor data: {mib(total):,.1f} MiB")
    if erows:
        exp_total = sum(r["length"] for r in erows)
        per_layer = {}
        for r in erows:
            per_layer.setdefault(r["layer"], {}).setdefault(r["expert_id"], 0)
            per_layer[r["layer"]][r["expert_id"]] += r["length"]
        sizes = sorted({v for d in per_layer.values() for v in d.values()})
        parts = sorted({r["tensor"] for r in erows})
        lines.append(f"expert tensors per layer: {' '.join(parts)}")
        lines.append(f"expert data: {mib(exp_total):,.1f} MiB ({100 * exp_total / total:.1f}% of tensor data)")
        lines.append("one expert, all parts, MiB: " + " ".join(f"{mib(s):.3f}" for s in sizes))
        types = {}
        for r in trows:
            if EXPERT_RE.match(r["tensor"]):
                types.setdefault(EXPERT_RE.match(r["tensor"]).group(2), set()).add(r["dtype"])
        lines.append("expert dtypes: " + " ".join(f"{p}={'/'.join(sorted(v))}" for p, v in sorted(types.items())))
        # order of tensors inside one layer, by offset
        l0 = min(per_layer)
        order = [r["tensor"].split(".", 2)[2] for r in sorted(trows, key=lambda r: r["file_offset"])
                 if r["layer"] == str(l0)]
        lines.append(f"tensor order in layer {l0}: {' '.join(order)}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True, help="short model name used in the output file names")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--file")
    g.add_argument("--url")
    ap.add_argument("--out", default="experiments/page-traces/results/maps")
    a = ap.parse_args()

    src = Source(path=a.file, url=a.url)
    version, meta, tensors, data_start = read_header(src)
    model = os.path.basename(a.file or a.url.split("?")[0])
    trows, erows, problems = build_maps(model, tensors, src.size)

    write_csv(os.path.join(a.out, f"tensor_map_{a.name}.csv"), trows,
              ["model", "tensor", "layer", "file_offset", "length", "dtype", "shape"])
    if erows:
        write_csv(os.path.join(a.out, f"expert_map_{a.name}.csv"), erows,
                  ["model", "layer", "expert_id", "file_offset", "length", "tensor"])

    text = summary(model, version, meta, tensors, trows, erows, data_start, src.size, src.fetched)
    text += "\nproblems: " + ("none" if not problems else "\n  " + "\n  ".join(problems))
    with open(os.path.join(a.out, f"gguf_summary_{a.name}.txt"), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(text)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
