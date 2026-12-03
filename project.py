"""
PCBMT Project Layer —— 原理图 ↔ PCB 联动
=========================================
商业级 EDA 的核心是「一份设计，两处视图」：

  * 原理图是**逻辑真相**：网络、连接关系由它定义
  * PCB 是**物理实现**：元件摆放、走线由它决定
  * 两者通过 **前向标注 / 反向标注 / 一致性对比** 保持同步

本模块提供：
  Project          项目容器（schematic + board + 引脚映射）
  forward_annotate 原理图 → PCB：补元件、刷网络
  back_annotate    PCB → 原理图：位号变更回写
  compare          一致性对比：缺元件 / 多元件 / 网络不一致
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple

import core
from core import Board, PCBError
from schematic import Schematic, SchError


PROJECT_VERSION = "2.3.0"


class Project:
    def __init__(self, name: str = "project"):
        self.name = name
        self.schematic = Schematic(name + "_sch")
        self.board = Board(80.0, 60.0, name + "_pcb")
        # ref -> {符号引脚号: 封装焊盘号 或 [焊盘号...]}
        self.pin_maps: Dict[str, Dict[str, Any]] = {}
        # 设计断言（pcb_check_design 保存的需求，前向标注后可重跑）
        self.checks: List[Dict[str, Any]] = []
        self.meta: Dict[str, Any] = {}

    # ---------------- 存取 ----------------
    def to_dict(self) -> Dict[str, Any]:
        return dict(name=self.name, version=PROJECT_VERSION,
                    schematic=self.schematic.to_dict(),
                    board=self.board.to_dict(),
                    pin_maps=self.pin_maps, checks=self.checks, meta=self.meta)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Project":
        p = cls(data.get("name", "project"))
        p.schematic = Schematic.from_dict(data.get("schematic", {}))
        p.board = Board.from_dict(data.get("board", {}))
        p.pin_maps = data.get("pin_maps", {})
        p.checks = data.get("checks", []) or []
        p.meta = data.get("meta", {})
        return p

    def save(self, path: str) -> str:
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        return path

    @classmethod
    def load(cls, path: str) -> "Project":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    # ---------------- 引脚映射 ----------------
    def pin_map_for(self, ref: str) -> Dict[str, str]:
        """把 {符号引脚: 焊盘或焊盘列表} 展开成 {焊盘号: 符号引脚}。"""
        raw = self.pin_maps.get(ref) or {}
        inv: Dict[str, str] = {}
        for sym_pin, pad in raw.items():
            if isinstance(pad, (list, tuple)):
                for p in pad:
                    inv[str(p)] = str(sym_pin)
            else:
                inv[str(pad)] = str(sym_pin)
        return inv


# --------------------------------------------------------------------------
# 自动放置
# --------------------------------------------------------------------------
def _bbox(board: Board, ref: str) -> Optional[Tuple[float, float, float, float]]:
    comp = board.components.get(ref)
    if not comp:
        return None
    info = core.FOOTPRINTS.get(comp.footprint)
    if not info:
        return None
    bw, bh = info["body"]
    return comp.x - bw / 2, comp.y - bh / 2, bw, bh


def find_free_spot(board: Board, footprint: str, step: float = 4.0,
                   planned: Optional[List[Tuple[float, float, float, float]]] = None
                   ) -> Tuple[float, float]:
    """在板内找一个不与现有元件重叠的位置（左上起扫描）。

    planned: 本轮前向标注里已分配的 (x, y, bw, bh) 虚拟占位，
    保证一次导入多个新元件时不会算出同一个位置。
    """
    info = core.footprint_info(footprint)
    bw, bh = info["body"]
    boxes = [b for b in (_bbox(board, r) for r in board.components) if b]
    if planned:
        boxes = boxes + [(px - pbw / 2, py - pbh / 2, pbw, pbh)
                         for (px, py, pbw, pbh) in planned]
    margin = 3.0
    x = margin + bw / 2
    while x <= board.width - margin - bw / 2:
        y = margin + bh / 2
        while y <= board.height - margin - bh / 2:
            ok = True
            for (bx, by, bwid, bhgt) in boxes:
                if (abs(x - (bx + bwid / 2)) < (bw + bwid) / 2 + 1.0 and
                        abs(y - (by + bhgt / 2)) < (bh + bhgt) / 2 + 1.0):
                    ok = False
                    break
            if ok:
                return round(x, 2), round(y, 2)
            y += step
        x += step
    return round(board.width / 2, 2), round(board.height / 2, 2)


# --------------------------------------------------------------------------
# 前向标注
# --------------------------------------------------------------------------
# 前向标注（对标嘉立创EDA「更新/转换原理图到PCB」的变更清单确认流程）
# --------------------------------------------------------------------------
def forward_annotate(proj: Project, auto_place: bool = True,
                     update_nets: bool = True,
                     footprint_override: Optional[Dict[str, str]] = None,
                     dry_run: bool = False,
                     apply_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    """原理图 → PCB：补上缺失元件、把网络刷到焊盘上。

    dry_run=True 时只算不改，返回嘉立创EDA式「确认导入信息」变更清单
    （每条带 id/kind/label），可传 apply_ids=["c1","c3"] 选择性应用；
    默认全部应用（与旧版行为一致）。
    """
    board = proj.board
    sch = proj.schematic
    footprints = footprint_override or {}

    comps = sch.components_with_footprint()
    by_ref = sch.netlist_by_ref()
    nets = sch.nets_detail()
    comp_value = {c["ref"]: c["value"] for c in comps}
    comp_pins = {c["ref"]: c["pins"] for c in comps}

    changes: List[Dict[str, Any]] = []
    no_fp: List[str] = []
    failed: List[Dict[str, str]] = []
    planned: List[Tuple[float, float, float, float]] = []   # (x, y, bw, bh) 虚拟占位

    for c in comps:
        ref = c["ref"]
        fp = footprints.get(ref) or c["footprint"]
        if not fp:
            no_fp.append(ref)
            continue
        if fp not in core.FOOTPRINTS:
            failed.append(dict(ref=ref, error=f"封装 {fp!r} 不在封装库里"))
            continue

        comp = board.components.get(ref)
        if comp is None:
            if not auto_place:
                failed.append(dict(ref=ref, error="PCB 上没有这个元件，且未开启自动放置"))
                continue
            x, y = find_free_spot(board, fp, planned=planned)
            bw, bh = core.footprint_info(fp)["body"]
            planned.append((x, y, bw, bh))
            changes.append(dict(kind="add_component", ref=ref, footprint=fp, x=x, y=y,
                                label=f"新增元件 {ref}({fp}) @ ({x:.1f}, {y:.1f})"))
        elif comp.footprint != fp:
            x, y = find_free_spot(board, fp, planned=planned)
            bw, bh = core.footprint_info(fp)["body"]
            planned.append((x, y, bw, bh))
            changes.append(dict(kind="replace_footprint", ref=ref, footprint=fp,
                                x=x, y=y, old_footprint=comp.footprint,
                                label=f"{ref} 换封装 {comp.footprint} → {fp}"))

        if update_nets and comp is not None:
            pin_nets = by_ref.get(ref, {})
            inv = proj.pin_map_for(ref)
            for p in comp.pads:
                sym_pin = inv.get(p.number, p.number)
                want = pin_nets.get(sym_pin, "")
                if p.net != want:
                    changes.append(dict(kind="set_pad_net", ref=ref, pad=p.number,
                                        old=p.net, new=want,
                                        label=f"{ref}.{p.number} 网络 {p.net or '-'} → {want or '-'}"))

    # 有 add/replace 的元件：新焊盘网络已由 mapped 覆盖，排除其旧的网络变更，避免陈旧条目
    struct_refs = {c["ref"] for c in changes if c["kind"] in ("add_component", "replace_footprint")}
    changes = [c for c in changes if c["kind"] != "set_pad_net" or c["ref"] not in struct_refs]
    for i, ch in enumerate(changes):
        ch["id"] = f"c{i + 1}"

    n_add = sum(1 for c in changes if c["kind"] == "add_component")
    n_repl = sum(1 for c in changes if c["kind"] == "replace_footprint")
    n_net = sum(1 for c in changes if c["kind"] == "set_pad_net")
    summary = f"共 {len(changes)} 项变更：新增 {n_add}、换封装 {n_repl}、网络更新 {n_net}"
    notes = ([f"{len(no_fp)} 个元件缺封装"] if no_fp else []) + \
            ([f"{len(failed)} 个失败"] if failed else [])

    if dry_run:
        return dict(ok=True, dry_run=True, changes=changes, summary=summary,
                    no_footprint=no_fp, failed=failed, nets=len(nets),
                    message=summary + (f"（{'、'.join(notes)}）" if notes else ""))

    selected = changes if apply_ids is None else [c for c in changes if c["id"] in set(apply_ids)]
    added: List[str] = []
    replaced: List[str] = []
    updated: List[str] = []
    skipped: List[Dict[str, str]] = []
    pin_mismatch: List[Dict[str, Any]] = []

    for ch in selected:
        kind, ref = ch["kind"], ch["ref"]
        if kind in ("add_component", "replace_footprint"):
            fp = ch["footprint"]
            pin_nets = by_ref.get(ref, {})
            mapped: Dict[str, str] = {}
            for sym_pin, net in pin_nets.items():
                pad = (proj.pin_maps.get(ref) or {}).get(sym_pin)
                if isinstance(pad, (list, tuple)):
                    for p in pad:
                        mapped[str(p)] = net
                elif pad is not None:
                    mapped[str(pad)] = net
                else:
                    mapped[str(sym_pin)] = net
            if ref in board.components:
                board.delete(ref)
            board.place(fp, ref, ch["x"], ch["y"],
                        value=comp_value.get(ref, ""), netmap=mapped)
            (added if kind == "add_component" else replaced).append(ref)
            want_pins = comp_pins.get(ref)
            if want_pins and len(board.components[ref].pads) != want_pins:
                pin_mismatch.append(dict(ref=ref, footprint_pads=len(board.components[ref].pads),
                                         symbol_pins=want_pins,
                                         note="封装焊盘数与符号引脚数不同，请设置 pin_map"))
        elif kind == "set_pad_net":
            comp = board.components.get(ref)
            pad = next((p for p in comp.pads if p.number == ch["pad"]), None) if comp else None
            if pad is None:
                skipped.append(dict(ref=ref, error=f"焊盘 {ch['pad']} 不存在（可能对应的元件未被添加）"))
                continue
            pad.net = ch["new"]
            updated.append(ref)

    # 网络更新按元件聚合，便于阅读
    upd_agg: Dict[str, int] = {}
    for ref in updated:
        upd_agg[ref] = upd_agg.get(ref, 0) + 1
    updated_list = [f"{r}({n})" for r, n in sorted(upd_agg.items())]

    sch_refs = {c["ref"] for c in comps}
    extra = sorted(set(board.components) - sch_refs)

    return dict(
        ok=True, dry_run=False, applied=len(selected), skipped=skipped,
        added=added, replaced=replaced, updated=updated_list,
        no_footprint=no_fp, failed=failed, pin_mismatch=pin_mismatch,
        extra_in_pcb=extra, nets=len(nets), changes=changes,
        message=(f"前向标注完成：新增 {len(added)} 个元件，换封装 {len(replaced)} 个，"
                 f"更新 {len(updated_list)} 个元件的网络"
                 + (f"；{len(no_fp)} 个元件缺封装" if no_fp else "")
                 + (f"；{len(failed)} 个失败" if failed else "")
                 + (f"；{len(skipped)} 条跳过" if skipped else "")
                 + (f"；{len(extra)} 个 PCB 元件不在原理图中" if extra else "")),
    )


# --------------------------------------------------------------------------
# 批量重编号（对标嘉立创EDA「原理图位号重排」，联动 pin_maps）
# --------------------------------------------------------------------------
def annotate(proj: Project, start: int = 1,
             families: Optional[List[str]] = None) -> Dict[str, Any]:
    """按位置（先上后下、自左向右）批量重排原理图位号，并同步引脚映射。"""
    import schematic as schmod
    renames = schmod.renumber(proj.schematic, start=start, families=families)
    for old, new in renames.items():
        if old in proj.pin_maps:
            proj.pin_maps[new] = proj.pin_maps.pop(old)
    return dict(ok=True, renames=renames, count=len(renames),
                message=(f"批量重编号完成：{len(renames)} 个位号已按位置重排"
                         if renames else "位号已经有序，无需重排"))


# --------------------------------------------------------------------------
# 反向标注
# --------------------------------------------------------------------------
def back_annotate(proj: Project, renames: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """PCB → 原理图：把位号改名同步回原理图，并同步引脚映射。"""
    renames = renames or {}
    sch = proj.schematic
    board = proj.board

    renamed: List[Dict[str, str]] = []
    for old, new in renames.items():
        if old == new:
            continue
        if new in board.components and old in board.components:
            return dict(ok=False, error=f"位号 {new} 已存在，无法重命名 {old}")
        if old in board.components:
            comp = board.components.pop(old)
            comp.ref = new
            for p in comp.pads:
                p.ref = new
            board.components[new] = comp
        try:
            sc, _ = sch.find_component(old)
            sc["ref"] = new
        except SchError:
            pass
        if old in proj.pin_maps:
            proj.pin_maps[new] = proj.pin_maps.pop(old)
        renamed.append(dict(old=old, new=new))

    sch_refs = {c["ref"] for c in sch.components_with_footprint()}
    pcb_refs = set(board.components)
    missing_in_pcb = sorted(sch_refs - pcb_refs)
    missing_in_sch = sorted(pcb_refs - sch_refs)

    return dict(ok=True, renamed=renamed,
                missing_in_pcb=missing_in_pcb, missing_in_schematic=missing_in_sch,
                message=(f"反向标注完成：重命名 {len(renamed)} 个"
                         + (f"；PCB 缺少 {len(missing_in_pcb)} 个元件" if missing_in_pcb else "")
                         + (f"；原理图缺少 {len(missing_in_sch)} 个元件" if missing_in_sch else "")))


# --------------------------------------------------------------------------
# 一致性对比
# --------------------------------------------------------------------------
def compare(proj: Project) -> Dict[str, Any]:
    """检查「原理图定义」与「PCB 实现」是否一致。"""
    sch = proj.schematic
    board = proj.board
    comps = {c["ref"]: c for c in sch.components_with_footprint()}
    by_ref = sch.netlist_by_ref()

    sch_refs = set(comps)
    pcb_refs = set(board.components)
    missing = sorted(sch_refs - pcb_refs)
    extra = sorted(pcb_refs - sch_refs)

    net_mismatch: List[Dict[str, Any]] = []
    pad_missing: List[Dict[str, Any]] = []
    fp_mismatch: List[Dict[str, Any]] = []

    for ref in sorted(sch_refs & pcb_refs):
        comp = board.components[ref]
        want_fp = comps[ref].get("footprint")
        if want_fp and comp.footprint != want_fp:
            fp_mismatch.append(dict(ref=ref, pcb=comp.footprint, schematic=want_fp))
        inv = proj.pin_map_for(ref)
        pin_nets = by_ref.get(ref, {})
        pads_by_num = {p.number: p for p in comp.pads}
        for sym_pin, net in pin_nets.items():
            pad_num = next((p for p, sp in inv.items() if sp == sym_pin), sym_pin)
            if pad_num not in pads_by_num:
                pad_missing.append(dict(ref=ref, pin=sym_pin, net=net))
                continue
            p = pads_by_num[pad_num]
            if (p.net or "") != (net or ""):
                net_mismatch.append(dict(ref=ref, pad=pad_num, pcb=p.net, schematic=net))

    ok = not missing and not extra and not net_mismatch and not pad_missing and not fp_mismatch
    return dict(ok=ok, missing_in_pcb=missing, extra_in_pcb=extra,
                net_mismatch=net_mismatch, pad_missing=pad_missing, fp_mismatch=fp_mismatch,
                counts=dict(sch_components=len(sch_refs), pcb_components=len(pcb_refs),
                            net_mismatch=len(net_mismatch)),
                summary=("原理图与 PCB 完全一致" if ok else
                         f"不一致：缺 {len(missing)} / 多 {len(extra)} / "
                         f"网络不符 {len(net_mismatch)} / 焊盘缺失 {len(pad_missing)}"))


def new_project(name: str, width: float = 80.0, height: float = 60.0,
                process: str = "jlc_standard") -> Project:
    p = Project(name)
    p.board = Board(width, height, name + "_pcb")
    try:
        p.board.apply_profile(process)
    except PCBError:
        pass
    p.schematic.name = name + "_sch"
    return p
