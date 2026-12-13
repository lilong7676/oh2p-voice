"""把 MCP server 接进语音服务端：启动 stdio 子进程、列工具、转成 OpenAI function schema、调用。"""

import json
import os
import sys
from contextlib import AsyncExitStack

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class MCPManager:
    def __init__(self, config_path: str):
        self.config_path = config_path
        self.stack = AsyncExitStack()
        self.sessions = {}   # server key -> ClientSession
        self.tools = []      # OpenAI function schema 列表
        self.map = {}        # 暴露给模型的工具名 -> (server key, 原始工具名)

    async def start(self):
        if not os.path.exists(self.config_path):
            return
        with open(self.config_path) as f:
            cfg = json.load(f)

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for key, server in cfg.get("servers", {}).items():
            script = server.get("script")
            if not script:
                continue
            path = script if os.path.isabs(script) else os.path.join(base_dir, script)
            if not os.path.exists(path):
                print(f"[MCP] {key}: 找不到 {path}", flush=True)
                continue
            try:
                params = StdioServerParameters(
                    command=sys.executable,
                    args=[path],
                    env={**os.environ, "PYTHONUNBUFFERED": "1"},
                )
                read, write = await self.stack.enter_async_context(stdio_client(params))
                session = await self.stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                listed = await session.list_tools()
            except Exception as e:
                print(f"[MCP] {key} 启动失败: {e}", flush=True)
                continue

            self.sessions[key] = session
            for tool in listed.tools:
                exposed = f"{key}_{tool.name}"
                self.map[exposed] = (key, tool.name)
                self.tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": exposed,
                            "description": tool.description or "",
                            "parameters": tool.input_schema
                            or {"type": "object", "properties": {}},
                        },
                    }
                )
            print(f"[MCP] {key} 已连接，工具: {[t.name for t in listed.tools]}", flush=True)

    async def call(self, exposed_name: str, arguments: dict) -> str:
        target = self.map.get(exposed_name)
        if not target:
            return f"未知工具 {exposed_name}"
        key, real_name = target
        session = self.sessions.get(key)
        if not session:
            return f"MCP server {key} 不在线"
        try:
            result = await session.call_tool(real_name, arguments or {})
        except Exception as e:
            return f"工具调用失败：{e}"

        parts = []
        for item in getattr(result, "content", []) or []:
            text = getattr(item, "text", None)
            if text:
                parts.append(text)
        return "\n".join(parts) if parts else "(工具没有返回内容)"
