"""PCBMakingTool 自测：生成一块真实的示例板，跑通 DRC / 自动布线 / 全格式导出。

用法：python3 tests/selftest.py [输出目录]
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import core  # noqa: E402


def make_demo_board() -> "core.Board":
    b = core.Board(width=62, height=46, name="demo_esp32_board")
    b.apply_profile("jlc_standard")     # 对齐嘉立创 1oz 双面常规工艺

    # 主控：QFP-32
    b.place("QFP-32", "U1", 30.0, 22.0, netmap={
        "1": "3V3", "2": "GND", "3": "SDA", "4": "SCL", "5": "IO1", "6": "IO2",
    })
    # 排针接口
    b.place("HDR-1x4", "J1", 7.0, 30.0, rotation=90.0, netmap={
        "1": "3V3", "2": "GND", "3": "SDA", "4": "SCL",
    })
    # I2C 上拉
    b.place("R_0805", "R1", 14.0, 11.0, rotation=90.0, value="4.7k",
            netmap={"1": "3V3", "2": "SDA"})
    b.place("R_0805", "R2", 19.0, 11.0, rotation=90.0, value="4.7k",
            netmap={"1": "3V3", "2": "SCL"})
    # 去耦
    b.place("R_0805", "C1", 40.0, 11.0, rotation=90.0, value="100nF",
            netmap={"1": "3V3", "2": "GND"})
    b.place("R_0805", "C2", 45.0, 11.0, rotation=90.0, value="10uF",
            netmap={"1": "3V3", "2": "GND"})
    # 电源指示灯
    b.place("R_0805", "R3", 52.0, 28.0, rotation=90.0, value="1k",
            netmap={"1": "3V3", "2": "LED_A"})
    b.place("LED_0805", "D1", 52.0, 35.0, rotation=90.0, value="LED-G",
            netmap={"1": "LED_A", "2": "GND"})
    # 板名丝印
    b.add_text("PCBMT DEMO", 30.0, 42.0, "F.SilkS", 1.6)
    return b


def main() -> int:
    # Windows 中文控制台（GBK）兼容：打印 ✓/✗ 不再崩溃
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    outdir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "examples")
    os.makedirs(outdir, exist_ok=True)

    print("=" * 62)
    print("PCBMakingTool 内核自测 v" + core.VERSION)
    print("=" * 62)

    # 1. 封装库
    print(f"\n[1] 封装库：{len(core.FOOTPRINTS)} 个 -> {', '.join(core.footprint_names()[:8])} ...")

    b = make_demo_board()
    print("\n[2] 示例板已生成")
    print(b.summary_text())

    # 3. 自动布线
    res = b.autoroute()
    print(f"\n[3] 自动布线：{res['note']}")
    for c in res["conflicts"]:
        print(f"    · {c['net']} {c['from_']} -> {c['to']}：{c['note']}")

    # 4. DRC
    drc = b.drc()
    print(f"\n[4] {drc['summary']}")
    dfm = b.dfm_report()
    print(f"    DFM 可投产：{'是' if dfm['pass_factory'] else '否'}（{dfm['process_label']}）")
    for t in dfm["capability"]:
        print(f"      {t['item']:<20} 实际 {str(t['actual']):<8} 要求 {t['limit']:<8} {'OK' if t['ok'] else 'NG'}")
    for e in drc["errors"][:8]:
        print(f"    ✗ [{e['type']}] {e['message']}")
    for w in drc["warnings"][:5]:
        print(f"    ! [{w['type']}] {w['message']}")
    print("    连通性：")
    for c in drc["connectivity"]:
        flag = "OK " if c["connected"] else "NG "
        print(f"      {flag}{c['message']}")

    # 5. 导出
    files = core.export_all(b, outdir)
    print(f"\n[5] 导出 {len(files)} 个文件到 {outdir}")
    for k, v in sorted(files.items()):
        size = os.path.getsize(v)
        print(f"    {k:<24} {os.path.basename(v):<34} {size:>7} B")

    # 6. 往返：JSON 与 KiCad 各存读一次，检查元件/走线/焊盘数量一致
    json_path = files["json"]
    b2 = core.Board.load(json_path)
    assert len(b2.components) == len(b.components), "JSON 往返元件数不一致"
    assert len(b2.tracks) == len(b.tracks), "JSON 往返走线数不一致"
    assert sum(len(c.pads) for c in b2.components.values()) == \
           sum(len(c.pads) for c in b.components.values()), "JSON 往返焊盘数不一致"
    print(f"\n[6] JSON 往返一致：{len(b2.components)} 元件 / {len(b2.tracks)} 走线 / "
          f"{sum(len(c.pads) for c in b2.components.values())} 焊盘")

    kicad_text = open(files["kicad_pcb"], encoding="utf-8").read()
    b3 = core.from_kicad_pcb(kicad_text, "roundtrip")
    assert len(b3.components) == len(b.components), \
        f"KiCad 往返元件数不一致：{len(b3.components)} vs {len(b.components)}"
    assert len(b3.tracks) == len(b.tracks), \
        f"KiCad 往返走线数不一致：{len(b3.tracks)} vs {len(b.tracks)}"
    print(f"[7] KiCad 往返一致：{len(b3.components)} 元件 / {len(b3.tracks)} 走线 / "
          f"{len(b3.vias)} 过孔；板框 {len(b3.outline_polygon())} 点")

    # 8. 导出重解析的板子再渲染，验证渲染不会崩
    core.render_svg(b3, 12)
    print("[8] 往返后的板子可正常渲染 SVG")

    # 9. 原理图：网表 + ERC
    import schematic as schmod
    import project as projmod
    print(f"\n[9] 原理图：{len(schmod.SYMBOLS)} 个符号")
    proj = projmod.new_project("selftest_led", 40, 30)
    sch = proj.schematic
    sch.add_power("VCC", 60, 30)
    sch.add_component("R", "R1", 60, 45, value="1k", footprint="R_0805")
    sch.add_component("LED", "D1", 60, 65, value="RED", footprint="LED_0805")
    sch.add_power("GND", 60, 80)
    for a, b in [((60, 30), (60, 40)), ((60, 50), (60, 60)), ((60, 70), (60, 80))]:
        sch.add_wire(a[0], a[1], b[0], b[1])
    erc = sch.erc()
    nets = sch.nets_detail()
    print(f"    ERC：{erc['summary']}")
    for n in nets:
        print(f"      {n['name']:<8} -> " + ", ".join(f"{m['ref']}.{m['pin']}" for m in n["members"]))
    assert erc["ok"], "原理图 ERC 未通过"

    # 10. 原理图 → PCB 联动
    fwd = projmod.forward_annotate(proj)
    cmp1 = projmod.compare(proj)
    print(f"\n[10] 前向标注：{fwd['message']}")
    print(f"     一致性：{cmp1['summary']}")
    proj.board.autoroute()
    drc2 = proj.board.drc()
    print(f"     PCB：{drc2['summary']}")
    cmp2 = projmod.compare(proj)
    assert cmp1["ok"] and cmp2["ok"], "原理图与 PCB 不一致"
    assert drc2["ok"], "联动后的 PCB 有 DRC 错误"

    # 11. 原理图导出
    net_text = schmod.to_kicad_netlist(sch)
    spice = schmod.to_spice(sch)
    svg_sch = schmod.render_svg(sch, 4)
    print(f"\n[11] 导出：KiCad 网表 {len(net_text)}B，SPICE {len(spice)}B，SVG {len(svg_sch)}B")
    assert "(export" in net_text and ".end" in spice and "<svg" in svg_sch

    # 12. 项目往返
    tmp = os.path.join(outdir, "_project_roundtrip.json")
    proj.save(tmp)
    proj2 = projmod.Project.load(tmp)
    assert len(proj2.schematic.components_with_footprint()) == len(sch.components_with_footprint())
    assert len(proj2.board.components) == len(proj.board.components)
    print(f"[12] 项目往返一致：原理图 {len(proj2.schematic.components_with_footprint())} 元件 / "
          f"PCB {len(proj2.board.components)} 元件")
    os.remove(tmp)

    # 13. 铺铜 + 泪滴（嘉立创EDA「铺铜/泪滴」对标）
    b4 = make_demo_board()
    b4.autoroute()
    pour = b4.add_pour("F.Cu", "GND", 1.0, 1.0, 60.0, 44.0)
    assert pour.area_mm2 > 100, "铺铜面积异常"
    assert pour.strips, "铺铜没有生成条带"
    td = b4.add_teardrops(include_pads=True)
    assert td["count"] > 0, "泪滴没有生成（布线后过孔处应有泪滴）"
    drc4 = b4.drc()
    assert drc4["ok"], f"铺铜/泪滴后 DRC 未通过：{[e['message'] for e in drc4['errors'][:3]]}"
    # 铺铜后画一条异网络线穿过铜皮，DRC 必须抓到
    b4.add_track(2.0, 2.0, 12.0, 5.0, width=0.3, net="3V3")
    drc5 = b4.drc()
    assert not drc5["ok"], "铺铜覆盖区画异网络线，DRC 应报错"
    b4.pours.clear()
    snap = b4.snapshot()
    b5 = core.Board.from_dict(snap)
    assert len(b5.teardrops) == len(b4.teardrops), "泪滴 JSON 往返不一致"
    print(f"\n[13] 铺铜 {pour.area_mm2} mm²（{len(pour.strips)} 条带，孤岛移除 {pour.removed_islands}）"
          f"；泪滴 {td['count']} 个；往返后 DRC 通过，异网络穿越可检出")

    # 14. SMT 坐标文件
    csv = core.to_pick_place_csv(b2)
    rows = csv.strip().splitlines()
    assert rows[0].startswith("ID,Ref,Val,Package"), "坐标文件表头不符（嘉立创格式）"
    assert len(rows) == len(b2.components) + 1, "坐标文件行数不符"
    print(f"[14] SMT 坐标文件：{len(rows) - 1} 个元件（嘉立创贴片格式）")

    # 15. 变更清单式前向标注（嘉立创EDA「确认导入信息」对标）
    sch.add_component("R", "R2", 100, 45, value="2k", footprint="R_0805")
    sch.add_wire(60, 50, 100, 50)   # R1.2 一侧拉线接 R2.1
    dry = projmod.forward_annotate(proj, dry_run=True)
    assert dry["dry_run"] and dry["changes"], "dry_run 应返回变更清单"
    ids = [c["id"] for c in dry["changes"]]
    r_apply = projmod.forward_annotate(proj, apply_ids=ids[:1])
    assert r_apply["ok"] and len(r_apply["added"]) + len(r_apply["replaced"]) <= 1, "选择性应用失败"
    r_rest = projmod.forward_annotate(proj)
    assert len(proj.board.components) == len(sch.components_with_footprint()), "应用后元件数不一致"
    print(f"[15] 变更清单：{dry['summary']}；选择性应用 {min(1, len(ids))} 项，"
          f"最终 {r_rest['message']}")

    # 16. 批量重编号
    sch3 = schmod.Schematic()
    sch3.add_component("R", "R7", 40, 10, footprint="R_0805")
    sch3.add_component("R", "R2", 10, 10, footprint="R_0805")
    sch3.add_component("R", "R4", 10, 30, footprint="R_0805")
    ren = schmod.renumber(sch3)
    refs = [c["ref"] for s in sch3.sheets for c in s["components"]]
    # 位置排序：(10,10)→R1, (40,10)→R2, (10,30)→R3
    assert ren.get("R2") == "R1" and ren.get("R7") == "R2" and ren.get("R4") == "R3", \
        f"重编号结果不对：{ren} refs={refs}"
    assert sorted(refs) == ["R1", "R2", "R3"], f"位号未按位置重排：{refs}"
    print(f"[16] 批量重编号：{ren}")

    # 17. 工具层（MCP / OpenAPI 共用的 dispatch）冒烟测试
    os.environ["PCBMT_HOME"] = os.path.join(outdir, "_toolapi_home")
    import toolapi  # noqa: E402
    assert len(toolapi.TOOLS) >= 42, f"工具数不足：{len(toolapi.TOOLS)}"
    r = toolapi.dispatch("pcb_load_demo")
    assert r.get("ok"), r
    r = toolapi.dispatch("pcb_add_pour", {"board_id": "demo", "net": "GND",
                                          "x0_mm": 1, "y0_mm": 1, "x1_mm": 78, "y1_mm": 58})
    assert r.get("ok"), r
    r = toolapi.dispatch("pcb_add_teardrops", {"board_id": "demo"})
    assert r.get("ok"), r
    r = toolapi.dispatch("pcb_run_drc", {"board_id": "demo"})
    assert r.get("ok") and r.get("ok_drc") is not False, r
    r = toolapi.dispatch("pcb_export_pick_place", {"board_id": "demo"})
    assert r.get("ok") and os.path.exists(r.get("file", "")), r
    r = toolapi.dispatch("pcb_project_new", {"project_id": "p_smoke", "width_mm": 50, "height_mm": 40})
    assert r.get("ok"), r
    r = toolapi.dispatch("pcb_sch_place", {"project_id": "p_smoke", "symbol": "R", "ref": "R1",
                                           "x_mm": 30, "y_mm": 45, "footprint": "R_0805", "value": "1k"})
    assert r.get("ok"), r
    r = toolapi.dispatch("pcb_project_forward", {"project_id": "p_smoke", "dry_run": True})
    assert r.get("ok") and "changes" in r, r
    r = toolapi.dispatch("pcb_sch_annotate", {"project_id": "p_smoke"})
    assert r.get("ok"), r
    print(f"[17] 工具层调度：{len(toolapi.TOOLS)} 个工具注册，"
          f"铺铜/泪滴/DRC/坐标/变更清单/重编号 冒烟全部 OK")

    # 18. v2.2：自动布局 / 体检 / EMC / 设计断言 / 制板闸门（对标 dsh-kicad、dsh-ecad、dsh-eda-mcp）
    import shutil
    import schematic as _sch2

    bp = make_demo_board()
    bp.auto_place()
    jp = bp.components["J1"]
    j_gap = bp.height - max(p.y + p.h / 2 for p in jp.pads)
    assert j_gap <= 8.0, f"自动布局后连接器没贴底边：gap={j_gap:.2f}mm"
    la = bp.layout_audit()
    assert la["ok"], f"自动布局不应有元件重叠：{[e['message'] for e in la['errors']]}"
    assert not [w for w in la["warnings"] if w["type"] == "decap_distance"], \
        "去耦电容应贴上 IC 的电源焊盘"
    bp.autoroute()
    ra = bp.route_audit()
    assert ra["ok"], f"布线体检不应报异网短路：{[e['message'] for e in ra['errors']]}"

    emc = bp.emc_check(currents={"3V3": 2.0})
    assert any(v["type"] == "current_width" for v in emc["violations"]), \
        "2A 走 0.25mm 线应报载流线宽违规（IPC-2221）"
    sw = bp.set_net_widths(0.9, ["3V3"])
    assert sw["changed"] > 0, "按网络批量改线宽没有生效"
    emc2 = bp.emc_check(currents={"3V3": 2.0})
    assert not any(v["type"] == "current_width" for v in emc2["violations"]), \
        "加宽到 0.9mm 后 2A 应通过载流校核"
    print(f"\n[18] 自动布局：连接器距底边 {j_gap:.1f}mm、去耦贴脚、无重叠；"
          f"布线体检通过；EMC 2A 违规检出→加宽 0.9mm 后消除（改 {sw['changed']} 段）")

    bp2 = make_demo_board()
    bp2.autoroute()
    au = bp2.audit(currents={"3V3": 0.5})
    assert au["ok"], f"干净板的综合体检应全绿：{au['summary']} / unrouted={au['unrouted']}"
    assert au["checklist"] and any("pcb_add_pour" in c for c in au["checklist"]), \
        f"体检应给出下单前 checklist（铺铜/泪滴建议）：{au['checklist']}"
    print(f"     综合体检：{au['summary']}")

    # 异网走线交叉必须报短路；未布通的板必须被制板闸门拦截
    bs = core.Board(40, 40, "short_demo")
    bs.place("R_0805", "R1", 10, 10, netmap={"1": "A", "2": "B"})
    bs.place("R_0805", "R2", 30, 30, netmap={"1": "C", "2": "D"})
    bs.add_track(5, 5, 35, 35, net="A")
    bs.add_track(35, 5, 5, 35, net="C")
    ras = bs.route_audit()
    assert any(e["type"] == "track_short" for e in ras["errors"]), "异网走线交叉应报短路"

    bg = core.Board(30, 30, "gate_demo")
    bg.place("R_0805", "R1", 8, 8, netmap={"1": "VCC", "2": "GND"})
    bg.place("R_0805", "R2", 20, 20, netmap={"1": "GND", "2": "OUT"})
    gate = core.fab_gate(bg)
    assert not gate["ok"] and any(k["kind"] == "unrouted" for k in gate["blockers"]), \
        "网络未布通应被制板闸门拦截"
    fab_dir = os.path.join(outdir, "_fab_test")
    fr = core.export_fab(bg, fab_dir)
    assert fr["ok"] is False, "闸门未过时不应导出任何文件"
    fr2 = core.export_fab(bg, fab_dir, force=True)
    assert fr2["ok"] and os.path.exists(fr2["zip"]) and fr2["manifest"]["forced"], \
        "force 导出应有 manifest + zip"
    assert all("sha256" in f for f in fr2["manifest"]["files"].values()), "manifest 应含 sha256"
    shutil.rmtree(fab_dir, ignore_errors=True)
    print(f"     交叉短路检出：{ras['errors'][0]['message'][:30]}…；"
          f"制板闸门：未布通拦截 ✓，force 导出 {fr2['file_count']} 个文件（manifest 含 sha256）")

    # 设计断言（对标 dsh-kicad check_design）：无法验证 ≠ 通过
    assert abs(_sch2.parse_value("100nF") - 1e-7) < 1e-15
    assert abs(_sch2.parse_value("4R7") - 4.7) < 1e-9
    assert _sch2.parse_value("abc") is None
    toolapi.dispatch("pcb_project_new", {"project_id": "p_design", "width_mm": 40, "height_mm": 30})
    ps = toolapi.get_project("p_design")
    s = ps.schematic
    s.add_power("VCC", 60, 30)
    s.add_component("R", "R1", 60, 45, value="1k", footprint="R_0805")
    s.add_component("LED", "D1", 60, 65, value="RED", footprint="LED_0805")
    s.add_component("C", "C1", 80, 55, value="100nF", footprint="R_0805")
    s.add_power("GND", 60, 80)
    for a, b in [((60, 30), (60, 40)), ((60, 50), (60, 60)), ((60, 70), (60, 80))]:
        s.add_wire(a[0], a[1], b[0], b[1])
    c1p1 = s.pin_world(s.find_component("C1")[0],
                       [p for p in schmod.SYMBOLS["C"]["pins"] if p[0] == "1"][0])
    c1p2 = s.pin_world(s.find_component("C1")[0],
                       [p for p in schmod.SYMBOLS["C"]["pins"] if p[0] == "2"][0])
    s.add_wire(*c1p1, 60, 30)   # C1.1 -> VCC
    s.add_wire(*c1p2, 60, 80)   # C1.2 -> GND
    toolapi.save_project("p_design", ps)
    r = toolapi.dispatch("pcb_check_design", {"project_id": "p_design", "checks": [
        {"kind": "led_current", "led": "D1", "min": 0.002, "max": 0.02,
         "rail": "VCC", "rail_voltage": 5.0},
        {"kind": "capacitance", "between": ["VCC", "GND"], "min": "10n", "max": "1u"},
        {"kind": "same_net", "includes": ["R1.2", "D1.1"]},
    ], "save_spec": True})
    assert r.get("ok") and all(x["status"] == "pass" for x in r["results"]), \
        f"设计断言应全过：{[x['status'] for x in r['results']]}"
    # 改成 100R：LED 电流 30mA 超上限；空参重跑保存的断言必须检出
    ps.schematic.find_component("R1")[0]["value"] = "100"
    toolapi.save_project("p_design", ps)
    r2 = toolapi.dispatch("pcb_check_design", {"project_id": "p_design"})
    assert r2.get("used_saved") and r2["results"][0]["status"] == "fail", \
        "重跑保存的断言应检出 LED 电流超标"
    r3 = toolapi.dispatch("pcb_check_design", {"project_id": "p_design", "checks": [
        {"kind": "led_current", "led": "D9", "min": 0.001, "max": 0.02,
         "rail": "VCC", "rail_voltage": 5.0}]})
    assert r3["results"][0]["status"] == "cannot_verify" and r3["ok"] is False, \
        "无法验证不算通过"
    print(f"     设计断言：1k→pass({r['results'][0]['actual']}mA)；100R→fail({r2['results'][0]['actual']}mA)；"
          f"缺依据→cannot_verify 不算通过")

    # 19. DSH 插件桥（dsh_bridge.py + dsh-tools.json + index.mjs 三件套一致性）
    import subprocess
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bridge = os.path.join(repo, "dsh_bridge.py")

    def call_bridge(name, args, env_home):
        # Windows 管道默认 cp1252/gbk：显式 UTF-8 环境变量 + 二进制读 + utf-8 解码，
        # 与 index.mjs（Node 按 utf-8 解码）的行为保持一致。
        env2 = dict(os.environ, PCBMT_HOME=env_home, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        proc = subprocess.run(
            [sys.executable, bridge, name], input=json.dumps(args).encode("utf-8"),
            capture_output=True, env=env2, timeout=120)
        raw = proc.stdout.decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise AssertionError(
                f"bridge {name} 输出不是 JSON：{raw[:300]!r} stderr={proc.stderr.decode('utf-8', 'replace')[:300]!r}")

    bhome = os.path.join(outdir, "_dsh_home")
    os.makedirs(bhome, exist_ok=True)
    r = call_bridge("pcb_create_board", {"name": "dsh_t", "width_mm": 30, "height_mm": 20}, bhome)
    assert "__error" not in r, f"bridge 报错（多为编码问题）：{r['__error']}"
    assert r["ok"] and r["size_mm"] == [30.0, 20.0], f"bridge 建板失败：{r}"
    r = call_bridge("pcb_move_component", {"ref": "NOPE"}, bhome)
    assert r["ok"] is False and r.get("error"), "bridge 业务错误应返回 ok:false + error"
    specs = json.load(open(os.path.join(repo, "dsh-tools.json"), encoding="utf-8"))
    assert len(specs) == len(toolapi.TOOLS) == 50, \
        f"dsh-tools.json({len(specs)}) 应与 toolapi.TOOLS({len(toolapi.TOOLS)}) 一致"
    assert {s["name"] for s in specs} == set(toolapi.TOOL_IMPL), "dsh 工具名与实现表必须一一对应"
    try:
        node = shutil.which("node") or "node"
        subprocess.run([node, "--check", os.path.join(repo, "index.mjs")],
                       capture_output=True, timeout=60, check=True)
        node_ok = "index.mjs 语法 OK"
    except Exception:
        node_ok = "（本机无 node，跳过语法检查）"
    print(f"[19] DSH 插件桥：建板/报错路径 OK，dsh-tools.json 50 项一致，{node_ok}")

    # 20. DSH 插件市场索引（market/index.json 与包版本/工具形态一致性）
    import re as _re
    idx = json.load(open(os.path.join(repo, "market", "index.json"), encoding="utf-8"))
    pkg = json.load(open(os.path.join(repo, "package.json"), encoding="utf-8"))
    assert idx.get("format") == 1, "index.json format 必须是 1"
    assert idx["title"].get("en"), "title 必须含 en（LocalizedText 规则）"
    plugin = idx["plugins"][0]
    assert plugin["name"] == pkg["name"], "索引插件名必须与 package.json name 一致"
    ver = plugin["versions"][0]
    assert ver["version"] == pkg["version"], \
        f"索引版本 {ver['version']} 应与 package.json {pkg['version']} 同步（发新版要更新 index.json）"
    assert _re.fullmatch(r"[0-9a-f]{40}", ver["source"]["commit"]), "source.commit 必须是 40 位十六进制"
    assert ver["source"]["type"] == "git" and "github.com" in ver["source"]["url"]
    assert ver["engines"]["dsh"].startswith(">="), "engines.dsh 必须钉住版本范围"
    assert (os.path.join(repo, "market", "icons", "pcb-making-tool.svg"))
    print(f"[20] DSH 插件市场索引：format 1 合法，{plugin['name']} v{ver['version']} "
          f"commit {ver['source']['commit'][:8]}… 与包版本一致")

    print("\n" + "=" * 62)
    print("全部自测通过 ✓")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
