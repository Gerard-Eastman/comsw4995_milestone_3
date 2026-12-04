#!/bin/sh
set -eu
REDIS_PID=
APP_PID=
cleanup() {
  [ -n "${APP_PID:-}" ] && kill "$APP_PID" 2>/dev/null || true
  [ -n "${REDIS_PID:-}" ] && kill "$REDIS_PID" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT
start_redis() {
  if ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
    redis-server --bind 127.0.0.1 --port 6379 --save "" --appendonly no >/tmp/huddle-redis.log 2>&1 &
    REDIS_PID=$!
  fi
}
start_redis
python3 /app/app.py &
APP_PID=$!
while kill -0 "$APP_PID" 2>/dev/null; do
  if ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
    start_redis
  fi
  sleep 1
done
wait "$APP_PID"
