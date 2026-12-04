#!/bin/sh
set -eu
mkdir -p /app
if ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
  redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --pidfile /tmp/huddle-redis.pid --dir /tmp >/tmp/huddle-redis.log 2>&1
fi
pids=""
start_node() {
  port="$1"
  PORT="$port" python3 /app/server.py >>"/tmp/huddle-$port.log" 2>&1 &
  eval "pid_$port=$!"
}
start_redis() {
  if ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
    redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --pidfile /tmp/huddle-redis.pid --dir /tmp >/tmp/huddle-redis.log 2>&1
  fi
}
start_node 8000
start_node 8001
start_node 8002
trap 'kill "$pid_8000" "$pid_8001" "$pid_8002" 2>/dev/null || true; exit 0' INT TERM EXIT
while :; do
  start_redis
  for port in 8000 8001 8002; do
    eval "pid=\${pid_$port}"
    if ! kill -0 "$pid" 2>/dev/null; then
      start_node "$port"
    fi
  done
  sleep 1
done
