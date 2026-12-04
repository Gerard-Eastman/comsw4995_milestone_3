#!/bin/sh
set -u
mkdir -p /app
run_node() {
  p="$1"
  while :; do
    PORT="$p" python3 /app/app.py &
    pid=$!
    echo "$pid" > "/app/node_$p.pid"
    wait "$pid"
    sleep 1
  done
}
run_node 8000 &
run_node 8001 &
run_node 8002 &
wait
