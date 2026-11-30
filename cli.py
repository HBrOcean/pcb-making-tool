#!/usr/bin/env python3
"""
PCBMakingTool 命令行（不依赖 AI，也能直接干活）

用法：
  python3 cli.py demo   --out ./out            生成示例板并布好线、跑 DRC、导出全部产物
  python3 cli.py drc    board.json             设计规则检查
  python3 cli.py export board.json --out ./gerber   导出 KiCad/Gerber/钻孔/BOM/网表
  python3 cli.py render board.json --out ./preview  渲染 SVG + HTML
  python3 cli.py auto   board.json --out board.json  自动布线后写回
  python3 cli.py pour   board.json --net GND --rect 1,1,58,38  铺铜（孤岛自动移除）
  python3 cli.py teardrops board.json                  加泪滴
  python3 cli.py annotate project.json                 原理图批量重编号
  python3 cli.py list                                列出封装库
  python3 cli.py kicad  xxx.kicad_pcb --out board.json  把 KiCad 板转成 JSON
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import core  # noqa: E402


def load_demo() -> "core.Board":
    import importlib.util
    spec = importlib.util.spec_from_file_location("d", os.path.join(HERE, "tests", "selftest.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.make_demo_board()


def print_drc(res) -> None:
    print("=" * 60)
    print(res["summary"])
    for e in res["errors"]:
        print(f"  ✗ [{e['type']}] {e['message']}")
    for w in res["warnings"]:
        print(f"  ! [{w['type']}] {w['message']}")
    for c in res["connectivity"]:
        print(f"  {'OK ' if c['connected'] else 'NG '}{c['message']}")
    print("=" * 60)


def main() -> int:
    ap = argparse.ArgumentParser(description="PCBMakingTool 命令行工具")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("demo", help="生成示例板并导出全部产物")
    p.add_argument("--out", default="./pcbmt_demo")

    p = sub.add_parser("drc", help="设计规则检查")
    p.add_argument("board")

    p = sub.add_parser("export", help="导出全部制造文件")
    p.add_argument("board")
    p.add_argument("--out", default="./export")

    p = sub.add_parser("render", help="渲染 SVG / HTML 预览")
    p.add_argument("board")
    p.add_argument("--out", default="./preview")
    p.add_argument("--scale", type=float, default=12)

    p = sub.add_parser("auto", help="自动布线并写回")
    p.add_argument("board")
    p.add_argument("--out", default=None)

    p = sub.add_parser("pour", help="铺铜并写回（孤岛自动移除）")
    p.add_argument("board")
    p.add_argument("--net", required=True, help="铺铜网络，通常 GND")
    p.add_argument("--layer", default="F.Cu", choices=["F.Cu", "B.Cu"])
    p.add_argument("--rect", required=True, help="区域 x0,y0,x1,y1（mm）")
    p.add_argument("--clearance", type=float, default=0.3)
    p.add_argument("--out", default=None)

    p = sub.add_parser("teardrops", help="加泪滴并写回")
    p.add_argument("board")
    p.add_argument("--pads", action="store_true", help="也给焊盘加泪滴（默认仅过孔）")
    p.add_argument("--ratio", type=float, default=2.0)
    p.add_argument("--out", default=None)

    p = sub.add_parser("annotate", help="原理图批量重编号（按位置重排位号）")
    p.add_argument("project")
    p.add_argument("--families", default=None, help="只重排这些前缀，如 R,C")

    p = sub.add_parser("list", help="列出封装库")

    p = sub.add_parser("kicad", help="导入 KiCad 板并转 JSON")
    p.add_argument("board")
    p.add_argument("--out", default=None)

    p = sub.add_parser("project", help="端到端演示：原理图 → 网表 → PCB → 布线 → DRC → 对比 → 导出")
    p.add_argument("--out", default="./pcbmt_project")

    a = ap.parse_args()

    if a.cmd == "demo":
        b = load_demo()
        r = b.autoroute()
        print(r["note"])
        print_drc(b.drc())
        files = core.export_all(b, a.out)
        print(f"导出 {len(files)} 个文件到 {os.path.abspath(a.out)}")
        for k, v in sorted(files.items()):
            print(f"  {os.path.basename(v)}")
        return 0

    if a.cmd == "project":
        import project as projmod
        import schematic as schmod
        proj = projmod.new_project("led_demo", 40, 30)
        sch = proj.schematic
        sch.add_power("VCC", 60, 30)
        sch.add_component("R", "R1", 60, 45, value="1k", footprint="R_0805")
        sch.add_component("LED", "D1", 60, 65, value="RED", footprint="LED_0805")
        sch.add_power("GND", 60, 80)
        sch.add_wire(60, 30, 60, 40)
        sch.add_wire(60, 50, 60, 60)
        sch.add_wire(60, 70, 60, 80)
        sch.add_wire(60, 55, 70, 55)
        sch.add_label("VOUT", 70, 55)

        print("=" * 62)
        print("1) 原理图")
        erc = sch.erc()
        print("   " + erc["summary"])
        for n in sch.nets_detail():
            print(f"   {n['name']:<8} -> " + ", ".join(f"{m['ref']}.{m['pin']}" for m in n["members"]))

        print("\n2) 前向标注 → PCB")
        fwd = projmod.forward_annotate(proj)
        print("   " + fwd["message"])
        print("   元件：" + ", ".join(f"{r}({c.footprint})" for r, c in proj.board.components.items()))

        print("\n3) 自动布线 + DRC")
        route = proj.board.autoroute()
        print("   " + route["note"])
        drc = proj.board.drc()
        print("   " + drc["summary"])

        print("\n4) 一致性对比")
        cmp = projmod.compare(proj)
        print("   " + cmp["summary"])

        print("\n5) 导出")
        os.makedirs(a.out, exist_ok=True)
        proj.save(os.path.join(a.out, "project.json"))
        open(os.path.join(a.out, "schematic.svg"), "w", encoding="utf-8").write(
            schmod.render_svg(sch, 5))
        open(os.path.join(a.out, "netlist.net"), "w", encoding="utf-8").write(
            schmod.to_kicad_netlist(sch))
        files = core.export_all(proj.board, os.path.join(a.out, "pcb"))
        print(f"   {a.out}/project.json（原理图+PCB 一体）")
        print(f"   {a.out}/schematic.svg")
        print(f"   {a.out}/netlist.net")
        print(f"   {a.out}/pcb/ 下 {len(files)} 个制造文件")
        print("=" * 62)
        return 0

    if a.cmd == "list":
        for n in core.footprint_names():
            fp = core.FOOTPRINTS[n]
            print(f"{n:<16} {fp['desc']:<32} {len(fp['pads'])} pin  {fp['body'][0]}x{fp['body'][1]}mm")
        return 0

    if a.cmd == "kicad":
        b = core.from_kicad_pcb(open(a.board, encoding="utf-8").read(), os.path.basename(a.board))
        out = a.out or os.path.splitext(a.board)[0] + ".json"
        b.save(out)
        print(b.summary_text())
        print("已写入", out)
        return 0

    if a.cmd == "annotate":
        import project as projmod
        proj = projmod.Project.load(a.project)
        fams = [s.strip() for s in a.families.split(",")] if a.families else None
        r = projmod.annotate(proj, families=fams)
        print(r["message"])
        if r["renames"]:
            print("  " + ", ".join(f"{o}→{n}" for o, n in sorted(r["renames"].items())[:20])
                  + (" ..." if len(r["renames"]) > 20 else ""))
        proj.save(a.project)
        print("已写回", a.project)
        return 0

    if not getattr(a, "board", None) or not os.path.exists(a.board):
        ap.error("请给出存在的 JSON 板子文件（可先用 cli.py demo 生成）")

    b = core.Board.load(a.board)

    if a.cmd == "drc":
        print_drc(b.drc())
        return 0

    if a.cmd == "export":
        files = core.export_all(b, a.out)
        print(f"导出 {len(files)} 个文件到 {os.path.abspath(a.out)}")
        for k, v in sorted(files.items()):
            print(f"  {k:<26} {os.path.basename(v)}")
        return 0

    if a.cmd == "render":
        os.makedirs(a.out, exist_ok=True)
        sp = os.path.join(a.out, f"{b.name}.svg")
        hp = os.path.join(a.out, f"{b.name}.html")
        open(sp, "w", encoding="utf-8").write(core.render_svg(b, a.scale))
        open(hp, "w", encoding="utf-8").write(core.render_html(b, a.scale))
        print("已渲染：", sp, hp)
        return 0

    if a.cmd == "auto":
        r = b.autoroute()
        print(r["note"])
        print_drc(b.drc())
        out = a.out or a.board
        b.save(out)
        print("已写回", out)
        return 0

    if a.cmd == "pour":
        try:
            x0, y0, x1, y1 = [float(v) for v in a.rect.split(",")]
        except ValueError:
            ap.error("--rect 需要 x0,y0,x1,y1 四个数字，如 --rect 1,1,58,38")
        pour = b.add_pour(a.layer, a.net, x0, y0, x1, y1, clearance=a.clearance)
        print(f"铺铜完成：{pour.layer} 层 {pour.net}，面积 {pour.area_mm2} mm²，"
              f"{len(pour.strips)} 条带，移除孤岛 {pour.removed_islands} 块")
        print_drc(b.drc())
        out = a.out or a.board
        b.save(out)
        print("已写回", out)
        return 0

    if a.cmd == "teardrops":
        r = b.add_teardrops(ratio=a.ratio, include_pads=a.pads)
        print(r["message"])
        print_drc(b.drc())
        out = a.out or a.board
        b.save(out)
        print("已写回", out)
        return 0

    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
