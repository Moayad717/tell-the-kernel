"""Checks for gguf_map.py on a small GGUF file built here, file and URL paths.

Run: python analysis/test_gguf_map.py
"""

import http.server
import os
import struct
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(__file__))
import gguf_map as gm  # noqa: E402

Q4_K = 12
F32 = 0
N_EXPERT, ROWS, BLOCK = 4, 8, 144


def s(text):
    b = text.encode()
    return struct.pack("<Q", len(b)) + b


def build(path):
    """Writes a GGUF v3 file with one dense tensor and three expert tensors."""
    kv = [
        s("general.architecture") + struct.pack("<I", 8) + s("olmoe"),
        s("general.alignment") + struct.pack("<I", 4) + struct.pack("<I", 32),
        s("olmoe.expert_count") + struct.pack("<I", 4) + struct.pack("<I", N_EXPERT),
        # big string array so the URL test needs several chunks
        s("tokenizer.ggml.tokens") + struct.pack("<I", 9) + struct.pack("<I", 8)
        + struct.pack("<Q", 3000) + b"".join(s(f"tok{i}") for i in range(3000)),
    ]
    dense = os.urandom(64 * 4)
    experts = {p: [os.urandom(ROWS * BLOCK) for _ in range(N_EXPERT)] for p in ("gate", "up", "down")}
    tensors = [("token_embd.weight", [64], F32, dense)]
    for p in ("gate", "up", "down"):
        tensors.append((f"blk.0.ffn_{p}_exps.weight", [256, ROWS, N_EXPERT], Q4_K, b"".join(experts[p])))
    info, data, rel = b"", b"", 0
    for name, dims, t, blob in tensors:
        info += s(name) + struct.pack("<I", len(dims)) + b"".join(struct.pack("<Q", d) for d in dims)
        info += struct.pack("<I", t) + struct.pack("<Q", rel)
        pad = (-len(blob)) % 32
        data += blob + b"\0" * pad
        rel += len(blob) + pad
    head = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(kv)) + b"".join(kv) + info
    head += b"\0" * ((-len(head)) % 32)
    with open(path, "wb") as f:
        f.write(head + data)
    return experts


class RangeHandler(http.server.BaseHTTPRequestHandler):
    path_on_disk = None

    def do_GET(self):
        with open(self.path_on_disk, "rb") as f:
            blob = f.read()
        a, b = self.headers["Range"].split("=")[1].split("-")
        a, b = int(a), min(int(b), len(blob) - 1)
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {a}-{b}/{len(blob)}")
        self.end_headers()
        self.wfile.write(blob[a:b + 1])

    def log_message(self, *args):
        pass


def check_maps(src, path, experts):
    _, meta, tensors, _ = gm.read_header(src)
    assert meta["olmoe.expert_count"] == N_EXPERT
    trows, erows, problems = gm.build_maps("test.gguf", tensors, os.path.getsize(path))
    assert problems == [], problems
    assert len(trows) == 4
    assert len(erows) == 3 * N_EXPERT
    with open(path, "rb") as f:
        blob = f.read()
    for r in erows:
        got = blob[r["file_offset"]:r["file_offset"] + r["length"]]
        assert got == experts[r["tensor"]][r["expert_id"]], r


def test_file(path, experts):
    check_maps(gm.Source(path=path), path, experts)
    print("ok  file: every expert slice holds that expert's bytes")


def test_url(path, experts):
    RangeHandler.path_on_disk = path
    srv = http.server.HTTPServer(("127.0.0.1", 0), RangeHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    src = gm.Source(url=f"http://127.0.0.1:{srv.server_port}/m.gguf", chunk=4096)
    check_maps(src, path, experts)
    assert src.size == os.path.getsize(path)
    srv.shutdown()
    print("ok  url: range requests give the same maps")


def test_bad_slices():
    t = {"name": "blk.0.ffn_up_exps.weight", "dims": [256, ROWS, N_EXPERT], "type": Q4_K,
         "offset": 0, "length": ROWS * BLOCK * N_EXPERT + 32}
    _, _, problems = gm.build_maps("x", [t], None)
    assert any("do not add up" in p for p in problems)
    print("ok  wrong tensor size is reported")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "test.gguf")
        ex = build(p)
        test_file(p, ex)
        test_url(p, ex)
    test_bad_slices()
