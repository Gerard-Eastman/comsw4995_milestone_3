#!/bin/sh
set -eu
mkdir -p /app/data
if command -v redis-server >/dev/null 2>&1; then redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 || true; fi
p0= p1= p2=
trap 'kill "$p0" "$p1" "$p2" 2>/dev/null || true' INT TERM EXIT
start(){ PORT="$1" NODE_ID="$2" python3 /app/server.py >/tmp/huddle-"$2".log 2>&1 & echo $!; }
p0=$(start 8000 0); p1=$(start 8001 1); p2=$(start 8002 2)
while :; do
 kill -0 "$p0" 2>/dev/null || p0=$(start 8000 0)
 kill -0 "$p1" 2>/dev/null || p1=$(start 8001 1)
 kill -0 "$p2" 2>/dev/null || p2=$(start 8002 2)
 if command -v redis-cli >/dev/null 2>&1; then
  redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1 || redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 || true
 fi
 sleep 1
done
