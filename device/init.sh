#!/bin/sh
# 音箱端开机脚本：设麦克风增益 -> 等服务器可达 -> 启动 client
# 安装：scp 到音箱 /data/init.sh，chmod +x
# 由 Open-XiaoAI 补丁的 /etc/rc.local 调用

exec >/dev/null 2>&1

CLIENT=/data/open-xiaoai/client
SERVER_FILE=/data/open-xiaoai/server.txt
[ -x "$CLIENT" ] || exit 0
[ -f "$SERVER_FILE" ] || exit 0

# 等音频/小爱服务起来
sleep 5

# PDM 麦克风增益出厂是 0，必须调大，否则几乎录不到声音
amixer cset numid=5 30 >/dev/null 2>&1

# 从 server.txt 里取出主机地址，等它可达（最多 60 秒）
URL=$(cat "$SERVER_FILE")
HOST=$(echo "$URL" | sed 's|^ws://||; s|:.*$||; s|/.*$||')
if [ -n "$HOST" ]; then
  i=0
  while [ $i -lt 60 ]; do
    ping -c 1 -W 1 "$HOST" >/dev/null 2>&1 && break
    i=$((i + 1))
    sleep 1
  done
fi

kill -9 $(ps | grep "open-xiaoai/client" | grep -v grep | awk '{print $1}') >/dev/null 2>&1

# SSH 断开时不要被 SIGHUP 带走
trap '' HUP
exec "$CLIENT" "$URL" >/data/open-xiaoai/client.log 2>&1
