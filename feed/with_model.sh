#!/usr/bin/env bash
set -euo pipefail
work="$(mktemp -d)"
curl --fail --silent --show-error --retry 3 --max-time 180 -L \
  https://github.com/ggml-org/llama.cpp/releases/download/b8500/llama-b8500-bin-ubuntu-x64.tar.gz \
  -o "$work/runner.tar.gz"
echo "f143ec751cc9cb5b2276305dd7264d02d95cb8f825e1b914a18d8cc08f1a0039  $work/runner.tar.gz" | sha256sum -c -
curl --fail --silent --show-error --retry 3 --max-time 300 -L \
  https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/a06e946bb6b655725eafa393f4a9745d460374c9/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
  -o "$work/model.gguf"
echo "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597  $work/model.gguf" | sha256sum -c -
tar -xzf "$work/runner.tar.gz" -C "$work"
server="$(find "$work" -type f -name llama-server -print -quit)"
if [ -z "$server" ]; then echo 'llama-server missing'; exit 1; fi
LD_LIBRARY_PATH="$(dirname "$server")" "$server" --host 127.0.0.1 --port 8091 \
  -m "$work/model.gguf" -c 6144 -t "$(nproc)" -np 1 > "$work/llama.log" 2>&1 &
trap 'kill "$!" 2>/dev/null || true' EXIT
"$@"
