#!/usr/bin/env python3
"""把封装库 / 符号库注入模板，生成两个单文件编辑器。

  web/template.html     + core.FOOTPRINTS  ->  web/editor.html        (PCB)
  web/sch_template.html + schematic.SYMBOLS -> web/sch_editor.html   (原理图)
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import core  # noqa: E402
import schematic  # noqa: E402

TPL = os.path.join(HERE, "web", "template.html")
OUT = os.path.join(HERE, "web", "editor.html")
SCH_TPL = os.path.join(HERE, "web", "sch_template.html")
SCH_OUT = os.path.join(HERE, "web", "sch_editor.html")


def main() -> int:
    data = {}
    for name in sorted(core.FOOTPRINTS):
        fp = core.FOOTPRINTS[name]
        data[name] = dict(desc=fp["desc"], body=[fp["body"][0], fp["body"][1]],
                          pads=[list(p) for p in fp["pads"]])
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    tpl = open(TPL, encoding="utf-8").read()
    if "/*__FOOTPRINTS__*/{}" not in tpl:
        raise SystemExit("模板里找不到占位符 /*__FOOTPRINTS__*/{}")
    html = tpl.replace("/*__FOOTPRINTS__*/{}", "/*__FOOTPRINTS__*/" + js)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"生成 {OUT}  ({len(html)/1024:.1f} KB, {len(data)} 个封装)")

    # ---- 原理图编辑器 ----
    syms = {}
    for key in sorted(schematic.SYMBOLS):
        s = schematic.SYMBOLS[key]
        syms[key] = dict(desc=s["desc"], w=s["w"], h=s["h"], ref_pre=s["ref_pre"],
                         pins=[list(p) for p in s["pins"]],
                         body=[list(p) for p in s["body"]])
    sjs = json.dumps(syms, ensure_ascii=False, separators=(",", ":"))
    stpl = open(SCH_TPL, encoding="utf-8").read()
    if "/*__SYMBOLS__*/{}" not in stpl:
        raise SystemExit("原理图模板里找不到占位符 /*__SYMBOLS__*/{}")
    shtml = stpl.replace("/*__SYMBOLS__*/{}", "/*__SYMBOLS__*/" + sjs)
    with open(SCH_OUT, "w", encoding="utf-8") as f:
        f.write(shtml)
    print(f"生成 {SCH_OUT}  ({len(shtml)/1024:.1f} KB, {len(syms)} 个符号)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
