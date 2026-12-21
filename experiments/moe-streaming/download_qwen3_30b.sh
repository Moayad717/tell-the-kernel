#!/usr/bin/env bash
# download_qwen3_30b.sh - fetch the second MoE model (Qwen3-30B-A3B-Instruct-2507, Q4_K_M, 18.6 GB)
# and check it. Run it on a fast network (about 1.5 days at home, minutes at the university).
#
#   ./download_qwen3_30b.sh          download (resumes if stopped), then check size and SHA-256
#
# Safe to stop with Ctrl-C and run again: curl continues where it stopped.
set -euo pipefail

URL="https://huggingface.co/bartowski/Qwen_Qwen3-30B-A3B-Instruct-2507-GGUF/resolve/main/Qwen_Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf"
DEST="$HOME/models/Qwen_Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf"
SIZE=18632183808
SHA=382b4f5a164d200f93790ee0e339fae12852896d23485cfb203ce868fea33a95

mkdir -p "$(dirname "$DEST")"
have=$(stat -c %s "$DEST.part" 2> /dev/null || echo 0)
[ -f "$DEST" ] && have=$SIZE
echo "have $((have / 1048576)) of $((SIZE / 1048576)) MiB"

if [ ! -f "$DEST" ]; then
  free=$(df --output=avail -B1 "$(dirname "$DEST")" | tail -1)
  [ "$free" -gt $((SIZE - have + 1073741824)) ] || { echo "not enough free disk space"; exit 1; }
  for try in 1 2 3 4 5 6 7 8 9 10; do
    curl -L --fail -C - --retry 5 --retry-delay 5 -o "$DEST.part" "$URL" && break
    echo "download stopped (try $try), resuming in 10 s"
    sleep 10
  done
  [ "$(stat -c %s "$DEST.part")" = "$SIZE" ] || { echo "size is wrong: run the script again to resume"; exit 1; }
  mv "$DEST.part" "$DEST"
fi

echo "checking SHA-256 (about a minute)"
got=$(sha256sum "$DEST" | cut -d' ' -f1)
if [ "$got" = "$SHA" ]; then
  echo "OK: $DEST"
  grep -q '^MODEL_qwen3_30b=' "$(dirname "$0")/../../shared/model_paths.env" \
    || echo "MODEL_qwen3_30b=$DEST" >> "$(dirname "$0")/../../shared/model_paths.env"
  echo "Next: ./setup_qwen3_30b.sh (maps and lock list), then the runs in plan_qwen3_30b.md."
else
  echo "SHA-256 does not match (got $got). Delete $DEST and run again."
  exit 1
fi
