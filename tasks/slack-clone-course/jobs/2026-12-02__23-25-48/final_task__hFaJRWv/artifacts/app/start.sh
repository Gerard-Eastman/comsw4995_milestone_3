#!/bin/sh
set -eu
mkdir -p /app
: > /app/data.lock
[ -f /app/data.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"members":{},"messages":{},"reactions":{},"files":{},"pins":{},"events":{},"next":1}' > /app/data.json
p0= p1= p2= pi= pr=
stop=0
cleanup() {
  stop=1
  for p in "$p0" "$p1" "$p2" "$pi"; do
    [ -n "$p" ] && kill "$p" 2>/dev/null || true
  done
  exit 0
}
trap cleanup EXIT INT TERM
launch_node() {
  n="$1"; port=$((8000+n))
  PORT="$port" NODE_ID="$n" python3 /app/server.py >/tmp/huddle-node-"$n".log 2>&1 &
  eval "p$n=$!"
}
launch_irc() {
  python3 /app/irc.py >/tmp/irc.log 2>&1 &
  pi=$!
}
launch_redis() {
  if command -v redis-server >/dev/null 2>&1 && ! ss -ltn 2>/dev/null | grep -q ':6379 '; then
    redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/tmp/redis.log 2>&1 &
    pr=$!
  fi
}
dead() {
  p="$1"
  if [ -z "$p" ] || ! kill -0 "$p" 2>/dev/null; then return 0; fi
  [ -r "/proc/$p/stat" ] && [ "$(awk '{print $3}' "/proc/$p/stat" 2>/dev/null)" = Z ]
}
launch_node 0
launch_node 1
launch_node 2
launch_irc
launch_redis
while [ "$stop" -eq 0 ]; do
  sleep 1
  dead "$p0" && launch_node 0
  dead "$p1" && launch_node 1
  dead "$p2" && launch_node 2
  dead "$pi" && launch_irc
  if ! ss -ltn 2>/dev/null | grep -q ':6379 '; then
    pr=
    launch_redis
  fi
done
