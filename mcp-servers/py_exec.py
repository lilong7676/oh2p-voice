#!/usr/bin/env python3
"""通用 Python 执行 MCP server（stdio）。

工具：
  run_python(code, timeout)   在沙箱目录里跑一段 Python，返回 stdout/stderr

安全提醒：这个工具等于给调用方一个本机代码执行入口。只应该在家里局域网、
信任的调用方（自己的语音助手）下使用；不要把端口/stdio 暴露到公网。
限制：10 秒超时、输出截断 4000 字符、工作目录固定在 /tmp/xiaoai-mcp。
"""

import os
import subprocess
import sys

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("py-exec")

SANDBOX = "/tmp/xiaoai-mcp"
MAX_OUTPUT = 4000


@mcp.tool()
def run_python(code: str, timeout: int = 10) -> str:
    """在树莓派上执行一段 Python 代码，返回标准输出和标准错误。

    参数：
      code: 要执行的 Python 源码
      timeout: 超时秒数，默认 10，最大 30
    """
    timeout = max(1, min(int(timeout), 30))
    os.makedirs(SANDBOX, exist_ok=True)

    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": SANDBOX,
        "LANG": "C.UTF-8",
        "TMPDIR": SANDBOX,
    }

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=SANDBOX,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return f"执行超时（{timeout} 秒）"
    except Exception as e:
        return f"执行失败：{e}"

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    parts = []
    if out:
        parts.append(f"stdout:\n{out}")
    if err:
        parts.append(f"stderr:\n{err}")
    if not parts:
        parts.append("(没有输出)")
    text = "\n".join(parts)
    if len(text) > MAX_OUTPUT:
        text = text[:MAX_OUTPUT] + f"\n...(截断，共 {len(text)} 字符)"
    return f"exit={proc.returncode}\n{text}"


if __name__ == "__main__":
    mcp.run()
