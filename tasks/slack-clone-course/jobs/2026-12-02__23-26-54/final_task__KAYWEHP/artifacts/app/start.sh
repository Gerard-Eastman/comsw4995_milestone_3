#!/bin/sh
mkdir -p /app
[ -f /app/data.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"events":{},"files":{},"dms":{}}' > /app/data.json
redis-server --bind 127.0.0.1 --port 6379 --daemonize yes >/dev/null 2>&1 || true
p0= p1= p2=
trap 'kill $p0 $p1 $p2 2>/dev/null; exit 0' TERM INT
while :; do
  kill -0 "$p0" 2>/dev/null || { PORT=8000 python3 /app/server.py >/tmp/node0.log 2>&1 & p0=$!; }
  kill -0 "$p1" 2>/dev/null || { PORT=8001 python3 /app/server.py >/tmp/node1.log 2>&1 & p1=$!; }
  kill -0 "$p2" 2>/dev/null || { PORT=8002 python3 /app/server.py >/tmp/node2.log 2>&1 & p2=$!; }
  sleep 1
done
