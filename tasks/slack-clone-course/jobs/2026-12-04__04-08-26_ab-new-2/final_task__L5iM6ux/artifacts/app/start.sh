#!/bin/sh
set -eu
cd /app
rm -f /app/.schema_ready
python3 -c 'import server; c=server.db(); c.execute("PRAGMA journal_mode=WAL"); c.close()'
touch /app/.schema_ready
: > /app/requirements.txt
python3 - <<'PY' &
from server import run
run(8000,0)
PY
P0=$!
python3 - <<'PY' &
from server import run
run(8001,1)
PY
P1=$!
python3 - <<'PY' &
from server import run
run(8002,2)
PY
P2=$!
python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 &
PI=$!
trap 'kill "$P0" "$P1" "$P2" "$PI" 2>/dev/null || true' INT TERM EXIT
wait "$P0"
