#!/bin/sh
python3 /app/redis_stub.py >/tmp/huddle-redis.log 2>&1 &
exec python3 /app/server.py
