#!/bin/sh
set -eu
REDIS_PID=/tmp/huddle-redis.pid
start_redis() {
  if ! ss -ltn 2>/dev/null | grep -q '127.0.0.1:6379'; then
    redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --pidfile "$REDIS_PID" --save '' --appendonly no >/tmp/huddle-redis.log 2>&1
  fi
}
start_redis
(
  while sleep 1; do
    if ! ss -ltn 2>/dev/null | grep -q '127.0.0.1:6379'; then
      start_redis
    fi
  done
) &
exec python3 /app/app.py
