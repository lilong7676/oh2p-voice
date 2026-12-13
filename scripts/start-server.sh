#!/bin/bash
# 前台/手动启动服务端（调试用；生产用 systemd）
set -u
cd "$(dirname "$0")/.."
exec ./.venv/bin/python voice-server/server.py
