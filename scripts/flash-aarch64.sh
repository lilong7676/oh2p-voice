#!/bin/bash
# 在 aarch64（树莓派等）上用 qemu 跑 Amlogic 的 x86 刷机工具
#
#   ./flash-aarch64.sh /path/to/xiaoai-flash-linux identify
#   ./flash-aarch64.sh /path/to/xiaoai-flash-linux mread store system1 normal 0x2800000 out.bin
#
# 需要先准备一个 amd64 运行时（SYSROOT）：
#   dpkg --add-architecture amd64 && apt update
#   mkdir -p /tmp/amd64 && cd /tmp/amd64
#   apt-get download libc6:amd64 libusb-1.0-0:amd64 libudev1:amd64 libcap2:amd64
#   for f in *.deb; do dpkg-deb -x "$f" rootfs; done
#   cd rootfs && ln -sfn usr/lib lib && ln -sfn usr/lib64 lib64
# 然后把下面 SYSROOT 指过去。
#
# 注意：不要用 qemu 的 -L 参数，它会把 /sys、/dev 也重定向到 sysroot，
#       libusb 会枚举出空设备列表，表现为「怎么都找不到设备」。

set -u
TOOL_DIR="${1:?第一个参数是 xiaoai-flash-linux 目录}"
shift
SYSROOT="${SYSROOT:-/tmp/amd64/rootfs}"
QEMU="${QEMU:-/usr/bin/qemu-x86_64-static}"

[ -x "$QEMU" ] || { echo "缺 $QEMU（apt install qemu-user-static）"; exit 1; }
[ -x "$SYSROOT/usr/lib64/ld-linux-x86-64.so.2" ] || { echo "SYSROOT 不完整: $SYSROOT"; exit 1; }
[ -x "$TOOL_DIR/update" ] || { echo "找不到 $TOOL_DIR/update"; exit 1; }

exec "$QEMU" \
  "$SYSROOT/usr/lib64/ld-linux-x86-64.so.2" \
  --library-path "$SYSROOT/usr/lib/x86_64-linux-gnu:$TOOL_DIR/lib" \
  "$TOOL_DIR/update" "$@"
