#!/bin/bash
# 用设备自己 dump 的 system 分区生成补丁镜像（不需要小米账号）
#
#   SSH_PASSWORD=你的密码 ./build-patch.sh system1.bin
#
# 依赖：unsquashfs / mksquashfs（squashfs-tools）、patch、openssl
# 需要 open-xiaoai 源码里的 patches 目录（默认 ~/long_git/open-xiaoai）
# 输出：当前目录下 root-patched.squashfs
#
# 说明：
#   - 打的是 packages/client-patch/patches 下的补丁（SSH、密码、OTA 拦截、rc.local）
#   - system1.bin 应该是你自己设备读回来的那个槽，版本要和设备当前运行的一致
#   - 产物必须小于 40MB（0x2800000）

set -eu

DUMP="${1:?用法: SSH_PASSWORD=xxx ./build-patch.sh system1.bin}"
OPEN_XIAOAI="${OPEN_XIAOAI:-$HOME/long_git/open-xiaoai}"
PATCH_DIR="$OPEN_XIAOAI/packages/client-patch/patches"
SSH_PASSWORD="${SSH_PASSWORD:?请设置 SSH_PASSWORD}"
OUT_DIR="$(pwd)"

[ -d "$PATCH_DIR" ] || { echo "找不到 $PATCH_DIR"; exit 1; }
[ -f "$DUMP" ] || { echo "找不到 $DUMP"; exit 1; }

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

echo "[1/4] 解包 $DUMP"
unsquashfs -q -d "$WORK/squashfs-root" "$DUMP" >/dev/null

echo "[2/4] 打补丁"
HASH=$(openssl passwd -1 -salt "open-xiaoai" "$SSH_PASSWORD")
cd "$WORK/squashfs-root"
for f in "$PATCH_DIR"/*.patch; do
  [ -f "$f" ] || continue
  echo "  - $(basename "$f")"
  sed "s|{SSH_PASSWORD}|$HASH|g" "$f" | patch -p1
done

echo "[3/4] 重新打包"
mksquashfs "$WORK/squashfs-root" "$OUT_DIR/root-patched.squashfs" \
  -comp xz -b 131072 -noappend -all-root -always-use-fragments \
  -no-xattrs -no-exports

SIZE=$(stat -c %s "$OUT_DIR/root-patched.squashfs")
echo "[4/4] 完成: $OUT_DIR/root-patched.squashfs ($SIZE 字节)"
if [ "$SIZE" -ge $((0x2800000)) ]; then
  echo "❌ 超过 40MB 上限，别刷"
  exit 1
fi
echo "✅ 小于 40MB 上限"
