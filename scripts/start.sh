#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -f .env ]]; then cp .env.example .env; fi

env_value() { sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" .env | head -n1; }

model="$(env_value OLLAMA_MODEL)"; model="${model:-qwen2.5:3b}"
profiles="${COMPOSE_PROFILES:-$(env_value COMPOSE_PROFILES)}"
profiles="$(printf '%s' "$profiles" | tr ',' '\n' | sed '/^[[:space:]]*$/d;/^bundled-ollama$/d' | paste -sd, -)"

# Default backend: llama.cpp. Ollama only when .env says LLM_BACKEND=ollama.
backend="$(env_value LLM_BACKEND)"; backend="${backend:-llamacpp}"; export LLM_BACKEND="$backend"
if [[ "$backend" == "llamacpp" ]]; then
  curl -fsS -m 3 http://127.0.0.1:8081/status 2>/dev/null | grep -q '"upstream_ok":true' || bash scripts/llm-server.sh
  [[ -n "$(env_value LLAMACPP_URL)" ]] || export LLAMACPP_URL="http://host.docker.internal:8081"
fi

# Use the Ollama already on this computer when one answers; start the bundled container only when none does.
if [[ "$backend" == "llamacpp" ]]; then
  host_ollama=2
  echo "Using llama.cpp; no Ollama is started (set LLM_BACKEND=ollama in .env to use Ollama)."
elif curl -fsS -m 3 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  host_ollama=1
  echo "Ollama is running on this computer; the containers will use it (no bundled Ollama container)."
  [[ -n "$(env_value CONTAINER_OLLAMA_URL)" ]] || export CONTAINER_OLLAMA_URL="http://host.docker.internal:11434"
else
  host_ollama=0
  echo "No Ollama found on this computer; starting the bundled Ollama container."
  profiles="${profiles:+$profiles,}bundled-ollama"
  [[ -n "$(env_value CONTAINER_OLLAMA_URL)" ]] || export CONTAINER_OLLAMA_URL="http://ollama:11434"
fi
export COMPOSE_PROFILES="$profiles"

docker compose up --build -d
if [[ "$host_ollama" == 2 ]]; then
  :
elif [[ "$host_ollama" == 1 ]]; then
  if command -v ollama >/dev/null 2>&1; then ollama pull "$model"; else echo "Make sure the model $model is pulled in your Ollama."; fi
else
  docker compose exec ollama sh -lc 'ollama pull "$OLLAMA_MODEL"'
fi
echo "Agentoodle is ready: http://localhost:8001"
