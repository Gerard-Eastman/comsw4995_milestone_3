#!/bin/sh
set -eu
mkdir -p /app/data
redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 &
redis_pid=$!
python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 &
irc_pid=$!
PORT=8000 python3 /app/server.py >/tmp/huddle-8000.log 2>&1 &
p0=$!
sleep 0.5
PORT=8001 python3 /app/server.py >/tmp/huddle-8001.log 2>&1 &
p1=$!
sleep 0.5
PORT=8002 python3 /app/server.py >/tmp/huddle-8002.log 2>&1 &
p2=$!
cleanup() {
  kill "$redis_pid" "$irc_pid" "$p0" "$p1" "$p2" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT
while :; do
  if ! kill -0 "$redis_pid" 2>/dev/null || ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
    redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 & redis_pid=$!
  fi
  if ! kill -0 "$p0" 2>/dev/null; then PORT=8000 python3 /app/server.py >/tmp/huddle-8000.log 2>&1 & p0=$!; fi
  if ! kill -0 "$p1" 2>/dev/null; then PORT=8001 python3 /app/server.py >/tmp/huddle-8001.log 2>&1 & p1=$!; fi
  if ! kill -0 "$p2" 2>/dev/null; then PORT=8002 python3 /app/server.py >/tmp/huddle-8002.log 2>&1 & p2=$!; fi
  if ! kill -0 "$irc_pid" 2>/dev/null; then python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 & irc_pid=$!; fi
  sleep 1
done
