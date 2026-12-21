#!/usr/bin/env bash
# make_bundle.sh - on the laptop: pack everything the Pi needs (not the models) into ~/pi-bundle.tar.gz.
#   ./experiments/pi4-evaluation/make_bundle.sh          # quick
#   SHA=1 ./experiments/pi4-evaluation/make_bundle.sh    # also hash the three model files (reads 4.2 GB)
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
out="$HOME/pi-bundle"
rm -rf "$out"
mkdir -p "$out"
cp "$repo"/experiments/pi4-evaluation/{setup_pi.sh,run_pi.sh,predict_pi.py,plan.md,README.md} "$out/"
cp "$repo"/controller/{llama-pinwheel.patch,llama-pinwheel.commit,disk_bench.c} "$out/"
for m in tinyllama qwen3_1_7b qwen3_4b; do cp "$repo/controller/pin_list_${m}_K.csv" "$out/"; done
cp "$repo/experiments/hardware-evaluation/results/models_hardware_summary.csv" "$out/laptop_models_summary.csv"
files=(tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf Qwen3-1.7B-Q4_K_M.gguf Qwen3-4B-Q4_K_M.gguf)
(cd "$HOME/models" && stat -c '%s %n' "${files[@]}") > "$out/models.size"
if [ "${SHA:-0}" = 1 ]; then (cd "$HOME/models" && sha256sum "${files[@]}") > "$out/models.sha256"; fi
chmod +x "$out"/*.sh
tar czf "$HOME/pi-bundle.tar.gz" -C "$HOME" pi-bundle
echo "bundle: $HOME/pi-bundle.tar.gz ($(du -h "$HOME/pi-bundle.tar.gz" | cut -f1))"
cat << EOF

Copy to the Pi (replace USER and HOST, for example pi@pi4.local):
  scp ~/pi-bundle.tar.gz USER@HOST:
  ssh USER@HOST mkdir -p models
  scp $(printf "~/models/%s " "${files[@]}")USER@HOST:models/
EOF
