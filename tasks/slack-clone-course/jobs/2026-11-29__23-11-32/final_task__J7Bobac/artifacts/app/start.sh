#!/bin/sh
set -eu
redis-server --daemonize yes --bind 127.0.0.1 --port 6379 >/tmp/huddle-redis.log 2>&1 || true
[ -f /app/state.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"members":{},"reactions":{},"pins":{},"read_states":{},"next":1}' > /app/state.json
p0= p1= p2=
trap 'kill ${p0:-} ${p1:-} ${p2:-} ${pi:-} 2>/dev/null || true' INT TERM EXIT
start0(){ PORT=8000 NODE_ID=0 python3 -u /app/app.py & p0=$!; }
start1(){ PORT=8001 NODE_ID=1 python3 -u /app/app.py & p1=$!; }
start2(){ PORT=8002 NODE_ID=2 python3 -u /app/app.py & p2=$!; }
PORT=6667 python3 -u /app/irc.py & pi=$!
start0; start1; start2
while :; do
  kill -0 "$p0" 2>/dev/null || start0
  kill -0 "$p1" 2>/dev/null || start1
  kill -0 "$p2" 2>/dev/null || start2
  sleep 1
done
