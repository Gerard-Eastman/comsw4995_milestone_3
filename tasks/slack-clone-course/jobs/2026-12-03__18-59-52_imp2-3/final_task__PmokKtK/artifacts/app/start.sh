#!/bin/sh
set -eu
mkdir -p /app
run_http() {
  i="$1"
  while :; do
    PORT=$((8000+i)) NODE_ID="$i" python3 /app/server.py >"/app/node$i.log" 2>&1 || true
    sleep 1
  done
}
run_irc() {
  while :; do
    IRC=1 python3 /app/server.py >/app/irc.log 2>&1 || true
    sleep 1
  done
}
run_irc & irc_supervisor=$!
run_http 0 & node0_supervisor=$!
run_http 1 & node1_supervisor=$!
run_http 2 & node2_supervisor=$!
cleanup() {
  kill "$irc_supervisor" "$node0_supervisor" "$node1_supervisor" "$node2_supervisor" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup TERM INT EXIT
wait
