#!/usr/bin/env python3
"""
PCBMakingTool OpenAPI Server
=======================
把 PCB 工具暴露成 HTTP 接口 + OpenAPI 3.0 描述文件，可直接被这些平台「导入插件」：

  * Coze（扣子）：插件 -> 创建插件 -> 从 OpenAPI 导入，填 http://<你的地址>/openapi.json
  * Dify：工具 -> 自定义工具 -> 导入 OpenAPI Schema
  * DSH / 其他支持 OpenAPI 的 Agent 平台：同理
  * 也支持 MCP 网关二次封装

启动：
  python3 http_server.py --port 8848

端点：
  GET  /health               健康检查
  GET  /openapi.json         OpenAPI 3.0 描述（插件导入用）
  GET  /tools                工具清单（调试用）
  POST /api/<tool_name>      调用工具，body 为 JSON 参数
  GET  /api/<tool_name>?a=b  用 query 参数调用（浏览器方便测试）
  GET  /render?board_id=main 直接返回 SVG 预览图
"""
from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import core  # noqa: E402
import toolapi  # noqa: E402

DEFAULT_PORT = 8848


def build_openapi(base_url: str) -> dict:
    paths = {}
    for t in toolapi.TOOLS:
        name = t["name"]
        paths[f"/api/{name}"] = {
            "post": {
                "operationId": name,
                "summary": t["description"].split("。")[0][:60],
                "description": t["description"],
                "tags": ["pcb"],
                "requestBody": {
                    "required": False,
                    "content": {"application/json": {"schema": t["inputSchema"]}},
                },
                "responses": {
                    "200": {
                        "description": "工具执行结果",
                        "content": {"application/json": {
                            "schema": {"$ref": "#/components/schemas/ToolResult"}}},
                    }
                },
            }
        }
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "PCBMakingTool 可编辑 PCB 设计插件",
            "version": core.VERSION,
            "description": ("用自然语言驱动的 PCB 设计能力：建板、放元件、布线、DRC、"
                            "渲染预览、导出 KiCad/Gerber/BOM。所有坐标单位毫米。"),
        },
        "servers": [{"url": base_url}],
        "paths": paths,
        "components": {
            "schemas": {
                "ToolResult": {
                    "type": "object",
                    "description": "统一返回结构；ok=false 时 error 里有可读原因",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "error": {"type": "string"},
                        "message": {"type": "string"},
                    },
                    "additionalProperties": True,
                }
            }
        },
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "PCBMakingTool/" + core.VERSION

    def log_message(self, fmt, *args):  # 静音默认日志
        sys.stderr.write("[http] " + (fmt % args) + "\n")

    # ---------------- 通用 ----------------
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _text(self, s, ctype="text/plain; charset=utf-8", code=200):
        body = s.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _base_url(self):
        host = self.headers.get("Host") or f"127.0.0.1:{self.server.server_port}"
        scheme = self.headers.get("X-Forwarded-Proto") or "http"
        return f"{scheme}://{host}"

    # ---------------- 路由 ----------------
    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/") or "/"

        if path == "/" or path == "/health":
            self._json(dict(ok=True, service="pcbmt", version=core.VERSION,
                            tools=len(toolapi.TOOLS),
                            boards=toolapi.list_boards(),
                            docs="/openapi.json"))
            return
        if path == "/openapi.json":
            self._json(build_openapi(self._base_url()))
            return
        if path == "/tools":
            self._json(dict(ok=True, tools=toolapi.TOOLS))
            return
        if path == "/render":
            q = parse_qs(u.query)
            bid = (q.get("board_id") or ["main"])[0]
            scale = (q.get("scale") or ["12"])[0]
            try:
                b = toolapi.get_board(bid)
                svg = core.render_svg(b, float(scale),
                                      theme=(q.get("theme") or ["dark"])[0])
                self._text(svg, "image/svg+xml; charset=utf-8")
            except core.PCBError as e:
                self._text(str(e), code=404)
            return
        if path.startswith("/api/"):
            name = path[len("/api/"):]
            q = parse_qs(u.query)
            args = {k: (v[0] if len(v) == 1 else v) for k, v in q.items()}
            self._json(toolapi.dispatch(name, args))
            return
        self._text("Not Found", code=404)

    def do_POST(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/")
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            args = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError as e:
            self._json(dict(ok=False, error=f"请求体不是合法 JSON：{e}"), code=400)
            return

        if path == "/api/invoke":
            name = args.pop("name", None) or args.pop("tool", None)
            inner = args.pop("arguments", None) or args
            self._json(toolapi.dispatch(name, inner))
            return
        if path.startswith("/api/"):
            name = path[len("/api/"):]
            self._json(toolapi.dispatch(name, args if isinstance(args, dict) else {}))
            return
        self._text("Not Found", code=404)


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="PCBMakingTool OpenAPI 插件服务")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PCBMT_PORT", DEFAULT_PORT)))
    ap.add_argument("--host", default=os.environ.get("PCBMT_HOST", "0.0.0.0"))
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"PCBMakingTool OpenAPI server v{core.VERSION}  ->  http://{a.host}:{a.port}", file=sys.stderr)
    print(f"  OpenAPI: http://127.0.0.1:{a.port}/openapi.json", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("bye", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
