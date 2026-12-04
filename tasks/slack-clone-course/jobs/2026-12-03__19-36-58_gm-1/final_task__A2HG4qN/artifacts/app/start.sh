#!/bin/sh
set -eu
mkdir -p /app/data
cd /app
python3 -c 'import server'
port_up() { ss -ltn 2>/dev/null | awk '{print $4}' | grep -q ":$1$"; }
start_http() {
  p="$1"
  if port_up "$p"; then return; fi
  PORT="$p" python3 /app/server.py >/tmp/huddle-"$p".log 2>&1 &
  echo $! >/tmp/huddle-"$p".pid
}
start_irc() {
  if port_up 6667; then return; fi
  python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 &
  echo $! >/tmp/huddle-irc.pid
}
start_redis() {
  if command -v redis-server >/dev/null 2>&1 && ! port_up 6379; then
    redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 &
    echo $! >/tmp/huddle-redis.pid
  fi
}
start_http 8000; sleep 1; start_http 8001; sleep 1; start_http 8002; sleep 1; start_irc; start_redis
while :; do
  start_http 8000; start_http 8001; start_http 8002; start_irc; start_redis
  sleep 1
done
