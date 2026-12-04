#!/bin/sh
set -u
[ -f /tmp/huddle.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"events":{},"files":{},"groups":{},"invitations":{}}' >/tmp/huddle.json
node_loop() {
  port="$1"; node="$2"
  while :; do
    python3 /app/app.py "$port" "$node" >>"/tmp/huddle-http-$node.log" 2>&1
    sleep 1
  done
}
redis_loop() {
  if command -v redis-server >/dev/null 2>&1; then
    while :; do
      redis-server --bind 127.0.0.1 --port 6379 --save "" --appendonly no >>/tmp/huddle-redis.log 2>&1
      sleep 1
    done
  else
    while :; do sleep 3600; done
  fi
}
irc_loop() {
  while :; do
    PYTHONPATH=/app python3 -c 'import app; app.ircserve()' >>/tmp/huddle-irc.log 2>&1
    sleep 1
  done
}
node_loop 8000 0 &
node_loop 8001 1 &
node_loop 8002 2 &
irc_loop &
redis_loop &
wait
