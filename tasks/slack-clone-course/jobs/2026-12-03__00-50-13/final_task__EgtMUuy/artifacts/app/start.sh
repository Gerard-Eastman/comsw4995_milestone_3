#!/bin/sh
set -eu
REDIS_PID=/tmp/huddle-redis.pid
P0=
P1=
P2=
cleanup() {
  kill "$P0" "$P1" "$P2" 2>/dev/null || true
  [ -f "$REDIS_PID" ] && kill "$(cat "$REDIS_PID")" 2>/dev/null || true
  exit 0
}
trap cleanup TERM INT EXIT
start_redis() {
  if ! ss -ltn 2>/dev/null | grep -q '127.0.0.1:6379'; then
    redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --pidfile "$REDIS_PID" --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 || true
  fi
}
start_redis
while :; do
  start_redis
  if [ -z "$P0" ] || ! kill -0 "$P0" 2>/dev/null; then HUDDLE_PORT=8000 HUDDLE_IRC=1 python3 /app/server.py >/tmp/huddle-8000.log 2>&1 & P0=$!; fi
  if [ -z "$P1" ] || ! kill -0 "$P1" 2>/dev/null; then HUDDLE_PORT=8001 python3 /app/server.py >/tmp/huddle-8001.log 2>&1 & P1=$!; fi
  if [ -z "$P2" ] || ! kill -0 "$P2" 2>/dev/null; then HUDDLE_PORT=8002 python3 /app/server.py >/tmp/huddle-8002.log 2>&1 & P2=$!; fi
  sleep 1
done
