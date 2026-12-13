#!/usr/bin/env python3
"""树莓派状态 MCP server（stdio）。

工具：
  system_status()      负载、内存、交换、磁盘、温度、运行时间
  top_processes()      按 CPU/内存排的前几个进程
"""

import os
import shutil
import subprocess
import time
from datetime import datetime

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("pi-status")


def _meminfo():
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            info[k] = int(v.strip().split()[0])
    return info


def _temp():
    for p in (
        "/sys/class/thermal/thermal_zone0/temp",
        "/sys/devices/virtual/thermal/thermal_zone0/temp",
    ):
        try:
            with open(p) as f:
                return int(f.read().strip()) / 1000.0
        except OSError:
            continue
    return None


def _uptime():
    with open("/proc/uptime") as f:
        sec = float(f.read().split()[0])
    d, rem = divmod(int(sec), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return f"{d} 天 {h} 小时 {m} 分"


@mcp.tool()
def system_status() -> str:
    """查询这台机器（树莓派）的整体状态：负载、CPU 核心数、内存、交换、磁盘、温度、运行时间。"""
    mem = _meminfo()
    total = mem["MemTotal"] / 1024
    avail = mem["MemAvailable"] / 1024
    used = total - avail
    swap_total = mem.get("SwapTotal", 0) / 1024
    swap_free = mem.get("SwapFree", 0) / 1024

    load = os.getloadavg()
    cores = os.cpu_count() or 1
    disk = shutil.disk_usage("/")
    temp = _temp()

    lines = [
        f"时间：{datetime.now():%Y-%m-%d %H:%M}",
        f"运行时间：{_uptime()}",
        f"负载：{load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f}（{cores} 核）",
        f"内存：已用 {used:.0f} MB / 共 {total:.0f} MB（可用 {avail:.0f} MB）",
        f"交换：已用 {swap_total - swap_free:.0f} MB / 共 {swap_total:.0f} MB",
        f"磁盘 /：已用 {disk.used / 2**30:.1f} GB / 共 {disk.total / 2**30:.1f} GB",
    ]
    if temp is not None:
        lines.append(f"CPU 温度：{temp:.1f}°C")
    return "\n".join(lines)


@mcp.tool()
def top_processes(sort_by: str = "cpu", limit: int = 5) -> str:
    """列出占用最高的进程。

    参数：
      sort_by: "cpu" 或 "mem"
      limit: 返回几个，默认 5
    """
    sort_by = "mem" if sort_by == "mem" else "cpu"
    limit = max(1, min(int(limit), 15))
    key = "-%cpu" if sort_by == "cpu" else "-%mem"
    try:
        out = subprocess.run(
            ["ps", "-eo", "pid,comm,%cpu,%mem", "--sort", key],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
    except Exception as e:
        return f"查询失败：{e}"

    rows = out.strip().splitlines()
    if len(rows) <= 1:
        return "没有拿到进程列表"
    return f"按{'内存' if sort_by == 'mem' else 'CPU'}排序：\n" + "\n".join(rows[: limit + 1])


if __name__ == "__main__":
    mcp.run()
