"""
PCBMakingTool Tool API —— 一套工具定义，同时被 MCP Server 与 OpenAPI HTTP 服务复用。

设计要点：
  * 所有工具的入参/出参都是纯 JSON，方便 AI 平台（Trae / Claude / Cursor / Coze / Dify / DSH）接入
  * 每个工具返回 {"ok": true/false, ...}，失败时带 error 文本，便于模型自我纠正
  * 板子按 board_id 存在 $PCBMT_HOME/boards/<id>.json，可跨调用、跨会话保留
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import core  # noqa: E402
import schematic as schmod  # noqa: E402
import project as projmod  # noqa: E402
from core import Board, PCBError  # noqa: E402

HOME = os.environ.get("PCBMT_HOME") or os.path.join(os.path.expanduser("~"), ".pcbmt")
BOARDS_DIR = os.path.join(HOME, "boards")
PROJECTS_DIR = os.path.join(HOME, "projects")
OUT_DIR = os.path.join(HOME, "out")

_cache: Dict[str, Board] = {}
_proj_cache: Dict[str, Any] = {}
_origin: Dict[str, str] = {}


# --------------------------------------------------------------------------
# 板子存取
# --------------------------------------------------------------------------
def board_path(board_id: str) -> str:
    return os.path.join(BOARDS_DIR, f"{board_id}.json")


def project_path(project_id: str) -> str:
    return os.path.join(PROJECTS_DIR, f"{project_id}.json")


def get_project(project_id: str = "main") -> "projmod.Project":
    if project_id in _proj_cache:
        return _proj_cache[project_id]
    p = project_path(project_id)
    if not os.path.exists(p):
        raise PCBError(f"没有找到 project_id={project_id!r} 的项目。请先调用 pcb_project_new 新建。")
    proj = projmod.Project.load(p)
    _proj_cache[project_id] = proj
    _cache[project_id] = proj.board
    _origin[project_id] = "project"
    return proj


def save_project(project_id: str, proj: "projmod.Project") -> str:
    os.makedirs(PROJECTS_DIR, exist_ok=True)
    p = proj.save(project_path(project_id))
    _proj_cache[project_id] = proj
    _cache[project_id] = proj.board
    _origin[project_id] = "project"
    return p


def get_board(board_id: str = "main") -> Board:
    """board_id 可以是独立板子，也可以是项目 ID（返回项目里的 PCB）。"""
    if board_id in _cache:
        return _cache[board_id]
    p = board_path(board_id)
    if os.path.exists(p):
        b = Board.load(p)
        _cache[board_id] = b
        _origin[board_id] = "board"
        return b
    if os.path.exists(project_path(board_id)):
        return get_project(board_id).board
    raise PCBError(f"没有找到 board_id={board_id!r} 的板子。请先调用 pcb_create_board 新建、"
                   f"pcb_project_new 新建项目，或 pcb_load_demo 载入示例板。")


def save_board(board_id: str, b: Board) -> str:
    if _origin.get(board_id) == "project" or board_id in _proj_cache:
        proj = get_project(board_id)
        proj.board = b
        return save_project(board_id, proj)
    os.makedirs(BOARDS_DIR, exist_ok=True)
    p = b.save(board_path(board_id))
    _cache[board_id] = b
    _origin[board_id] = "board"
    return p


def list_boards() -> List[Dict[str, Any]]:
    out = []
    if os.path.isdir(BOARDS_DIR):
        for fn in sorted(os.listdir(BOARDS_DIR)):
            if fn.endswith(".json"):
                bid = fn[:-5]
                try:
                    data = json.load(open(os.path.join(BOARDS_DIR, fn), encoding="utf-8"))
                    out.append(dict(board_id=bid, name=data.get("name"),
                                    width=data.get("width"), height=data.get("height"),
                                    components=len(data.get("components", []))))
                except Exception:
                    out.append(dict(board_id=bid, name=fn, error=True))
    return out


# --------------------------------------------------------------------------
# 工具实现
# --------------------------------------------------------------------------
def _ok(**kw) -> Dict[str, Any]:
    d = dict(ok=True)
    d.update(kw)
    return d


def _parse_netmap(raw) -> Dict[str, str]:
    """nets 支持 {"1":"GND"} 或 [{"pad":"1","net":"GND"}] 两种写法。"""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    if isinstance(raw, list):
        out = {}
        for item in raw:
            if isinstance(item, dict):
                pad = item.get("pad") or item.get("number")
                net = item.get("net") or item.get("name")
                if pad is not None and net:
                    out[str(pad)] = str(net)
        return out
    return {}


def t_create_board(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    w = float(args.get("width_mm", 50))
    h = float(args.get("height_mm", 40))
    name = str(args.get("name") or bid)
    b = Board(width=w, height=h, name=name)
    if args.get("process"):
        b.apply_profile(str(args["process"]))
    if args.get("min_clearance") is not None:
        b.rules["min_clearance"] = float(args["min_clearance"])
    if args.get("min_track_width") is not None:
        b.rules["min_track_width"] = float(args["min_track_width"])
    p = save_board(bid, b)
    return _ok(board_id=bid, size_mm=[w, h], path=p,
               message=f"已创建板子 {name}（{w}x{h}mm）")


def t_load_demo(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "demo")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests"))
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "pcbmt_demo", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "tests", "selftest.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        b = mod.make_demo_board()
    except Exception as e:  # 兜底：手搓一个最小板
        b = Board(62, 46, "demo")
        b.place("QFP-32", "U1", 30, 22, netmap={"1": "3V3", "2": "GND"})
        b.place("HDR-1x4", "J1", 7, 30, rotation=90, netmap={"1": "3V3", "2": "GND"})
    b.name = bid
    save_board(bid, b)
    return _ok(board_id=bid, summary=b.stats(), message="示例板已载入（含 QFP-32、排针、电阻电容、LED）")


def t_list_footprints(args: Dict[str, Any]) -> Dict[str, Any]:
    items = []
    for name in core.footprint_names():
        fp = core.FOOTPRINTS[name]
        items.append(dict(name=name, desc=fp["desc"], body_mm=[fp["body"][0], fp["body"][1]],
                          pads=len(fp["pads"])))
    return _ok(count=len(items), footprints=items)


def t_place(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    comp = b.place(
        footprint=str(args["footprint"]),
        ref=str(args["ref"]),
        x=float(args["x_mm"]),
        y=float(args["y_mm"]),
        rotation=float(args.get("rotation_deg", 0)),
        layer=str(args.get("layer", "F.Cu")),
        value=str(args.get("value", "")),
        netmap=_parse_netmap(args.get("nets")),
    )
    save_board(bid, b)
    return _ok(board_id=bid, ref=comp.ref, footprint=comp.footprint,
               at=[core.round_n(comp.x), core.round_n(comp.y)],
               pads=[p.to_dict() for p in comp.pads],
               message=f"已放置 {comp.ref}（{comp.footprint}）于 ({comp.x},{comp.y})，"
                       f"共 {len(comp.pads)} 个焊盘")


def t_move(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    comp = b.move(str(args["ref"]),
                  x=args.get("x_mm"), y=args.get("y_mm"),
                  rotation=args.get("rotation_deg"),
                  layer=args.get("layer"))
    save_board(bid, b)
    return _ok(board_id=bid, ref=comp.ref, at=[core.round_n(comp.x), core.round_n(comp.y)],
               rotation=comp.rotation, layer=comp.layer,
               message=f"{comp.ref} 已移动到 ({comp.x},{comp.y})，旋转 {comp.rotation}°")


def t_delete(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    ref = str(args["ref"])
    b.delete(ref)
    save_board(bid, b)
    return _ok(board_id=bid, deleted=ref, message=f"已删除 {ref}")


def t_set_nets(args: Dict[str, Any]) -> Dict[str, Any]:
    """给已放置元件的焊盘改网络（不移动元件）。"""
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    comp = b._get(str(args["ref"]))
    nm = _parse_netmap(args.get("nets"))
    for p in comp.pads:
        if p.number in nm:
            p.net = nm[p.number]
    save_board(bid, b)
    return _ok(board_id=bid, ref=comp.ref,
               nets={p.number: p.net for p in comp.pads},
               message=f"{comp.ref} 的网络已更新")


def t_route(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    pts = args.get("points") or []
    if len(pts) < 2:
        raise PCBError("points 至少需要 2 个点，形如 [[x1,y1],[x2,y2]]")
    tracks = b.add_polyline(pts, width=float(args.get("width_mm", 0.25)),
                            layer=str(args.get("layer", "F.Cu")),
                            net=str(args.get("net", "")))
    save_board(bid, b)
    total = sum(((t.end[0] - t.start[0]) ** 2 + (t.end[1] - t.start[1]) ** 2) ** 0.5
                for t in tracks)
    return _ok(board_id=bid, segments=len(tracks), length_mm=core.round_n(total, 2),
               message=f"已画 {len(tracks)} 段走线，总长 {total:.2f}mm")


def t_via(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    v = b.add_via(float(args["x_mm"]), float(args["y_mm"]),
                  dia=float(args.get("dia_mm", 0.8)),
                  drill=float(args.get("drill_mm", 0.4)),
                  net=str(args.get("net", "")))
    save_board(bid, b)
    return _ok(board_id=bid, via=v.to_dict(), message=f"已添加过孔于 ({v.x},{v.y})")


def t_autoroute(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    res = b.autoroute(nets=args.get("nets"), width=float(args.get("width_mm", 0.25)))
    save_board(bid, b)
    drc = b.drc()
    return _ok(board_id=bid, **res,
               drc_ok=drc["ok"], drc_errors=drc["error_count"],
               connectivity=drc["connectivity"],
               message=res["note"] + ("；DRC 通过" if drc["ok"] else f"；DRC 仍有 {drc['error_count']} 个错误"))


def t_drc(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    res = b.drc()
    return _ok(board_id=bid, **res, message=res["summary"])


def t_summary(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    return _ok(board_id=bid, stats=b.stats(), text=b.summary_text(),
               nets={n: len(v) for n, v in b.nets().items() if n},
               message="板子概览")


def t_render(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    os.makedirs(OUT_DIR, exist_ok=True)
    svg_path = os.path.join(OUT_DIR, f"{bid}.svg")
    html_path = os.path.join(OUT_DIR, f"{bid}.html")
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(core.render_svg(b, float(args.get("scale", 12)),
                                theme=str(args.get("theme", "dark"))))
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(core.render_html(b, float(args.get("scale", 12)), b.name))
    return _ok(board_id=bid, svg=svg_path, html=html_path,
               message=f"已渲染：{svg_path}")


def t_export(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    out = str(args.get("out_dir") or os.path.join(OUT_DIR, f"{bid}_export"))
    files = core.export_all(b, out)
    return _ok(board_id=bid, out_dir=out,
               files={k: v for k, v in files.items()},
               message="已导出 " + "、".join(sorted({os.path.splitext(v)[1] for v in files.values()})))


def t_import_kicad(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "imported")
    content = args.get("content")
    path = args.get("path")
    if content:
        text = str(content)
    elif path and os.path.exists(str(path)):
        text = open(str(path), encoding="utf-8").read()
    else:
        raise PCBError("请提供 kicad_pcb 文件路径（path）或文件内容（content）")
    b = core.from_kicad_pcb(text, name=bid)
    save_board(bid, b)
    return _ok(board_id=bid, stats=b.stats(), message=f"已导入：{b.stats()['components']} 个元件")


def t_open(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    return _ok(board_id=bid, stats=b.stats(), text=b.summary_text(), message="已加载")


def t_list_process(args: Dict[str, Any]) -> Dict[str, Any]:
    items = []
    for name, prof in core.PROCESS_PROFILES.items():
        items.append(dict(name=name, label=prof["label"], note=prof["note"],
                          rules={k: v for k, v in prof.items() if isinstance(v, (int, float))}))
    return _ok(count=len(items), profiles=items,
               message="可用工艺档位：" + "、".join(f"{p['name']}({p['label']})" for p in items))


def t_set_process(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    info = b.apply_profile(str(args["profile"]))
    drc = b.drc()
    save_board(bid, b)
    return _ok(board_id=bid, **info, drc_ok=drc["ok"], drc_errors=drc["error_count"],
               message=f"已切换到「{info['label']}」，当前 DRC："
                       + ("通过" if drc["ok"] else f"{drc['error_count']} 个错误"))


def t_dfm(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    rep = b.dfm_report()
    return _ok(board_id=bid, **rep,
               message=("可投产：" if rep["pass_factory"] else "暂不可投产：")
                       + f"最小线宽 {rep['capability'][0]['actual'] if rep['capability'][0]['actual'] is not None else '—'}mm，"
                         f"最小间距 {rep['capability'][1]['actual'] if rep['capability'][1]['actual'] is not None else '—'}mm")


def t_add_pour(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    x0, y0 = float(args["x0_mm"]), float(args["y0_mm"])
    x1, y1 = float(args["x1_mm"]), float(args["y1_mm"])
    p = b.add_pour(str(args.get("layer") or "F.Cu"), str(args["net"]), x0, y0, x1, y1,
                   clearance=float(args.get("clearance", 0.3)),
                   min_island=float(args.get("min_island", 4.0)))
    save_board(bid, b)
    return _ok(board_id=bid, net=p.net, layer=p.layer, strips=len(p.strips),
               area_mm2=p.area_mm2, removed_islands=p.removed_islands,
               message=f"铺铜完成：{p.layer} 层 {p.net}，面积 {p.area_mm2} mm²，"
                       f"{len(p.strips)} 条带，移除孤岛 {p.removed_islands} 块")


def t_add_teardrops(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    r = b.add_teardrops(ratio=float(args.get("ratio", 2.0)),
                        include_pads=bool(args.get("include_pads", False)))
    save_board(bid, b)
    return _ok(board_id=bid, count=r["count"], message=r["message"])


def t_export_pick_place(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{bid}-coords.csv")
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write(core.to_pick_place_csv(b))
    return _ok(board_id=bid, file=path, components=len(b.components),
               message=f"SMT 坐标文件已导出：{path}（嘉立创贴片格式）")


def t_set_netclass(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    name = str(args.get("name") or "Custom")
    nc = b.netclasses.setdefault(name, {"nets": [], "width": 0.25, "clearance": None})
    if args.get("nets") is not None:
        nc["nets"] = [str(x) for x in args["nets"]]
    if args.get("width_mm") is not None:
        nc["width"] = float(args["width_mm"])
    if args.get("clearance_mm") is not None:
        nc["clearance"] = float(args["clearance_mm"])
    save_board(bid, b)
    return _ok(board_id=bid, name=name, netclass=nc,
               message=f"网络类「{name}」已更新：线宽 {nc.get('width')}mm，间距 {nc.get('clearance')}")


def t_project_new(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    name = str(args.get("name") or pid)
    w = float(args.get("width_mm", 80))
    h = float(args.get("height_mm", 60))
    proj = projmod.new_project(name, w, h, str(args.get("process", "jlc_standard")))
    save_project(pid, proj)
    return _ok(project_id=pid, size_mm=[w, h], process=proj.board.process,
               message=f"已创建项目 {name}：原理图 1 页 + PCB {w}×{h}mm（工艺 {proj.board.process}）")


def t_project_open(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    return _ok(project_id=pid, name=proj.name,
               stats=dict(sch_components=len(proj.schematic.components_with_footprint()),
                          pcb_components=len(proj.board.components),
                          nets=len(proj.schematic.nets_detail())),
               message=f"项目「{proj.name}」已加载")


def t_sch_list_symbols(args: Dict[str, Any]) -> Dict[str, Any]:
    items = [dict(name=k, desc=v["desc"], pins=len(v["pins"]))
             for k, v in schmod.SYMBOLS.items()]
    items.sort(key=lambda x: x["name"])
    return _ok(count=len(items), symbols=items,
               message="可用符号：" + "、".join(x["name"] for x in items))


def t_sch_place(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    sch = proj.schematic
    n = sum(len(sh["components"]) for sh in sch.sheets)
    x = args.get("x_mm")
    y = args.get("y_mm")
    if x is None:
        x = 30 + (n % 8) * 24
    if y is None:
        y = 30 + (n // 8) * 24
    comp = sch.add_component(str(args["symbol"]), str(args["ref"]), float(x), float(y),
                             value=str(args.get("value", "")),
                             footprint=str(args.get("footprint", "")),
                             rotation=float(args.get("rotation_deg", 0)),
                             mirror=bool(args.get("mirror", False)),
                             sheet=int(args.get("sheet", 0)))
    save_project(pid, proj)
    info = schmod.SYMBOLS[comp["symbol"]]
    return _ok(project_id=pid, ref=comp["ref"], symbol=comp["symbol"],
               at=[comp["x"], comp["y"]],
               pins=[dict(number=p[0], name=p[1], type=p[5]) for p in info["pins"]],
               message=(f"已放置 {comp['ref']}（{comp['symbol']}）于 ({comp['x']},{comp['y']})，"
                        f"{len(info['pins'])} 个引脚"
                        + ("" if comp.get("footprint") else "；注意：未指定封装，前向标注时会跳过")))


def t_sch_move(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    comp = proj.schematic.move_component(str(args["ref"]), x=args.get("x_mm"),
                                         y=args.get("y_mm"),
                                         rotation=args.get("rotation_deg"),
                                         mirror=args.get("mirror"))
    save_project(pid, proj)
    return _ok(project_id=pid, ref=comp["ref"], at=[comp["x"], comp["y"]],
               message=f"{comp['ref']} 已移动到 ({comp['x']},{comp['y']})")


def t_sch_delete(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    ref = str(args["ref"])
    proj.schematic.delete_component(ref)
    save_project(pid, proj)
    return _ok(project_id=pid, deleted=ref, message=f"已删除 {ref}")


def t_sch_wire(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    pts = args.get("points") or []
    if len(pts) < 2:
        raise PCBError("points 至少两个点，形如 [[x1,y1],[x2,y2]]")
    wires = proj.schematic.add_polyline(pts, sheet=int(args.get("sheet", 0)))
    save_project(pid, proj)
    return _ok(project_id=pid, segments=len(wires), wire_count=len(proj.schematic.sheet(0)["wires"]),
               message=f"已画 {len(wires)} 段导线")


def t_sch_label(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    lb = proj.schematic.add_label(str(args["text"]), float(args["x_mm"]), float(args["y_mm"]),
                                  sheet=int(args.get("sheet", 0)),
                                  global_label=bool(args.get("global_label", False)))
    save_project(pid, proj)
    kind = "全局标签" if args.get("global_label") else "网络标签"
    return _ok(project_id=pid, label=lb["text"], kind=kind,
               message=f"已添加{kind}「{lb['text']}」于 ({lb['x']},{lb['y']})")


def t_sch_power(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    p = proj.schematic.add_power(str(args["net"]), float(args["x_mm"]), float(args["y_mm"]),
                                sheet=int(args.get("sheet", 0)),
                                kind=str(args.get("kind", "VCC")))
    save_project(pid, proj)
    return _ok(project_id=pid, net=p["net"], kind=p["kind"],
               message=f"已放置电源符号 {p['net']}（{p['kind']}）于 ({p['x']},{p['y']})")


def t_sch_netlist(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    sch = proj.schematic
    nets = sch.nets_detail()
    text = schmod.to_kicad_netlist(sch)
    out = None
    if args.get("save"):
        os.makedirs(OUT_DIR, exist_ok=True)
        out = os.path.join(OUT_DIR, f"{pid}.net")
        open(out, "w", encoding="utf-8").write(text)
    return _ok(project_id=pid, net_count=len(nets),
               nets={n["name"]: [f"{m['ref']}.{m['pin']}" for m in n["members"]] for n in nets},
               kicad_netlist=text, saved=out,
               message=f"网表：{len(nets)} 个网络" + (f"，已保存 {out}" if out else ""))


def t_sch_erc(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    res = proj.schematic.erc()
    return _ok(project_id=pid, **res, message=res["summary"])


def t_sch_render(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{pid}_sch.svg")
    svg = schmod.render_svg(proj.schematic, float(args.get("scale", 5)),
                            theme=str(args.get("theme", "dark")))
    open(path, "w", encoding="utf-8").write(svg)
    return _ok(project_id=pid, svg=path, message=f"原理图已渲染：{path}")


def t_sch_import(args: Dict[str, Any]) -> Dict[str, Any]:
    """整张导入原理图（网页编辑器 / 外部工具生成的 JSON）。"""
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    data = args.get("schematic")
    if not isinstance(data, dict) or "sheets" not in data:
        raise PCBError("schematic 必须是 {name, sheets:[...]} 结构的对象")
    proj.schematic = schmod.Schematic.from_dict(data)
    res = proj.schematic.erc()
    save_project(pid, proj)
    return _ok(project_id=pid, nets=len(proj.schematic.nets_detail()),
               erc_ok=res["ok"], erc_errors=res["error_count"],
               message=f"原理图已导入：{len(proj.schematic.components_with_footprint())} 个元件，"
                       f"{len(proj.schematic.nets_detail())} 个网络（ERC {'通过' if res['ok'] else '有错'}）")


def t_project_forward(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    dry_run = bool(args.get("dry_run", False))
    res = projmod.forward_annotate(proj,
                                   auto_place=bool(args.get("auto_place", True)),
                                   update_nets=bool(args.get("update_nets", True)),
                                   dry_run=dry_run,
                                   apply_ids=args.get("apply_ids"))
    if not dry_run:
        save_project(pid, proj)
    return _ok(project_id=pid, **res)


def t_sch_annotate(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    res = projmod.annotate(proj, start=int(args.get("start", 1)),
                           families=args.get("families"))
    save_project(pid, proj)
    return _ok(project_id=pid, **res)


def t_project_back(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    res = projmod.back_annotate(proj, args.get("renames") or {})
    save_project(pid, proj)
    return _ok(project_id=pid, **res)


def t_project_compare(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    res = projmod.compare(proj)
    return _ok(project_id=pid, **res, message=res["summary"])


def t_project_stats(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    sch = proj.schematic
    b = proj.board
    erc = sch.erc()
    drc = b.drc()
    return _ok(project_id=pid, name=proj.name,
               schematic=dict(components=len(sch.components_with_footprint()),
                              nets=len(sch.nets_detail()),
                              erc_ok=erc["ok"], erc_errors=erc["error_count"],
                              erc_warnings=erc["warning_count"]),
               pcb=dict(**b.stats(), drc_ok=drc["ok"], drc_errors=drc["error_count"]),
               consistency=projmod.compare(proj)["ok"],
               message=(f"项目 {proj.name}：原理图 {len(sch.components_with_footprint())} 元件 / "
                        f"{len(sch.nets_detail())} 网络（ERC {'通过' if erc['ok'] else '有错'}）；"
                        f"PCB {len(b.components)} 元件（DRC {'通过' if drc['ok'] else '有错'}）"))


# ---------------- 体检 / 布局 / EMC / 断言 / 制板闸门（v2.2，对标 dsh-kicad / dsh-ecad / dsh-eda-mcp） ----------------
def t_auto_place(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    res = b.auto_place(fit_board=bool(args.get("fit_board", False)),
                       margin=float(args.get("margin_mm", 5.0)),
                       clear_tracks=bool(args.get("clear_tracks", True)))
    save_board(bid, b)
    return _ok(board_id=bid, **res, message=res["note"])


def t_audit(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    currents = {str(k): float(v) for k, v in (args.get("currents") or {}).items()}
    res = b.audit(currents=currents, parallel_mm=float(args.get("parallel_mm", 15.0)))
    return _ok(board_id=bid, **res, message=res["summary"])


def t_layout_audit(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    res = b.layout_audit(decap_max_mm=float(args.get("decap_max_mm", 5.0)),
                         edge_max_mm=float(args.get("edge_max_mm", 6.0)))
    return _ok(board_id=bid, **res, message=res["summary"])


def t_route_audit(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    res = b.route_audit()
    return _ok(board_id=bid, **res, message=res["summary"])


def t_emc_check(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    currents = {str(k): float(v) for k, v in (args.get("currents") or {}).items()}
    res = b.emc_check(currents,
                      parallel_mm=float(args.get("parallel_mm", 15.0)),
                      xtalk_gap=float(args.get("xtalk_gap_mm", 0.35)))
    return _ok(board_id=bid, **res, message=res["summary"])


def t_set_net_widths(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    res = b.set_net_widths(float(args["width_mm"]),
                           [str(x) for x in (args.get("nets") or [])],
                           prefix_match=bool(args.get("prefix_match", False)))
    if res["changed"]:
        save_board(bid, b)
    return _ok(board_id=bid, **res, message=res["message"])


def t_check_design(args: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(args.get("project_id") or "main")
    proj = get_project(pid)
    checks = args.get("checks")
    used_saved = False
    if checks is None:
        if not proj.checks:
            raise PCBError("没有传入 checks，项目里也没有保存过断言。"
                           "先传 checks（led_current / resistance / capacitance / same_net 四类），"
                           "或之前用 save_spec=true 保存过")
        checks = proj.checks
        used_saved = True
    elif args.get("save_spec", False):
        proj.checks = [dict(c) for c in checks]
        save_project(pid, proj)
    res = proj.schematic.check_design(checks)
    return _ok(project_id=pid, used_saved=used_saved, **res, message=res["summary"])


def t_fab_export(args: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(args.get("board_id") or "main")
    b = get_board(bid)
    parity = None
    if _origin.get(bid) == "project" or bid in _proj_cache:
        try:
            parity = projmod.compare(get_project(bid))
        except Exception:
            parity = None
    out = str(args.get("out_dir") or os.path.join(OUT_DIR, f"{bid}_fab"))
    res = core.export_fab(b, out, force=bool(args.get("force", False)),
                          preset=args.get("preset"), parity=parity)
    if res.get("ok"):
        save_board(bid, b)
    msg = res.get("message") or res.get("error") or ""
    return _ok(board_id=bid, **res, message=msg)


def t_list_boards(args: Dict[str, Any]) -> Dict[str, Any]:
    items = list_boards()
    projs = []
    if os.path.isdir(PROJECTS_DIR):
        for fn in sorted(os.listdir(PROJECTS_DIR)):
            if fn.endswith(".json"):
                projs.append(dict(project_id=fn[:-5]))
    return _ok(count=len(items) + len(projs), boards=items, projects=projs,
               message=f"共 {len(items)} 块独立板、{len(projs)} 个项目")


TOOL_IMPL = {
    "pcb_create_board": t_create_board,
    "pcb_load_demo": t_load_demo,
    "pcb_list_footprints": t_list_footprints,
    "pcb_place_component": t_place,
    "pcb_move_component": t_move,
    "pcb_delete_component": t_delete,
    "pcb_set_nets": t_set_nets,
    "pcb_route_track": t_route,
    "pcb_add_via": t_via,
    "pcb_autoroute": t_autoroute,
    "pcb_run_drc": t_drc,
    "pcb_summary": t_summary,
    "pcb_render": t_render,
    "pcb_export": t_export,
    "pcb_import_kicad": t_import_kicad,
    "pcb_open_board": t_open,
    "pcb_list_boards": t_list_boards,
    "pcb_list_process": t_list_process,
    "pcb_set_process": t_set_process,
    "pcb_dfm_report": t_dfm,
    "pcb_set_netclass": t_set_netclass,
    "pcb_add_pour": t_add_pour,
    "pcb_add_teardrops": t_add_teardrops,
    "pcb_export_pick_place": t_export_pick_place,
    "pcb_sch_annotate": t_sch_annotate,
    "pcb_project_new": t_project_new,
    "pcb_project_open": t_project_open,
    "pcb_sch_list_symbols": t_sch_list_symbols,
    "pcb_sch_place": t_sch_place,
    "pcb_sch_move": t_sch_move,
    "pcb_sch_delete": t_sch_delete,
    "pcb_sch_wire": t_sch_wire,
    "pcb_sch_label": t_sch_label,
    "pcb_sch_power": t_sch_power,
    "pcb_sch_netlist": t_sch_netlist,
    "pcb_sch_erc": t_sch_erc,
    "pcb_sch_render": t_sch_render,
    "pcb_sch_import": t_sch_import,
    "pcb_project_forward": t_project_forward,
    "pcb_project_back": t_project_back,
    "pcb_project_compare": t_project_compare,
    "pcb_project_stats": t_project_stats,
    # v2.2 体检 / 布局 / EMC / 断言 / 制板闸门
    "pcb_auto_place": t_auto_place,
    "pcb_audit": t_audit,
    "pcb_layout_audit": t_layout_audit,
    "pcb_route_audit": t_route_audit,
    "pcb_emc_check": t_emc_check,
    "pcb_set_net_widths": t_set_net_widths,
    "pcb_check_design": t_check_design,
    "pcb_fab_export": t_fab_export,
}


def _schema(props: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return dict(type="object", properties=props, required=required,
                additionalProperties=False)


def _p(typ, desc, enum=None, default=None):
    d = dict(type=typ, description=desc)
    if enum:
        d["enum"] = enum
    if default is not None:
        d["default"] = default
    return d


_BOARD = _p("string", "板子 ID，默认 main（同一 ID 的多次调用会累积在同一块板上）", default="main")

TOOLS: List[Dict[str, Any]] = [
    dict(name="pcb_create_board",
         description="新建一块 PCB。设定板名、尺寸（毫米）与工艺规则。会覆盖同 ID 的板子。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             name=_p("string", "板名，如 esp32_led_board"),
             width_mm=_p("number", "板宽 mm", default=50),
             height_mm=_p("number", "板高 mm", default=40),
             min_clearance=_p("number", "最小铜间距 mm", default=0.15),
             min_track_width=_p("number", "最小线宽 mm", default=0.15),
         ), [])),
    dict(name="pcb_load_demo",
         description="载入内置示例板（QFP-32 + 排针 + 电阻电容 + LED，含网络），用于快速体验或作为模板。",
         inputSchema=_schema(dict(board_id=_BOARD), [])),
    dict(name="pcb_list_footprints",
         description="列出内置封装库（封装名、说明、外形尺寸、焊盘数）。放置元件前先查可用封装名。",
         inputSchema=_schema({}, [])),
    dict(name="pcb_place_component",
         description="在板上放置一个元件。可同时指定每个焊盘的网络（nets）。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             footprint=_p("string", "封装名，如 R_0805 / SOT-23 / SOIC-8 / DIP-8 / HDR-1x4 / QFP-32"),
             ref=_p("string", "位号，如 R1 / U1 / J1（不可重复）"),
             x_mm=_p("number", "元件中心 X（mm）"),
             y_mm=_p("number", "元件中心 Y（mm）"),
             rotation_deg=_p("number", "旋转角度（度，逆时针）", default=0),
             layer=_p("string", "所在层", enum=["F.Cu", "B.Cu"], default="F.Cu"),
             value=_p("string", "元件值/型号，如 10k、100nF、ESP32-S3"),
             nets=dict(type="object", description='焊盘网络映射，如 {"1":"3V3","2":"GND"}',
                       additionalProperties=dict(type="string"), default={}),
         ), ["footprint", "ref", "x_mm", "y_mm"])),
    dict(name="pcb_move_component",
         description="移动/旋转/翻面已放置的元件（只改给出的字段）。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             ref=_p("string", "位号"),
             x_mm=_p("number", "新的中心 X（mm）"),
             y_mm=_p("number", "新的中心 Y（mm）"),
             rotation_deg=_p("number", "新的角度"),
             layer=_p("string", "翻面", enum=["F.Cu", "B.Cu"]),
         ), ["ref"])),
    dict(name="pcb_delete_component",
         description="删除元件（按位号）。",
         inputSchema=_schema(dict(board_id=_BOARD, ref=_p("string", "位号")), ["ref"])),
    dict(name="pcb_set_nets",
         description="修改已有元件的焊盘网络（用于改连接关系，不动位置）。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             ref=_p("string", "位号"),
             nets=dict(type="object", description='焊盘网络映射，如 {"1":"GND"}',
                       additionalProperties=dict(type="string")),
         ), ["ref", "nets"])),
    dict(name="pcb_route_track",
         description="手工画走线：给出一串折线点（mm），生成同网络、同层的连线。适合精确控制。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             points=dict(type="array", description="折线点 [[x1,y1],[x2,y2],...]（mm）",
                         items=dict(type="array", items=dict(type="number"))),
             width_mm=_p("number", "线宽 mm", default=0.25),
             layer=_p("string", "层", enum=["F.Cu", "B.Cu"], default="F.Cu"),
             net=_p("string", "所属网络名（如 GND）", default=""),
         ), ["points"])),
    dict(name="pcb_add_via",
         description="添加过孔（连接正反两层）。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             x_mm=_p("number", "X（mm）"),
             y_mm=_p("number", "Y（mm）"),
             dia_mm=_p("number", "外径 mm", default=0.8),
             drill_mm=_p("number", "钻孔 mm", default=0.4),
             net=_p("string", "网络名", default=""),
         ), ["x_mm", "y_mm"])),
    dict(name="pcb_autoroute",
         description="自动布线：按网络自动生成走线（双层 A* 迷宫布线，支持打孔翻层）。完成后会顺带跑 DRC。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             nets=dict(type="array", description="只布这些网络（默认全部）",
                       items=dict(type="string")),
             width_mm=_p("number", "线宽 mm", default=0.25),
         ), [])),
    dict(name="pcb_run_drc",
         description="设计规则检查：线宽、铜间距、短路、板边距、网络连通性。返回错误清单与每条网络的连通情况。",
         inputSchema=_schema(dict(board_id=_BOARD), [])),
    dict(name="pcb_summary",
         description="板子概览：尺寸、元件、焊盘、走线总长、网络列表。",
         inputSchema=_schema(dict(board_id=_BOARD), [])),
    dict(name="pcb_render",
         description="把板子渲染成 SVG/HTML 预览图（按层着色），返回文件路径。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             scale=_p("number", "每毫米像素数", default=12),
             theme=_p("string", "主题", enum=["dark", "light"], default="dark"),
         ), [])),
    dict(name="pcb_export",
         description="导出制造文件：KiCad .kicad_pcb、Gerber（顶层/底层/丝印/板框）、Excellon 钻孔、BOM、网表、JSON、SVG。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             out_dir=_p("string", "输出目录（默认 ~/.pcbmt/out/<board>_export）"),
         ), [])),
    dict(name="pcb_import_kicad",
         description="导入已有的 KiCad .kicad_pcb 文件（给路径或直接给文件内容），转成可编辑板。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             path=_p("string", "kicad_pcb 文件路径"),
             content=_p("string", "kicad_pcb 文件文本内容（与 path 二选一）"),
         ), [])),
    dict(name="pcb_open_board",
         description="重新打开/查看已保存的板子（跨会话可用）。",
         inputSchema=_schema(dict(board_id=_BOARD), [])),
    dict(name="pcb_list_boards",
         description="列出本机已保存的所有板子。",
         inputSchema=_schema({}, [])),
    dict(name="pcb_list_process",
         description="列出内置制造工艺档位（嘉立创常规/高精/2oz/教学板）及各自的最小线宽、间距、孔径、环宽等参数。",
         inputSchema=_schema({}, [])),
    dict(name="pcb_set_process",
         description="切换制造工艺档位。切换后 DRC 会按新档位重新判定，并立即返回结果。做板前建议先切到目标工厂的档位。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             profile=_p("string", "工艺档位名", enum=["jlc_standard", "jlc_tight", "jlc_2oz", "prototype"]),
         ), ["profile"])),
    dict(name="pcb_dfm_report",
         description="生成 DFM 可制造性报告：把板子实际达到的最小线宽/间距/孔径/环宽/铜到板边，与工艺要求逐项对比，给出能否直接投产的结论。下单前必看。",
         inputSchema=_schema(dict(board_id=_BOARD), [])),
    dict(name="pcb_set_netclass",
         description="设置网络类（对齐立创的「网络类」）：给电源/地等一组网络单独规定线宽与间距，布线和 DRC 都会遵循。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             name=_p("string", "网络类名，如 Power / GND / USB"),
             nets=dict(type="array", description="属于该类的网络名（含前缀匹配，如 GND 会匹配 GND、AGND）",
                       items=dict(type="string")),
             width_mm=_p("number", "该类的推荐线宽 mm"),
             clearance_mm=_p("number", "该类与其他网络的最小间距 mm"),
         ), ["name"])),
    dict(name="pcb_add_pour",
         description="铺铜（对标嘉立创EDA「铺铜」）：在指定层铺一块网络铜，自动避让不同网络的铜和板框边，与网络不连通的孤岛自动移除。铺完后建议重跑 DRC。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             net=_p("string", "铺铜所属网络，通常 GND"),
             layer=_p("string", "铺铜层", enum=["F.Cu", "B.Cu"], default="F.Cu"),
             x0_mm=_p("number", "区域左上 X"), y0_mm=_p("number", "区域左上 Y"),
             x1_mm=_p("number", "区域右下 X"), y1_mm=_p("number", "区域右下 Y"),
             clearance=_p("number", "与其他铜的避让间距 mm", default=0.3),
             min_island=_p("number", "孤岛面积阈值 mm²", default=4.0),
         ), ["net", "x0_mm", "y0_mm", "x1_mm", "y1_mm"])),
    dict(name="pcb_add_teardrops",
         description="加泪滴：在走线与过孔（可选含焊盘）交接处生成三角形补铜，提高蚀刻可靠性。重复调用会先清空旧泪滴再重建。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             ratio=_p("number", "泪滴长度/孔盘直径 比", default=2.0),
             include_pads=_p("boolean", "是否也给焊盘加泪滴", default=False),
         ), [])),
    dict(name="pcb_export_pick_place",
         description="导出 SMT 坐标文件（嘉立创贴片格式 CSV：ID,Ref,Val,Package,Pos X,Pos Y,Rot,Side），贴片下单用。",
         inputSchema=_schema(dict(board_id=_BOARD), [])),

    # ---------------- 项目 / 原理图 ----------------
    dict(name="pcb_project_new",
         description="新建一个「项目」：同时包含原理图和 PCB，两者通过网表联动。画板子的正确起点。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             name=_p("string", "项目名"),
             width_mm=_p("number", "PCB 板宽 mm", default=80),
             height_mm=_p("number", "PCB 板高 mm", default=60),
             process=_p("string", "工艺档位", enum=["jlc_standard", "jlc_tight", "jlc_2oz", "prototype"],
                        default="jlc_standard"),
         ), [])),
    dict(name="pcb_project_open",
         description="打开已有项目，返回原理图/PCB/网络数量。",
         inputSchema=_schema(dict(project_id=_p("string", "项目 ID", default="main")), [])),
    dict(name="pcb_sch_list_symbols",
         description="列出原理图符号库（43 种：电阻电容电感二极管三极管MOS运放逻辑门电源连接器晶振开关IC方框等）。放符号前先查名字。",
         inputSchema=_schema({}, [])),
    dict(name="pcb_sch_place",
         description="在原理图上放置一个符号。必须同时给出封装（footprint），否则前向标注时无法生成 PCB 元件。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             symbol=_p("string", "符号名，如 R / C / LED / Q_NPN / OPAMP / IC_8 / CONN_4 / VCC"),
             ref=_p("string", "位号，如 R1 / U1 / J1"),
             x_mm=_p("number", "X（mm，不给则自动排布）"),
             y_mm=_p("number", "Y（mm，不给则自动排布）"),
             value=_p("string", "值/型号，如 10k / 100nF / ESP32"),
             footprint=_p("string", "PCB 封装名（须在封装库中），如 R_0805 / SOIC-8 / QFP-32"),
             rotation_deg=_p("number", "旋转角度", default=0),
             mirror=_p("boolean", "水平镜像", default=False),
         ), ["symbol", "ref"])),
    dict(name="pcb_sch_move",
         description="移动/旋转/镜像原理图里的元件（只改给出的字段）。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             ref=_p("string", "位号"),
             x_mm=_p("number", "新 X"), y_mm=_p("number", "新 Y"),
             rotation_deg=_p("number", "新角度"), mirror=_p("boolean", "是否镜像"),
         ), ["ref"])),
    dict(name="pcb_sch_delete",
         description="删除原理图元件（按位号）。",
         inputSchema=_schema(dict(project_id=_p("string", "项目 ID", default="main"),
                                  ref=_p("string", "位号")), ["ref"])),
    dict(name="pcb_sch_wire",
         description="画原理图导线（折线）。端点必须与引脚坐标重合（网格 1.27mm），才能连通。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             points=dict(type="array", description="折线点 [[x1,y1],[x2,y2],...]",
                         items=dict(type="array", items=dict(type="number"))),
         ), ["points"])),
    dict(name="pcb_sch_label",
         description="加网络标签。global_label=true 时为全局标签（跨页同名连接）。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             text=_p("string", "网络名，如 SDA / VOUT"),
             x_mm=_p("number", "X"), y_mm=_p("number", "Y"),
             global_label=_p("boolean", "是否全局标签", default=False),
         ), ["text", "x_mm", "y_mm"])),
    dict(name="pcb_sch_power",
         description="放置电源符号（VCC/GND）。电源名即网络名，自动全局连接（跨页）。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             net=_p("string", "电源网络名，如 VCC / 3V3 / GND / AGND"),
             x_mm=_p("number", "X"), y_mm=_p("number", "Y"),
             kind=_p("string", "符号形状", enum=["VCC", "GND"], default="VCC"),
         ), ["net", "x_mm", "y_mm"])),
    dict(name="pcb_sch_netlist",
         description="从原理图生成网表（网络 → 引脚列表），同时给出 KiCad .net 文本。这是与 PCB 同步的依据。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             save=_p("boolean", "是否把 .net 文件保存到磁盘", default=False),
         ), [])),
    dict(name="pcb_sch_erc",
         description="原理图电气规则检查：悬空引脚、单端网络、输出冲突、电源未接/电源短路、位号重复、缺封装、近似网络名。",
         inputSchema=_schema(dict(project_id=_p("string", "项目 ID", default="main")), [])),
    dict(name="pcb_sch_render",
         description="把原理图渲染成 SVG（带图框、符号、导线、标签），返回文件路径。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             scale=_p("number", "缩放", default=5),
             theme=_p("string", "主题", enum=["dark", "light"], default="dark"),
         ), [])),
    dict(name="pcb_sch_import",
         description="整张导入原理图（网页编辑器导出的 JSON，或外部工具生成）。导入后会立即跑 ERC。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             schematic=dict(type="object", description="原理图对象 {name, sheets:[...]}, 由原理图编辑器导出"),
         ), ["schematic"])),
    dict(name="pcb_project_forward",
         description="前向标注：原理图 → PCB。默认直接应用全部变更；dry_run=true 只返回「确认导入信息」式变更清单（每条带 id/kind/label）不落盘，再用 apply_ids 选择性应用。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             auto_place=_p("boolean", "自动放置新元件", default=True),
             update_nets=_p("boolean", "同时刷新已有元件的网络", default=True),
             dry_run=_p("boolean", "只预览变更清单，不做任何修改", default=False),
             apply_ids=dict(type="array", description="要应用的变更 id 列表（先 dry_run 获取），如 [\"c1\",\"c3\"]",
                            items=dict(type="string")),
         ), [])),
    dict(name="pcb_sch_annotate",
         description="批量重编号（对标嘉立创EDA「位号重排」）：按位置（先上后下、自左向右）重排 R/C/U/D 等位号，并同步引脚映射。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             start=_p("number", "起始编号", default=1),
             families=dict(type="array", description="只重排这些前缀，如 [\"R\",\"C\"]；缺省全部",
                           items=dict(type="string")),
         ), [])),
    dict(name="pcb_project_back",
         description="反向标注：PCB → 原理图。把 PCB 上改过的位号同步回原理图（renames 为 {旧: 新}）。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             renames=dict(type="object", description='位号改名映射，如 {"R1":"R10"}',
                          additionalProperties=dict(type="string")),
         ), [])),
    dict(name="pcb_project_compare",
         description="一致性对比：原理图与 PCB 的元件缺失/多余、网络不符、焊盘缺失、封装不符。交付前必跑。",
         inputSchema=_schema(dict(project_id=_p("string", "项目 ID", default="main")), [])),
    dict(name="pcb_project_stats",
         description="项目总览：原理图元件/网络/ERC 结果 + PCB 元件/DRC 结果 + 两者一致性。",
         inputSchema=_schema(dict(project_id=_p("string", "项目 ID", default="main")), [])),

    # ---------------- 体检 / 布局 / EMC / 断言 / 制板闸门（v2.2） ----------------
    dict(name="pcb_auto_place",
         description="自动布局（对标 KiCad 生态 auto_place）：连接器沿板底边贴边、IC 板中央网格排布、"
                     "晶振贴最近 IC、去耦电容贴其 IC 电源脚、其余小件按共用网络邻居就近，自动避让重叠。"
                     "默认先清空走线/过孔（布局变了旧走线必然悬空），布完局请重跑 pcb_autoroute。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             fit_board=_p("boolean", "按元件实际占位收缩板框（取整到 0.5mm）", default=False),
             margin_mm=_p("number", "元件距板边的留白 mm", default=5.0),
             clear_tracks=_p("boolean", "布局前清空走线/过孔/泪滴", default=True),
         ), [])),
    dict(name="pcb_audit",
         description="一次性只读体检（综合 DRC+DFM+布局+布线+EMC+连通性）：返回 sections 明细、"
                     "未连通网络清单和下单前 checklist。布线/铺铜/挪件之后跑一次，全绿再去导出。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             currents=dict(type="object", description="各网络电流（A），如 {\"VCC\":0.5,\"MOTOR\":1.2}；未声明的电源网络按 0.5A 估算",
                           additionalProperties=dict(type="number"), default={}),
             parallel_mm=_p("number", "串扰扫描的平行长度阈值 mm", default=15.0),
         ), [])),
    dict(name="pcb_layout_audit",
         description="布局体检：元件本体重叠、去耦电容离 IC 电源脚太远、连接器没贴边、晶振离 IC 太远。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             decap_max_mm=_p("number", "去耦电容到 IC 电源焊盘的距离上限 mm", default=5.0),
             edge_max_mm=_p("number", "连接器到板边的距离上限 mm", default=6.0),
         ), [])),
    dict(name="pcb_route_audit",
         description="布线体检：异网走线交叉（=短路）、同网自交、直角/锐角折返、单网过孔数过多、"
                     "连续短段碎片，并给出每网络走线总长。",
         inputSchema=_schema(dict(board_id=_BOARD), [])),
    dict(name="pcb_emc_check",
         description="EMC 基础检查：按 IPC-2221 校核电源网络载流线宽（currents 声明各网电流，未声明按 0.5A 估算）、"
                     "平行走线串扰、差分对间距提示、回流路径（铺铜）建议。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             currents=dict(type="object", description="各网络电流（A），如 {\"VCC\":0.5,\"VBAT\":1.5}",
                           additionalProperties=dict(type="number"), default={}),
             parallel_mm=_p("number", "平行长度阈值 mm（超过则报串扰风险）", default=15.0),
             xtalk_gap_mm=_p("number", "平行间距阈值 mm（小于则计入串扰）", default=0.35),
         ), [])),
    dict(name="pcb_set_net_widths",
         description="按网络批量修改已有走线的线宽（电源/GND 一键加粗，对标 eda_pcb_set_net_track_width）。"
                     "prefix_match=true 时按前缀匹配（GND 匹配 GND/DGND/AGND）。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             width_mm=_p("number", "目标线宽 mm（不得低于工艺下限）"),
             nets=dict(type="array", description="网络名列表，如 [\"GND\",\"VCC\"]",
                       items=dict(type="string")),
             prefix_match=_p("boolean", "按前缀匹配网络名", default=False),
         ), ["width_mm", "nets"])),
    dict(name="pcb_check_design",
         description="原理图设计断言检查（对标 dsh-kicad check_design）：把需求写成数值断言，由网表+元件值判定，"
                     "无法验证不算通过。四类断言：led_current（LED 电流）、resistance（两网间电阻范围，如上拉）、"
                     "capacitance（两网间电容合计，如去耦容量）、same_net（指定引脚必须共网）。"
                     "save_spec=true 时把断言存进项目，之后改动原理图可直接重跑。",
         inputSchema=_schema(dict(
             project_id=_p("string", "项目 ID", default="main"),
             checks=dict(type="array",
                         description=("断言列表，如 [{\"kind\":\"led_current\",\"led\":\"D1\",\"min\":0.002,\"max\":0.02,"
                                      "\"rail\":\"VCC\",\"rail_voltage\":3.3}]；min/max 支持数值或 SI 字符串（\"10k\"）"),
                         items=dict(type="object")),
             save_spec=_p("boolean", "把 checks 保存到项目（之后可空参重跑）", default=False),
         ), [])),
    dict(name="pcb_fab_export",
         description="导出制板交付包（带闸门，对标 dsh-kicad export_fab）：DRC 有错 / 网络未连通 / DFM 超工艺下限 / "
                     "（项目模式）一致性未过 → 拒绝导出并列出原因；force=true 可强制。导出 Gerber/钻孔/BOM/坐标/网表，"
                     "生成含 sha256 的 manifest.json 并打 zip。",
         inputSchema=_schema(dict(
             board_id=_BOARD,
             out_dir=_p("string", "输出目录（默认 ~/.pcbmt/out/<board>_fab）"),
             preset=_p("string", "导出前套用的工艺档位", enum=["jlc_standard", "jlc_tight", "jlc_2oz", "prototype"]),
             force=_p("boolean", "闸门未过也强制导出（结果会注明，不可直接下单）", default=False),
         ), [])),
]

TOOL_MAP = {t["name"]: t for t in TOOLS}


def dispatch(name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """执行一个工具，永远返回可 JSON 序列化的 dict。"""
    args = args or {}
    impl = TOOL_IMPL.get(name)
    if impl is None:
        return dict(ok=False, error=f"未知工具 {name!r}，可用：{', '.join(TOOL_MAP)}")
    try:
        return impl(args)
    except PCBError as e:
        return dict(ok=False, error=str(e))
    except TypeError as e:
        return dict(ok=False, error=f"参数不合法：{e}")
    except Exception as e:  # 兜底，避免模型侧崩溃
        return dict(ok=False, error=f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    # 简单命令行自测：python3 toolapi.py <tool> '<json args>'
    nm = sys.argv[1] if len(sys.argv) > 1 else "pcb_list_footprints"
    ar = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(json.dumps(dispatch(nm, ar), ensure_ascii=False, indent=2))
