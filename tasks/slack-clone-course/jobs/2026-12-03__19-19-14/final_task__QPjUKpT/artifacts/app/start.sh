#!/bin/sh
set -eu
mkdir -p /app
python3 -c 'import app'
python3 /app/app.py >/tmp/huddle-8000.log 2>&1 & echo $! >/tmp/huddle-8000.pid
NODE=1 PORT=8001 python3 /app/app.py >/tmp/huddle-8001.log 2>&1 & echo $! >/tmp/huddle-8001.pid
NODE=2 PORT=8002 python3 /app/app.py >/tmp/huddle-8002.log 2>&1 & echo $! >/tmp/huddle-8002.pid
IRC=1 python3 /app/app.py >/tmp/huddle-irc.log 2>&1 & echo $! >/tmp/huddle-irc.pid
trap 'kill $(cat /tmp/huddle-8000.pid) $(cat /tmp/huddle-8001.pid) $(cat /tmp/huddle-8002.pid) $(cat /tmp/huddle-irc.pid) 2>/dev/null || true' INT TERM EXIT
wait
