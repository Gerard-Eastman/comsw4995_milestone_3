#!/bin/sh
set -eu
mkdir -p /app
p0=0
p1=0
p2=0
pir=0
start_node() {
  i="$1"
  port=$((8000+i))
  eval "old=\${p$i:-0}"
  if [ "$old" -gt 0 ] 2>/dev/null && kill -0 "$old" 2>/dev/null; then return; fi
  NODE_ID="$i" PORT="$port" python3 /app/app.py >"/app/node${i}.log" 2>&1 &
  eval "p$i=$!"
}
start_irc() {
  if [ "$pir" -gt 0 ] 2>/dev/null && kill -0 "$pir" 2>/dev/null; then return; fi
  python3 /app/irc.py >/app/irc.log 2>&1 &
  pir=$!
}
start_redis() {
  if command -v redis-server >/dev/null 2>&1 && ! ss -ltn 2>/dev/null | grep -q ':6379 '; then
    redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --save '' --appendonly no >/app/redis.log 2>&1 || true
  fi
}
start_redis
start_node 0
start_node 1
start_node 2
start_irc
cleanup() {
  for p in "$p0" "$p1" "$p2" "$pir"; do
    [ "$p" -gt 0 ] 2>/dev/null && kill "$p" 2>/dev/null || true
  done
}
trap cleanup INT TERM EXIT
while :; do
  start_redis
  start_node 0
  start_node 1
  start_node 2
  start_irc
  sleep 1
done
