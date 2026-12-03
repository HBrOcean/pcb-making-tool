#!/usr/bin/env python3
"""把 toolapi 的 50 个工具清单转成 DSH 插件用的 dsh-tools.json。

生成物随仓库提交（安装即用，无需构建）；改了 toolapi.py 的工具后重跑：
    python3 build_dsh.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import toolapi  # noqa: E402


def param_spec(s: dict, required: bool) -> dict:
    typ = "number" if s.get("type") == "integer" else s.get("type", "string")
    spec = {"type": typ}
    if required:
        spec["required"] = True
    if s.get("description"):
        spec["description"] = s["description"]
    if s.get("enum"):
        spec["enum"] = s["enum"]
    if s.get("type") == "array":
        it = s.get("items") or {}
        if it.get("type") == "object":
            spec["items"] = {"type": "object", "additionalProperties": True}
        else:
            spec["items"] = {
                "type": "number" if it.get("type") == "integer" else it.get("type") or "string"}
    if s.get("type") == "object":
        spec["additionalProperties"] = True
    return spec


def main() -> None:
    out = []
    for t in toolapi.TOOLS:
        sch = t.get("inputSchema", {})
        req = set(sch.get("required", []))
        props = sch.get("properties", {})
        out.append(dict(
            name=t["name"],
            description=t["description"],
            required=sorted(req),
            properties={k: param_spec(v, k in req) for k, v in props.items()},
        ))
    path = os.path.join(HERE, "dsh-tools.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"dsh-tools.json：{len(out)} 个工具")


if __name__ == "__main__":
    main()
