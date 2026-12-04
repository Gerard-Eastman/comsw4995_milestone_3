#!/bin/sh
mkdir -p /app/data
[ -f /app/data/db.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"members":{},"messages":{},"events":{},"reactions":{},"pins":{},"read":{},"files":{},"filedata":{},"invitations":{},"groups":{},"next":1}' > /app/data/db.json
redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 & R=$!
python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 & I=$!
trap 'kill $R $I $S0 $S1 $S2 2>/dev/null; exit 0' INT TERM EXIT
while :; do PORT=8000 NODE_ID=0 python3 /app/server.py; sleep 1; done & S0=$!
while :; do PORT=8001 NODE_ID=1 python3 /app/server.py; sleep 1; done & S1=$!
while :; do PORT=8002 NODE_ID=2 python3 /app/server.py; sleep 1; done & S2=$!
wait
