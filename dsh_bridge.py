#!/usr/bin/env python3
"""DSH 工具桥：dsh 插件每次调用起一个本进程。

用法：python3 dsh_bridge.py <工具名>   （JSON 参数从 stdin 读入，JSON 结果打到 stdout）

约定：
- 业务失败（PCBError 等）→ {"__error": "..."}，退出码 0（让 JS 侧解析后抛错给模型）
- 结果一律 JSON dict，stderr 只留给 traceback 调试
"""
import json
import sys

import os

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# Windows 下管道默认用 cp1252/gbk，中文输出会触发 UnicodeEncodeError。
# 本桥的读写约定一律 UTF-8（JS 侧 index.mjs 也按 UTF-8 解码）。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")

import toolapi  # noqa: E402

PCBError = getattr(toolapi, "PCBError", None) or __import__("core").PCBError


def fail(msg: str) -> None:
    print(json.dumps({"__error": msg}, ensure_ascii=False))


def main() -> int:
    if len(sys.argv) < 2:
        fail("缺少工具名：python3 dsh_bridge.py <tool_name>")
        return 0
    name = sys.argv[1]
    raw = sys.stdin.read() or "{}"
    try:
        args = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as e:
        fail(f"args 不是合法 JSON：{e}")
        return 0
    if not isinstance(args, dict):
        fail("args 必须是 JSON 对象")
        return 0
    try:
        out = toolapi.dispatch(name, args)
        print(json.dumps(out, ensure_ascii=False))
    except PCBError as e:
        fail(str(e))
    except Exception as e:  # 任何内核异常都收敛为 __error，不让 bridge 崩
        fail(f"{type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
