#!/bin/sh
mkdir -p /app/data
python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 & pids="$!"
for port in 8000 8001 8002; do PORT=$port python3 /app/server.py & pids="$pids $!"; done
trap 'kill $pids 2>/dev/null' TERM INT
wait
