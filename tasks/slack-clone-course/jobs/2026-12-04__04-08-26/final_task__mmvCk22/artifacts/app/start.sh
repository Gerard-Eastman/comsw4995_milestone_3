#!/bin/sh
set -eu
python3 -c 'import sys;sys.path.insert(0,"/app");import server; server.init()'
for i in 0 1 2; do
  PORT=$((8000+i)) NODE_ID=$i SKIP_INIT=1 python3 /app/server.py > /app/node$i.log 2>&1 &
  echo $! > /app/node$i.pid
done
python3 /app/irc.py > /app/irc.log 2>&1 &
echo $! > /app/irc.pid
wait
