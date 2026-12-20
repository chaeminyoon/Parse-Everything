#!/bin/bash
# Run with bash scripts/mac-vision.sh [image.png] from a checkout.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "$(uname -s)" != Darwin ]]; then
  echo 'Run this setup on macOS.' >&2
  exit 1
fi
if [[ -x /opt/homebrew/bin/brew ]]; then
  export PATH="/opt/homebrew/bin:$PATH"
fi
for tool in uv ollama; do
  if ! command -v "$tool" >/dev/null; then
    if ! command -v brew >/dev/null; then
      echo "Install Homebrew from https://brew.sh or install $tool first." >&2
      exit 1
    fi
    brew install "$tool"
  fi
done

export OLLAMA_HOST=127.0.0.1:11434
export NO_PROXY=localhost,127.0.0.1
export no_proxy="$NO_PROXY"
export LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
unset OPENAI_API_KEY
model=qwen3-vl:4b-instruct
ready() { curl --noproxy '*' -fsS --max-time 2 http://127.0.0.1:11434/api/version >/dev/null 2>&1; }
if ! ready; then
  log=$(mktemp -t parse-everything)
  OLLAMA_NUM_PARALLEL=1 ollama serve >"$log" 2>&1 &
  pid=$!
  trap 'kill "$pid" 2>/dev/null || true' EXIT
  for ((i=0;i<30;i++)); do
    if ready; then break; fi
    sleep 1
  done
  if ! ready; then
    echo "Ollama startup failed. See $log" >&2
    exit 1
  fi
fi
if ! ollama show "$model" >/dev/null 2>&1; then ollama pull "$model"; fi
PYTHONPATH="$PWD/src" uv run --python 3.12 python scripts/local_vision.py "$model" "$@"
