#!/bin/sh
set -eu
cd /app
if command -v redis-server >/dev/null 2>&1 && ! ss -ltn 2>/dev/null | grep -q ':6379 '; then redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 & echo $! >/app/redis.pid; fi
start_irc() { python3 /app/app.py IRC >/tmp/huddle-irc.log 2>&1 & echo $! >/app/irc.pid; }
start_node() { PORT="$1" python3 /app/app.py >/tmp/huddle-"$1".log 2>&1 & echo $! >/app/node."$1".pid; }
start_irc
start_node 8000
start_node 8001
start_node 8002
trap 'for f in /app/irc.pid /app/node.8000.pid /app/node.8001.pid /app/node.8002.pid; do [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null || true; done; exit 0' INT TERM EXIT
while :; do
  for p in 8000 8001 8002; do
    f=/app/node."$p".pid
    if [ ! -f "$f" ] || ! kill -0 "$(cat "$f")" 2>/dev/null; then start_node "$p"; fi
  done
  if [ ! -f /app/irc.pid ] || ! kill -0 "$(cat /app/irc.pid)" 2>/dev/null; then start_irc; fi
  sleep 1
done
