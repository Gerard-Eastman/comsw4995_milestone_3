#!/bin/sh
mkdir -p /app
[ -f /app/huddle.db ] || : 
PORT=8000 python3 /app/server.py & echo $! > /app/node8000.pid; PORT=8001 python3 /app/server.py & echo $! > /app/node8001.pid; PORT=8002 python3 /app/server.py & echo $! > /app/node8002.pid; python3 /app/irc.py & echo $! > /app/irc.pid
wait
