#!/bin/bash
# 只读备份：等音箱电源重插后的 U-Boot 烧录窗口，然后逐分区读回
#
#   UPDATE_DIR=/path/to/xiaoai-flash-linux SYSROOT=/tmp/amd64/rootfs \
#     sudo -E ./backup-all.sh [输出目录]
#
# 只读，不写设备。备份出来的 system0/system1 可以用来打补丁。

set -u

TOOL_DIR="${UPDATE_DIR:?请设置 UPDATE_DIR 指向 xiaoai-flash-linux 目录}"
OUT="${1:-$(pwd)/backups/$(date +%Y%m%d-%H%M%S)}"
FLASH="$(cd "$(dirname "$0")" && pwd)/flash-aarch64.sh"

[ "$(id -u)" = 0 ] || { echo "请用 sudo 运行"; exit 1; }
[ -x "$FLASH" ] || { echo "找不到 $FLASH"; exit 1; }
mkdir -p "$OUT"

update() { "$FLASH" "$TOOL_DIR" "$@"; }

echo "============================================================"
echo " 现在请【拔掉音箱电源，等 2 秒再插上】"
echo " 脚本会轮询捕捉烧录窗口，最多等 180 秒"
echo "============================================================"

deadline=$((SECONDS + 180))
found=0
while [ $SECONDS -lt $deadline ]; do
  out=$(update identify 2>&1)
  if echo "$out" | grep -qi "firmware version"; then
    echo "✓ 已连接: $(echo "$out" | grep -i 'firmware version' | head -1)"
    found=1
    break
  fi
  sleep 0.2
done
[ $found = 1 ] || { echo "✗ 未捕获到烧录窗口"; exit 1; }

for spec in bootloader:0x200000 tpl:0x800000 boot0:0x600000 boot1:0x600000 system0:0x2800000 system1:0x2800000; do
  name=${spec%%:*}; size=${spec##*:}
  echo "[备份] $name ($size)"
  if ! update mread store "$name" normal "$size" "$OUT/$name.bin"; then
    echo "[!] $name 失败，重跑本脚本"
    exit 1
  fi
done

echo "备份完成: $OUT"
cd "$OUT" && sha256sum *.bin > SHA256SUMS && ls -la
