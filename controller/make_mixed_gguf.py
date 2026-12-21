#!/usr/bin/env python3
"""
make_mixed_gguf.py - pinwheel-llm builds one GGUF file with two
quantization levels. Tensors within --keep-mib of --pin-list (the set
the pin patch would lock, always resident regardless of cap) are
copied from --high (full quality), everything else from --low (a
smaller, lower-precision requantize of the same model). The overflow
tensors are the ones that get re-read from disk every token once the
cap is tighter than the model, so shrinking THOSE specifically cuts
real per-token disk traffic without touching the always-resident set's
own quality at all.

Produces a normal GGUF file: llama.cpp loads mixed per-tensor
quantization the same way it already loads a plain Q4_K_M file (every
tensor already carries its own type, K-quants already mix types across
tensors internally), no code changes needed to read it.

Needs llama.cpp's own gguf-py, vendored in the pinned checkout, not a
new dependency of this project: pass its path with --gguf-py, or set
LLAMA_CPP_DIR and it is found at $LLAMA_CPP_DIR/gguf-py.
"""
import argparse
import os
import sys


def load_kept_set(pin_list_path, keep_mib):
    """Same accumulation rule as the static half of controller/pin-mlock.patch:
    walk the list in order, add whole tensors while the running total is
    under budget, stop. No partial tensors, same boundary a real --pin-mib
    run would actually lock."""
    budget_bytes = keep_mib * 1024.0 * 1024.0
    pinned_bytes = 0.0
    kept = set()
    with open(pin_list_path) as f:
        next(f)  # header
        for line in f:
            if pinned_bytes >= budget_bytes:
                break
            name, _offset, length, _cum_mib = line.strip().split(",")
            kept.add(name)
            pinned_bytes += float(length)
    return kept, pinned_bytes


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--high", required=True, help="full-quality GGUF, source for the always-resident set")
    ap.add_argument("--low", required=True, help="lower-quality GGUF (same model, requantized smaller)")
    ap.add_argument("--pin-list", required=True, help="ordered pin list from make_pin_list.py")
    ap.add_argument("--keep-mib", type=float, required=True, help="how much of --pin-list to keep at high quality")
    ap.add_argument("--out", required=True, help="output mixed GGUF path")
    ap.add_argument("--tensor-map-out", default=None,
                    help="also write a tensor_map CSV (analysis/gguf_map.py's format) for the "
                         "new file's real layout, for make_pin_list.py: the mixed file's byte "
                         "offsets are not the same as --high's, a pin list built from --high "
                         "would lock the wrong ranges")
    ap.add_argument("--gguf-py", default=None, help="path to llama.cpp's gguf-py directory")
    args = ap.parse_args()

    gguf_py_dir = args.gguf_py
    if gguf_py_dir is None:
        llama_cpp_dir = os.environ.get("LLAMA_CPP_DIR")
        if llama_cpp_dir:
            gguf_py_dir = os.path.join(llama_cpp_dir, "gguf-py")
    if gguf_py_dir:
        sys.path.insert(0, gguf_py_dir)
    import gguf  # noqa: E402

    kept, pinned_bytes = load_kept_set(args.pin_list, args.keep_mib)
    print(f"keeping {len(kept)} tensors at full quality ({pinned_bytes / 1048576.0:.1f} MiB requested {args.keep_mib:.1f})",
          file=sys.stderr)

    high = gguf.GGUFReader(args.high)
    low = gguf.GGUFReader(args.low)
    low_by_name = {t.name: t for t in low.tensors}

    arch = high.fields["general.architecture"].contents()
    writer = gguf.GGUFWriter(args.out, arch)

    skip_keys = {"GGUF.version", "GGUF.tensor_count", "GGUF.kv_count", "general.architecture"}
    for name, field in high.fields.items():
        if name in skip_keys:
            continue
        vtype = field.types[0]
        sub_type = field.types[1] if len(field.types) > 1 else None
        writer.add_key_value(name, field.contents(), vtype, sub_type)

    n_kept, n_overflow = 0, 0
    kept_bytes, overflow_high_bytes, overflow_low_bytes = 0, 0, 0
    for t in high.tensors:
        if t.name in kept:
            # raw_shape must be the raw data's own byte-level shape (how gguf-py's own
            # gguf_editor_gui.py and gguf_new_metadata.py pass it through), not the tensor's
            # logical dimensions, or quant_shape_from_byte_shape rejects it as inconsistent
            # with the quantization block size.
            writer.add_tensor(t.name, t.data, raw_shape=t.data.shape, raw_dtype=t.tensor_type)
            n_kept += 1
            kept_bytes += t.n_bytes
        else:
            lt = low_by_name.get(t.name)
            if lt is None:
                raise SystemExit(f"tensor {t.name!r} is in --high but not in --low, are these the same model?")
            writer.add_tensor(lt.name, lt.data, raw_shape=lt.data.shape, raw_dtype=lt.tensor_type)
            n_overflow += 1
            overflow_high_bytes += t.n_bytes
            overflow_low_bytes += lt.n_bytes

    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file(progress=True)
    writer.close()

    print(f"wrote {args.out}", file=sys.stderr)
    print(f"  {n_kept} tensors at full quality: {kept_bytes / 1048576.0:.1f} MiB", file=sys.stderr)
    print(f"  {n_overflow} tensors reduced: {overflow_high_bytes / 1048576.0:.1f} -> "
          f"{overflow_low_bytes / 1048576.0:.1f} MiB", file=sys.stderr)
    print(f"  total: {(kept_bytes + overflow_high_bytes) / 1048576.0:.1f} -> "
          f"{(kept_bytes + overflow_low_bytes) / 1048576.0:.1f} MiB", file=sys.stderr)

    if args.tensor_map_out:
        import re
        layer_re = re.compile(r"^blk\.(\d+)\.")
        written = gguf.GGUFReader(args.out)
        model_name = os.path.basename(args.out)
        with open(args.tensor_map_out, "w", newline="", encoding="utf-8") as f:
            import csv
            w = csv.writer(f)
            w.writerow(["model", "tensor", "layer", "file_offset", "length", "dtype", "shape"])
            for t in written.tensors:
                m = layer_re.match(t.name)
                layer = m.group(1) if m else ""
                dtype = t.tensor_type.name if hasattr(t.tensor_type, "name") else str(t.tensor_type)
                shape = " ".join(str(d) for d in t.shape.tolist())  # cosmetic only, not read by make_pin_list.py
                w.writerow([model_name, t.name, layer, t.data_offset, t.n_bytes, dtype, shape])
        print(f"wrote {args.tensor_map_out}: {len(written.tensors)} tensors, real layout of {args.out}",
              file=sys.stderr)


if __name__ == "__main__":
    main()
