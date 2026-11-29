#!/usr/bin/env sh
# up.sh — bring the self-hosted ai-2027 stack up/down without leaving the repo.
#
# Usage:
#   ./infra/self-host/up.sh                 # build + start (detached)
#   ./infra/self-host/up.sh --down         # stop and remove containers
#   ./infra/self-host/up.sh --logs         # follow logs
#   ./infra/self-host/up.sh --ollama-pull qwen3.5:0.8b   # pull a local model
#   ./infra/self-host/up.sh --check        # verify docker + compose are available
#   ./infra/self-host/up.sh --help
#
# Fail-closed: any missing prerequisite aborts before touching the stack.

set -eu

COMPOSE_FILE="$(cd "$(dirname "$0")" && pwd)/docker-compose.yml"

usage() { sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; }

require_bin() {
  command -v "$1" >/dev/null 2>&1 || { echo "error: '$1' not found — install Docker first." >&2; exit 1; }
}

check() {
  require_bin docker
  require_bin docker compose || require_bin docker-compose
  echo "docker: $(docker --version 2>/dev/null || echo present)"
  echo "compose file: $COMPOSE_FILE"
}

MODE="up"
MODEL=""

while [ $# -gt 0 ]; do
  case "$1" in
    --down) MODE="down" ;;
    --logs) MODE="logs" ;;
    --check) check; exit 0 ;;
    --ollama-pull) MODE="ollama-pull"; MODEL="${2:-qwen3.5:0.8b}"; shift ;;
    -h | --help) usage; exit 0 ;;
    *) echo "error: unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
  shift
done

require_bin docker
if command -v "docker compose" >/dev/null 2>&1; then DC="docker compose"; else DC="docker-compose"; fi

case "$MODE" in
  up)
    [ -f "$(dirname "$COMPOSE_FILE")/.env" ] || {
      echo "error: no .env found next to the compose file — copy .env.example to .env first." >&2
      exit 1
    }
    echo "[up] building + starting self-host stack..."
    $DC -f "$COMPOSE_FILE" up -d --build
    echo "[up] done. App on http://localhost:${APP_PORT:-7860}; Ollama :11434; MinIO :9000/:9001"
    echo "[up] pull a model with:  $0 --ollama-pull qwen3.5:0.8b"
    ;;
  down)
    echo "[down] stopping stack..."
    $DC -f "$COMPOSE_FILE" down
    ;;
  logs)
    $DC -f "$COMPOSE_FILE" logs -f
    ;;
  ollama-pull)
    echo "[ollama] pulling $MODEL into the ollama volume..."
    $DC -f "$COMPOSE_FILE" exec ollama ollama pull "$MODEL"
    ;;
esac
