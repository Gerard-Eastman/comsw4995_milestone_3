#!/bin/sh
set -eu
mkdir -p /app
python3 - <<'PY'
import sqlite3
sqlite3.connect('/app/huddle.db').close()
PY
python3 /app/app.py >/tmp/huddle0.log 2>&1 & echo $! >/tmp/huddle0.pid
NODE_ID=1 python3 /app/app.py >/tmp/huddle1.log 2>&1 & echo $! >/tmp/huddle1.pid
NODE_ID=2 python3 /app/app.py >/tmp/huddle2.log 2>&1 & echo $! >/tmp/huddle2.pid
trap 'kill $(cat /tmp/huddle0.pid) $(cat /tmp/huddle1.pid) $(cat /tmp/huddle2.pid) 2>/dev/null || true' INT TERM EXIT
wait
