#!/bin/bash
# 启动/重启本地服务端
set -u
cd "$(dirname "$0")"
if [ -f server.pid ]; then
  kill -9 "$(cat server.pid)" 2>/dev/null
  rm -f server.pid
fi
setsid nohup ../.venv/bin/python server.py > server.log 2>&1 &
echo $! > server.pid
sleep 2
echo "已启动 pid=$(cat server.pid)"
