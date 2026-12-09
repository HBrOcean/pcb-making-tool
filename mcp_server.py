#!/usr/bin/env python3
"""
PCBMakingTool MCP Server
===================
基于 Model Context Protocol 的 stdio 服务，任何支持 MCP 的客户端都能直接接入：
  * Trae / Cursor / Claude Desktop / Claude Code / Continue / Cline ...

启动方式（客户端配置里填）：
  {
    "mcpServers": {
      "pcbmt": {
        "command": "python3",
        "args": ["/绝对路径/pcb-making-tool/mcp_server.py"]
      }
    }
  }

协议：JSON-RPC 2.0，按行分隔（MCP stdio 传输）。日志一律走 stderr，不污染 stdout。
"""
from __future__ import annotations

import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import core  # noqa: E402
import toolapi  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "pcbmt"
SERVER_VERSION = core.VERSION

INSTRUCTIONS = """PCBMakingTool —— 可编辑 PCB 设计助手。
你可以用这些工具从零画一块电路板：
1) pcb_create_board 建板（或 pcb_load_demo 载入示例）
2) pcb_list_footprints 查封装 -> pcb_place_component 放元件并指定每个焊盘的网络
3) pcb_autoroute 自动布线（或 pcb_route_track 手工走线）
4) pcb_run_drc 检查短路/间距/连通性，有问题就调整元件位置后重试
5) pcb_render 出预览图，pcb_export 导出 KiCad / Gerber / 钻孔 / BOM
坐标系单位是毫米，原点在板子左上角，X 向右、Y 向下。"""


def log(*a):
    print("[pcbmt]", *a, file=sys.stderr, flush=True)


def send(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def send_result(mid, result) -> None:
    send({"jsonrpc": "2.0", "id": mid, "result": result})


def send_error(mid, code, message) -> None:
    send({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}})


def handle(msg) -> None:
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}

    # 通知类消息没有 id，不需要响应
    if method and method.startswith("notifications/"):
        return

    if method == "initialize":
        send_result(mid, {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        })
        return

    if method == "ping":
        send_result(mid, {})
        return

    if method == "tools/list":
        send_result(mid, {"tools": toolapi.TOOLS})
        return

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            send_error(mid, -32602, "arguments 必须是对象")
            return
        result = toolapi.dispatch(name, args)
        ok = bool(result.get("ok"))
        send_result(mid, {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            "isError": not ok,
        })
        return

    if method in ("resources/list", "prompts/list"):
        send_result(mid, {"resources": []} if method.startswith("resources") else {"prompts": []})
        return

    send_error(mid, -32601, f"Method not found: {method}")


def main() -> int:
    # Windows 下 stdio 管道默认 cp1252/gbk，中文结果会触发 UnicodeEncodeError 导致
    # MCP 客户端看到崩溃。MCP stdio 传输约定 UTF-8，这里强制重配。
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8",
                                   errors="backslashreplace" if stream is not sys.stdin else "replace")
            except Exception:
                pass
    log(f"PCBMakingTool MCP server v{SERVER_VERSION} ready (stdio)")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        # 兼容 LSP 风格的 Content-Length 头
        if line.lower().startswith("content-length:"):
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            log("bad json:", e)
            continue
        if isinstance(msg, list):  # 批量
            for m in msg:
                if isinstance(m, dict):
                    try:
                        handle(m)
                    except Exception:
                        log(traceback.format_exc())
            continue
        try:
            handle(msg)
        except Exception:
            log(traceback.format_exc())
            if isinstance(msg, dict) and "id" in msg:
                send_error(msg["id"], -32603, "internal error")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
