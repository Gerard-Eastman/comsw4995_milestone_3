#!/bin/sh
set -eu
mkdir -p /app
for p in 8000 8001 8002; do PORT=$p python3 /app/server.py >/app/node-$p.log 2>&1 & echo $! > /app/node-$p.pid; done
wait
