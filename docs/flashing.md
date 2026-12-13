# 刷机：从备份到补丁系统

适用于 OH2P（Xiaomi 智能音箱 Pro，Amlogic A113X，128MB NAND，A/B 双槽）。

上游 [open-xiaoai](https://github.com/idootop/open-xiaoai) 已归档，但工具和文档还能用。这里记录的是**在没有对应版本预编译包时**，怎么用设备自己的备份生成补丁镜像，以及在 aarch64 主机（树莓派）上完成刷写。

## 0. 设备信息

```
mtd0 bootloader  2MB
mtd1 tpl         8MB
mtd2 boot0       6MB   ← 内核
mtd3 boot1       6MB   ← 内核
mtd4 system0     40MB  ← rootfs
mtd5 system1     40MB  ← rootfs
mtd6 data        147MB ← 用户数据（UBIFS）
```

**boot 和 system 按编号配对**：`boot0↔system0`、`boot1↔system1`。U-Boot 用 `boot_part` 选槽。

我这台出厂时 `system0` 是 1.62.2、`system1` 是 1.62.41，运行在 boot1/system1。每台设备可能不同，**先读回两个槽的 squashfs 头比版本，再决定写哪个**。

## 1. 进烧录模式

- 音箱接自身电源，Type-C 数据线接主机（不是充电线）
- 拔掉电源，等 2 秒再插上
- 插电后约 5 秒出现烧录窗口，USB ID `1b8e:c003`，**只持续约 1.6 秒**
- 窗口期内 `update identify` 成功连上后，设备会停在烧录模式，可以慢慢读写

`identify` 循环轮询（每 200ms 一次）足够抓住。`bulkcmd printenv` 返回 success 但不回显内容，别拿它当读成功的证据。

## 2. 在 aarch64 主机上跑 x86 工具

`xiaoai-flash-linux` 里的 `update` 是 x86_64 二进制，树莓派上跑不了；社区那份 ARM32 版本又因为树莓派 5 内核 16K 页对齐加载失败。用 qemu-user：

```bash
sudo apt install qemu-user-static
dpkg --add-architecture amd64 && sudo apt update

mkdir -p /tmp/amd64 && cd /tmp/amd64
apt-get download libc6:amd64 libusb-1.0-0:amd64 libudev1:amd64 libcap2:amd64
for f in *.deb; do dpkg-deb -x "$f" rootfs; done
cd rootfs && ln -sfn usr/lib lib && ln -sfn usr/lib64 lib64
```

然后：

```bash
SYSROOT=/tmp/amd64/rootfs ./scripts/flash-aarch64.sh /path/to/xiaoai-flash-linux identify
```

**关键坑：不要加 qemu 的 `-L`。** 它会把 `/sys`、`/dev` 也重定向到 sysroot，libusb 枚举出空设备列表，表现为「怎么都找不到设备」。

## 3. 全量备份（只读）

```bash
for p in bootloader tpl boot0 boot1 system0 system1 data; do
  SYSROOT=... ./scripts/flash-aarch64.sh /path/to/xiaoai-flash-linux \
    mread store $p normal <对应大小> backups/$p.bin
done
```

大小：bootloader 0x200000、tpl 0x800000、boot0/boot1 0x600000、system0/system1 0x2800000。`data` 实际是 0x93e0000（约 147MB），不是仓库文档里写的 20MB。

## 4. 生成补丁镜像（不需要小米账号）

上游要求登录小米账号下载 OTA。设备自己的 `system1` 就是原封的当前版本，直接当原料更准：

```bash
cd /path/to/backups
SSH_PASSWORD='你的密码' /path/to/oh2p-voice/scripts/build-patch.sh system1.bin
```

脚本会解包、应用 `open-xiaoai/packages/client-patch/patches` 下的补丁、用原厂参数重新打包。产物约 32MB，上限 40MB。

打完可以对比文件清单，应该只有 8 个文件不同：

```bash
unsquashfs -l system1.bin | sed 's|squashfs-root||' | sort > /tmp/a
unsquashfs -l root-patched.squashfs | sed 's|squashfs-root||' | sort > /tmp/b
diff /tmp/a /tmp/b
```

## 5. 刷写

原则：**只写不在用的槽，原厂槽不动**。

我这台的槽位：原厂 1.62.41 在 system1/boot1，运行在 boot1。所以：

1. 把 boot1 的 6MB 内核写进 boot0（1.62.41 的 rootfs 需要配 1.62.41 的内核，模块版本才对得上）
2. 补丁镜像写 system0
3. 把启动切到 boot0

```bash
# 写内核
./update partition boot0 boot1.bin
# 回读校验
./update mread store boot0 normal 0x600000 /tmp/boot0-rb.bin
sha256sum boot1.bin /tmp/boot0-rb.bin

# 写系统
./update partition system0 root-patched.squashfs
./update mread store system0 normal 0x2800000 /tmp/system0-rb.bin
head -c <镜像字节数> /tmp/system0-rb.bin | sha256sum
sha256sum root-patched.squashfs

# 切槽
./update bulkcmd "setenv bootdelay 15"
./update bulkcmd "setenv boot_part boot0"
./update bulkcmd "saveenv"
./update bulkcmd "reset"
```

刷完从 USB 拔掉，只留电源，等它开机。

## 6. 验证

SSH 进去（密码是 build-patch 时设的）：

```bash
uname -a                 # 内核构建时间应该和原厂 kernel 一致
cat /proc/mtd            # 确认 rootfs 槽
grep mtdblock /proc/mounts   # / 挂在 mtdblock4 是 system0，mtdblock5 是 system1
free -m                  # 241MB 左右
```

## 7. 回滚

原厂槽没动过，一条命令回去：

```bash
fw_env -s boot_part boot1 && reboot
```

如果系统已经起不来，就在烧录窗口里：

```
./update bulkcmd "setenv boot_part boot1"
./update bulkcmd "saveenv"
./update bulkcmd "reset"
```

## 已知坑

- **跨版本刷机会变砖**：rootfs 和内核必须同版本。上游预编译包只到 1.58.6，1.60+ 必须自己打补丁。
- **槽位方向和文档可能相反**：社区有人可用槽是 system1，照抄会写到正在用的槽上。
- 写 `system0` 时不要动 `bootloader`、`tpl`、`boot0/boot1` 分区表。
- 刷完 OTA 会永久关闭（补丁拦截了 `/bin/ota`），想升级只能回原厂槽。
