#!/usr/bin/env bash
# setup_pi.sh - run ONCE on the Raspberry Pi 4, as the normal user, from the unpacked bundle folder.
# Asks for sudo. Installs the build tools, enables the memory cgroup, lets user scopes use it,
# raises the memlock limit, builds the same patched llama.cpp as the laptop, builds disk_bench.
# Reboot afterwards (the kernel command line changes), then run ./run_pi.sh check.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="${WORK:-$HOME/pinwheel}"
mkdir -p "$WORK"

echo "== packages"
sudo apt-get update
sudo apt-get install -y build-essential cmake git python3 util-linux util-linux-extra time psmisc libssl-dev

echo "== memory cgroup on the kernel command line"
CMD=/boot/firmware/cmdline.txt
[ -f "$CMD" ] || CMD=/boot/cmdline.txt
if ! grep -q 'cgroup_enable=memory' "$CMD"; then
  sudo cp "$CMD" "$CMD.before-pinwheel"
  sudo sed -i '1 s/$/ cgroup_enable=memory cgroup_memory=1/' "$CMD"
  echo "   added to $CMD (backup $CMD.before-pinwheel)"
else
  echo "   already there"
fi

echo "== let user scopes (systemd-run --user --scope) use the memory controller"
sudo mkdir -p /etc/systemd/system/user@.service.d
printf '[Service]\nDelegate=cpu cpuset io memory pids\n' | sudo tee /etc/systemd/system/user@.service.d/delegate.conf > /dev/null

echo "== keep this user's systemd running after ssh logs out (the capped runs need it)"
sudo loginctl enable-linger "$USER"

echo "== memlock unlimited for $USER (the lock arm mlocks up to about 1.3 GB)"
echo "$USER - memlock unlimited" | sudo tee /etc/security/limits.d/90-pinwheel.conf > /dev/null

echo "== llama.cpp at the laptop's commit, with the same patch"
COMMIT="$(cat "$here/llama-pinwheel.commit")"
if [ ! -d "$WORK/llama.cpp/.git" ]; then # only the one commit (a full clone is large and failed once on a flaky link)
  mkdir -p "$WORK/llama.cpp" && git -C "$WORK/llama.cpp" init -q
  git -C "$WORK/llama.cpp" remote add origin https://github.com/ggml-org/llama.cpp
fi
cd "$WORK/llama.cpp"
for i in 1 2 3; do git fetch --quiet --depth 1 origin "$COMMIT" && break; sleep 5; done
git checkout --quiet --force "$COMMIT"
git reset --quiet --hard "$COMMIT"
git apply "$here/llama-pinwheel.patch"
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_SERVER=OFF > /dev/null
cmake --build build --target llama-completion -j 4
./build/bin/llama-completion --help 2>&1 | grep -c -- '--pin-list' > /dev/null || { echo "build has no --pin-list: patch not applied"; exit 1; }

echo "== disk_bench"
gcc -O2 -pthread -o "$WORK/disk_bench" "$here/disk_bench.c"

cat << EOF

Done. Now:
  sudo reboot
then, after the reboot, from $here:
  ./run_pi.sh check
EOF
