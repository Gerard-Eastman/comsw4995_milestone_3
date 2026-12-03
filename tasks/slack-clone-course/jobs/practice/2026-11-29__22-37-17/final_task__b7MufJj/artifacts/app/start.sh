#!/bin/sh
set -u
if command -v redis-server >/dev/null 2>&1; then redis-server --bind 127.0.0.1 --port 6379 --daemonize yes >/dev/null 2>&1 || true; fi
run_node() {
  port="$1"; node="$2"
  while :; do PORT="$port" NODE_ID="$node" python3 /app/server.py; sleep 1; done
}
run_node 8000 0 & run_node 8001 1 & run_node 8002 2 & wait
