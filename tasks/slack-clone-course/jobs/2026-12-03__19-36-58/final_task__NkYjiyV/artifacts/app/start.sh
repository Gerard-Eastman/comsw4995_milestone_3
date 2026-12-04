#!/bin/sh
set -u
mkdir -p /app/data
for port in 8000 8001 8002 6667; do
  for pid in $(ss -ltnp 2>/dev/null | awk -v p=":$port" '$4 ~ p {x=$NF; sub(/.*pid=/,"",x); sub(/,.*/,"",x); if (x ~ /^[0-9]+$/) print x}'); do
    kill "$pid" 2>/dev/null || true
  done
done
sleep 1
SKIP_INIT=1 python3 -c 'import app; app.init()'
SKIP_INIT=1 python3 /app/app.py 8000 >/tmp/huddle-node0.log 2>&1 &
echo $! >/app/node0.pid
i=0
while [ "$i" -lt 50 ]; do
  if curl -sf http://127.0.0.1:8000/api/health >/dev/null 2>&1; then
    break
  fi
  i=$((i+1))
  sleep .1
done
SKIP_INIT=1 python3 /app/app.py irc >/tmp/huddle-irc.log 2>&1 &
echo $! >/app/irc.pid
SKIP_INIT=1 python3 /app/app.py 8001 >/tmp/huddle-node1.log 2>&1 &
echo $! >/app/node1.pid
SKIP_INIT=1 python3 /app/app.py 8002 >/tmp/huddle-node2.log 2>&1 &
echo $! >/app/node2.pid
while :; do
  sleep 1
  for spec in "irc 6667" "node0 8000" "node1 8001" "node2 8002"; do
    set -- $spec
    name=$1
    port=$2
    file=/app/$name.pid
    pid=$(cat "$file" 2>/dev/null || true)
    if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
      if [ "$name" = irc ]; then
        SKIP_INIT=1 python3 /app/app.py irc >/tmp/huddle-irc.log 2>&1 &
      else
        SKIP_INIT=1 python3 /app/app.py "$port" >/tmp/huddle-$name.log 2>&1 &
      fi
      echo $! >"$file"
    fi
  done
done
