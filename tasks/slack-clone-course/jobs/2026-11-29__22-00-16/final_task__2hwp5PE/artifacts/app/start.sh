#!/bin/sh
set -e
mkdir -p /app
IRC=1 PORT=8000 python3 /app/server.py > /app/node-8000.log 2>&1 &
echo $! > /app/node-8000.pid
sleep 1
PORT=8001 python3 /app/server.py > /app/node-8001.log 2>&1 &
echo $! > /app/node-8001.pid
sleep 1
PORT=8002 python3 /app/server.py > /app/node-8002.log 2>&1 &
echo $! > /app/node-8002.pid
wait
