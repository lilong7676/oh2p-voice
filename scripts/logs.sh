#!/bin/bash
# 实时看小志（xiaoai-server）的日志
#   ./logs.sh        只看对话相关（推荐）
#   ./logs.sh -a     全部原始日志
#   ./logs.sh -e     只看错误
case "${1:-}" in
  -a)
    exec journalctl -u xiaoai-server -f
    ;;
  -e)
    exec journalctl -u xiaoai-server -f -p warning
    ;;
  *)
    exec journalctl -u xiaoai-server -f \
      | grep --line-buffered -E "连接|断开|听到|唤醒|接管|提问|回答|天气|超时|失败|错误"
    ;;
esac
