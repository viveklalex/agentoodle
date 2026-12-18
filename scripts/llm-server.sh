#!/usr/bin/env bash
# Linux/macOS: start llama-server (shared model, parallel slots) + the priority-queue gateway on :18081.
# Needs llama-server (brew install llama.cpp, or a release from github.com/ggml-org/llama.cpp) and a GGUF model.
# .env: LLAMA_SERVER_EXE (default: llama-server on PATH), LLAMACPP_MODEL_PATH, LLAMACPP_MODEL_URL, LLAMACPP_HOME.
set -euo pipefail
cd "$(dirname "$0")/.."
env_value() { [[ -f .env ]] && sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" .env | head -n1 || true; }
set_env() { if grep -q "^$1=" .env 2>/dev/null; then sed -i.bak "s#^$1=.*#$1=$2#" .env && rm -f .env.bak; else printf '\n%s=%s\n' "$1" "$2" >> .env; fi; }
slots="${SLOTS:-4}"; ngl="${GPU_LAYERS:-8}"; ctx_per_slot="${CTX_PER_SLOT:-4096}"
server="$(env_value LLAMA_SERVER_EXE)"; server="${server:-$(command -v llama-server || true)}"
[[ -x "$server" ]] || { echo "llama-server not found: install llama.cpp (e.g. 'brew install llama.cpp') or set LLAMA_SERVER_EXE in .env"; exit 1; }
model="$(env_value LLAMACPP_MODEL_PATH)"
if [[ -z "$model" || ! -f "$model" ]]; then
  home="$(env_value LLAMACPP_HOME)"; home="${home:-$HOME/llm}"; mkdir -p "$home/models"
  url="$(env_value LLAMACPP_MODEL_URL)"; url="${url:-https://huggingface.co/Qwen/Qwen3-8B-GGUF/resolve/main/Qwen3-8B-Q4_K_M.gguf}"
  model="$home/models/$(basename "$url")"
  [[ -f "$model" ]] || { echo "Downloading the model (several GB): $url"; curl -fL -o "$model.part" "$url" && mv "$model.part" "$model"; }
  set_env LLAMACPP_MODEL_PATH "$model"
fi
mkdir -p data/logs
key="$(env_value INFER_API_KEY)"
if [[ -z "$key" ]]; then key="$(head -c 30 /dev/urandom | od -An -tx1 | tr -d ' \n')"; set_env INFER_API_KEY "$key"; echo "Generated INFER_API_KEY in .env"; fi
h="$("$server" --help 2>&1)"; extra=(); grep -q -- --no-kv-offload <<<"$h" && extra+=(--no-kv-offload); grep -q -- --kv-unified <<<"$h" && extra+=(--kv-unified); grep -q -- --cache-type-k <<<"$h" && extra+=(-ctk q8_0 -ctv q8_0 -fa on)
nohup "$server" -m "$model" -ngl "$ngl" -np "$slots" -c $((slots * ctx_per_slot)) -b 512 -ub 128 \
  --host 127.0.0.1 --port 18080 --jinja --metrics "${extra[@]}" > data/logs/llama-server.log 2>&1 &
PYTHONPATH=src LLAMA_SERVER_URL=http://127.0.0.1:18080 INFER_MAX_ACTIVE="$slots" INFER_HOST=0.0.0.0 \
  INFER_API_KEY="$key" nohup python3 -m agentoodle.inference.gateway > data/logs/llm-gateway.log 2>&1 &
for _ in $(seq 1 90); do curl -fsS -m 3 http://127.0.0.1:18081/status 2>/dev/null | grep -q '"upstream_ok":true' && break; sleep 2; done
curl -fsS http://127.0.0.1:18081/status || true
