#!/usr/bin/env bash

set -euo pipefail

IMAGE="${SCHWAB_MCP_IMAGE:-ghcr.io/dhirup/schwab-mcp:latest}"
CONTAINER_NAME="${SCHWAB_MCP_CONTAINER_NAME:-schwab-mcp-control-panel}"
UI_PORT="${SCHWAB_MCP_UI_PORT:-8888}"
MCP_PORT="${SCHWAB_MCP_SERVER_PORT:-8000}"
CALLBACK_PORT="${SCHWAB_MCP_CALLBACK_PORT:-8443}"
CALLBACK_URL="${SCHWAB_CALLBACK_URL:-https://127.0.0.1:${CALLBACK_PORT}/callback}"
DATA_DIR="${SCHWAB_MCP_DATA_DIR:-$HOME/Library/Application Support/schwab-mcp}"

if command -v docker >/dev/null 2>&1; then
    runtime=docker
elif command -v podman >/dev/null 2>&1; then
    runtime=podman
else
    echo "Docker or Podman is required." >&2
    exit 1
fi

if $runtime container inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
    echo "Container '$CONTAINER_NAME' already exists. Stop it first with: $runtime stop $CONTAINER_NAME" >&2
    exit 1
fi

mkdir -p "$DATA_DIR"
chmod 700 "$DATA_DIR"

"$runtime" pull "$IMAGE"

run_args=(
    run --rm -it
    --name "$CONTAINER_NAME"
    -p "127.0.0.1:${UI_PORT}:8888"
    -p "127.0.0.1:${MCP_PORT}:8000"
    -p "127.0.0.1:${CALLBACK_PORT}:8443"
    -e "SCHWAB_CALLBACK_URL=${CALLBACK_URL}"
    -v "${DATA_DIR}:/root/.local/share/schwab-mcp"
)

if [[ -n "${SCHWAB_CLIENT_ID:-}" ]]; then
    run_args+=(-e "SCHWAB_CLIENT_ID=${SCHWAB_CLIENT_ID}")
fi
if [[ -n "${SCHWAB_CLIENT_SECRET:-}" ]]; then
    run_args+=(-e "SCHWAB_CLIENT_SECRET=${SCHWAB_CLIENT_SECRET}")
fi
if [[ -n "${SCHWAB_MCP_AUTH_TOKEN:-}" ]]; then
    run_args+=(-e "SCHWAB_MCP_AUTH_TOKEN=${SCHWAB_MCP_AUTH_TOKEN}")
fi
if [[ -n "${SCHWAB_MCP_AUTO_STOP_TIME:-}" ]]; then
    run_args+=(-e "SCHWAB_MCP_AUTO_STOP_TIME=${SCHWAB_MCP_AUTO_STOP_TIME}")
fi
if [[ -n "${SCHWAB_MCP_AUTO_STOP_TIMEZONE:-}" ]]; then
    run_args+=(-e "SCHWAB_MCP_AUTO_STOP_TIMEZONE=${SCHWAB_MCP_AUTO_STOP_TIMEZONE}")
fi

echo "Starting Schwab MCP control panel at http://localhost:${UI_PORT}"
echo "OAuth callback URL: ${CALLBACK_URL}"
echo "Persistent data directory: ${DATA_DIR}"

exec "$runtime" "${run_args[@]}" "$IMAGE"
