"""
PCBMT Schematic Core —— 原理图内核
==================================
零依赖（纯标准库）。包含：

  * 符号库：40+ 常用器件（电阻/电容/电感/二极管/LED/三极管/MOS/运放/逻辑门/
    电源符号/连接器/晶振/开关/保险丝/IC 方框/稳压器/蜂鸣器…）
  * 原理图数据模型：多页、元件、导线、结点、局部标签、全局标签、电源符号、注释
  * 连通性求解：几何接触判定（端点重合 / T 型接入 / 标签与电源归属），
    交叉不连（符合 EDA 惯例）
  * 网表：网络命名优先级（电源 > 全局标签 > 局部标签 > 自动编号），跨页合并
  * ERC：悬空引脚 / 单端网络 / 输出冲突 / 电源短路 / 位号重复 / 缺封装 / 近似网络名
  * 渲染：SVG（可直接嵌网页）
  * 导出：KiCad 网表 .net、KiCad 原理图 .kicad_sch

坐标系：单位 mm，原点左上，X 向右、Y 向下（与 PCB 内核一致），1 格 = 1.27mm(50mil)。
"""
from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SCHEMATIC_VERSION = "2.2.0"
GRID = 1.27
TOL = 0.05

ETYPES = ("input", "output", "bidirectional", "passive", "power", "notconnected")


class SchError(Exception):
    """原理图操作错误。"""


# --------------------------------------------------------------------------
# 几何
# --------------------------------------------------------------------------
def _rot(px: float, py: float, deg: float) -> Tuple[float, float]:
    if not deg:
        return px, py
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return px * c - py * s, px * s + py * c


def _pt_seg(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / l2
    t = 0.0 if t < 0 else (1.0 if t > 1 else t)
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _seg_cross(p1, p2, p3, p4) -> bool:
    def cr(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    d1, d2 = cr(p3, p4, p1), cr(p3, p4, p2)
    d3, d4 = cr(p1, p2, p3), cr(p1, p2, p4)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))


def r4(v: float) -> float:
    return float(f"{v:.4f}")


# --------------------------------------------------------------------------
# 符号库
# --------------------------------------------------------------------------
SYMBOLS: Dict[str, Dict[str, Any]] = {}

# pins: (number, name, x, y, orient, etype)
#   orient = 连接点相对本体在哪个方向：'down' 表示连接点在本体上方、引脚向下接入
# body: 图元列表 ("line",x1,y1,x2,y2) / ("rect",x,y,w,h) / ("circle",cx,cy,r)
#        / ("arc",cx,cy,r,a1,a2) / ("poly",[x1,y1,x2,y2,...]) / ("text",x,y,s,size)


def _sym(key, desc, pins, body, w=5.0, h=10.0, ref_pre="U", value_key=False):
    SYMBOLS[key] = dict(key=key, desc=desc, pins=list(pins), body=list(body),
                        w=w, h=h, ref_pre=ref_pre, value_key=value_key)


# ---- 无源器件 ----
_sym("R", "电阻", [
    ("1", "~", 0, -5, "down", "passive"),
    ("2", "~", 0, 5, "up", "passive"),
], [("rect", -1.0, -2.5, 2.0, 5.0)], w=2, h=12, ref_pre="R")

_sym("C", "无极性电容", [
    ("1", "~", 0, -4, "down", "passive"),
    ("2", "~", 0, 4, "up", "passive"),
], [("line", -2.2, -1.0, 2.2, -1.0), ("line", -2.2, 1.0, 2.2, 1.0)], w=4.4, h=10, ref_pre="C")

_sym("CP", "有极性电容", [
    ("1", "+", 0, -4, "down", "passive"),
    ("2", "-", 0, 4, "up", "passive"),
], [("line", -2.2, -1.2, 2.2, -1.2), ("poly", -2.2, 1.6, 2.2, 1.6),
    ("line", -1.2, 0.4, 1.2, 0.4), ("text", -3.6, -1.2, "+", 1.6)], w=4.4, h=10, ref_pre="C")

_sym("L", "电感", [
    ("1", "~", 0, -5, "down", "passive"),
    ("2", "~", 0, 5, "up", "passive"),
], [("arc", 0, -3.0, 1.5, 180, 0), ("arc", 0, -1.0, 1.5, 180, 0),
    ("arc", 0, 1.0, 1.5, 180, 0), ("arc", 0, 3.0, 1.5, 180, 0)], w=3, h=12, ref_pre="L")

_sym("FUSE", "保险丝", [
    ("1", "~", 0, -5, "down", "passive"),
    ("2", "~", 0, 5, "up", "passive"),
], [("rect", -1.2, -3.0, 2.4, 6.0), ("line", 0, -5, 0, 5)], w=2.4, h=12, ref_pre="F")

# ---- 二极管类 ----
_sym("D", "二极管", [
    ("1", "A", 0, -5, "down", "passive"),
    ("2", "K", 0, 5, "up", "passive"),
], [("poly", -2.0, -1.5, 2.0, -1.5, 0.0, 1.8, -2.0, -1.5),
    ("line", -2.0, 1.8, 2.0, 1.8)], w=4, h=12, ref_pre="D")

_sym("LED", "发光二极管", [
    ("1", "A", 0, -5, "down", "passive"),
    ("2", "K", 0, 5, "up", "passive"),
], [("poly", -2.0, -1.5, 2.0, -1.5, 0.0, 1.8, -2.0, -1.5),
    ("line", -2.0, 1.8, 2.0, 1.8),
    ("line", 2.2, -2.2, 4.0, -3.6), ("poly", 4.0, -3.6, 2.9, -3.4, 3.8, -2.5, 4.0, -3.6),
    ("line", 2.2, 0.2, 4.0, -1.2), ("poly", 4.0, -1.2, 2.9, -1.0, 3.8, -0.1, 4.0, -1.2)],
    w=4, h=12, ref_pre="D")

_sym("D_ZENER", "稳压二极管", [
    ("1", "A", 0, -5, "down", "passive"),
    ("2", "K", 0, 5, "up", "passive"),
], [("poly", -2.0, -1.5, 2.0, -1.5, 0.0, 1.8, -2.0, -1.5),
    ("poly", -2.4, 1.4, -2.0, 1.8, 2.0, 1.8, 2.4, 2.2)], w=4, h=12, ref_pre="D")

_sym("D_SCHOTTKY", "肖特基二极管", [
    ("1", "A", 0, -5, "down", "passive"),
    ("2", "K", 0, 5, "up", "passive"),
], [("poly", -2.0, -1.5, 2.0, -1.5, 0.0, 1.8, -2.0, -1.5),
    ("poly", -2.2, 1.8, -2.0, 1.8, -2.0, 2.2), ("line", -2.0, 1.8, 2.0, 1.8),
    ("poly", 2.0, 1.8, 2.0, 1.4), ("poly", 2.0, 1.8, 2.4, 1.8)], w=4, h=12, ref_pre="D")

# ---- 三极管 / MOS ----
_sym("Q_NPN", "NPN 三极管", [
    ("2", "B", -5, 0, "right", "input"),
    ("1", "C", 2.5, -5, "down", "passive"),
    ("3", "E", 2.5, 5, "up", "passive"),
], [("circle", 0, 0, 3.0), ("line", -1.6, -1.6, -1.6, 1.6),
    ("line", -1.6, 0, 1.2, -2.2), ("line", 1.2, -2.2, 1.2, -5),
    ("line", -1.6, 0, 1.2, 2.2), ("line", 1.2, 2.2, 1.2, 5),
    ("poly", 1.2, 2.2, 2.4, 1.6, 2.4, 2.8, 1.2, 2.2)], w=8, h=12, ref_pre="Q")

_sym("Q_PNP", "PNP 三极管", [
    ("2", "B", -5, 0, "right", "input"),
    ("1", "C", 2.5, 5, "up", "passive"),
    ("3", "E", 2.5, -5, "down", "passive"),
], [("circle", 0, 0, 3.0), ("line", -1.6, -1.6, -1.6, 1.6),
    ("line", -1.6, 0, 1.2, -2.2), ("line", 1.2, -2.2, 1.2, -5),
    ("line", -1.6, 0, 1.2, 2.2), ("line", 1.2, 2.2, 1.2, 5),
    ("poly", 1.2, -2.2, 2.4, -1.6, 2.4, -2.8, 1.2, -2.2)], w=8, h=12, ref_pre="Q")

_sym("Q_NMOS", "N 沟道 MOS", [
    ("1", "G", -5, 0, "right", "input"),
    ("2", "D", 2.5, -5, "down", "passive"),
    ("3", "S", 2.5, 5, "up", "passive"),
], [("line", -2.0, -2.6, -2.0, 2.6), ("line", -1.2, -2.6, -1.2, -0.8),
    ("line", -1.2, -0.4, -1.2, 0.4), ("line", -1.2, 0.8, -1.2, 2.6),
    ("line", -1.2, -2.0, 1.6, -2.0), ("line", 1.6, -2.0, 1.6, -5),
    ("line", -1.2, 2.0, 1.6, 2.0), ("line", 1.6, 2.0, 1.6, 5),
    ("line", -1.2, 0, 1.6, 0), ("poly", 1.6, 0, 0.4, -0.7, 0.4, 0.7, 1.6, 0)],
    w=8, h=12, ref_pre="Q")

_sym("Q_PMOS", "P 沟道 MOS", [
    ("1", "G", -5, 0, "right", "input"),
    ("2", "S", 2.5, -5, "down", "passive"),
    ("3", "D", 2.5, 5, "up", "passive"),
], [("line", -2.0, -2.6, -2.0, 2.6), ("line", -1.2, -2.6, -1.2, -0.8),
    ("line", -1.2, -0.4, -1.2, 0.4), ("line", -1.2, 0.8, -1.2, 2.6),
    ("line", -1.2, -2.0, 1.6, -2.0), ("line", 1.6, -2.0, 1.6, -5),
    ("line", -1.2, 2.0, 1.6, 2.0), ("line", 1.6, 2.0, 1.6, 5),
    ("line", -1.2, 0, 1.6, 0), ("poly", 1.6, 0, 0.4, -0.7, 0.4, 0.7, 1.6, 0)],
    w=8, h=12, ref_pre="Q")

# ---- 运放 ----
_sym("OPAMP", "运算放大器", [
    ("3", "+", -7.5, 2.5, "right", "input"),
    ("2", "-", -7.5, -2.5, "right", "input"),
    ("1", "OUT", 7.5, 0, "left", "output"),
    ("8", "V+", 0, -7.5, "down", "power"),
    ("4", "V-", 0, 7.5, "up", "power"),
], [("poly", -5, -5, -5, 5, 5, 0, -5, -5),
    ("text", -3.2, 3.2, "+", 1.8), ("text", -3.2, -2.0, "-", 1.8)],
    w=15, h=15, ref_pre="U")

# ---- 逻辑门 ----
_sym("AND2", "与门", [
    ("1", "A", -7.5, -2.0, "right", "input"),
    ("2", "B", -7.5, 2.0, "right", "input"),
    ("3", "Y", 7.5, 0, "left", "output"),
], [("poly", -5, -4, -1, -4, 1.5, -2.6, 2.6, 0, 1.5, 2.6, -1, 4, -5, 4, -5, -4),
    ("line", -5, -4, -5, 4)], w=15, h=8, ref_pre="U")

_sym("OR2", "或门", [
    ("1", "A", -7.5, -2.0, "right", "input"),
    ("2", "B", -7.5, 2.0, "right", "input"),
    ("3", "Y", 7.5, 0, "left", "output"),
], [("poly", -5, -4, -2.2, -4, 1.2, -2.4, 2.6, 0, 1.2, 2.4, -2.2, 4, -5, 4, -5, -4),
    ("arc", -4.6, 0, 4.3, 90, 270)], w=15, h=8, ref_pre="U")

_sym("NOT", "非门", [
    ("1", "A", -7.5, 0, "right", "input"),
    ("2", "Y", 7.5, 0, "left", "output"),
], [("poly", -4, -3.5, -4, 3.5, 3.2, 0, -4, -3.5), ("circle", 3.9, 0, 0.8)],
    w=15, h=7, ref_pre="U")

_sym("NAND2", "与非门", [
    ("1", "A", -7.5, -2.0, "right", "input"),
    ("2", "B", -7.5, 2.0, "right", "input"),
    ("3", "Y", 7.5, 0, "left", "output"),
], [("poly", -5, -4, -1, -4, 1.5, -2.6, 2.6, 0, 1.5, 2.6, -1, 4, -5, 4, -5, -4),
    ("line", -5, -4, -5, 4), ("circle", 3.3, 0, 0.7)], w=15, h=8, ref_pre="U")

_sym("XOR2", "异或门", [
    ("1", "A", -7.5, -2.0, "right", "input"),
    ("2", "B", -7.5, 2.0, "right", "input"),
    ("3", "Y", 7.5, 0, "left", "output"),
], [("poly", -5, -4, -2.2, -4, 1.2, -2.4, 2.6, 0, 1.2, 2.4, -2.2, 4, -5, 4, -5, -4),
    ("arc", -4.6, 0, 4.3, 90, 270), ("arc", -6.0, 0, 4.6, 90, 270)], w=15, h=8, ref_pre="U")

# ---- 电源符号 ----
_sym("VCC", "电源（正）", [
    ("1", "VCC", 0, 0, "down", "power"),
], [("line", 0, 0, 0, -2.5), ("line", -2.5, -2.5, 2.5, -2.5),
    ("text", 0, -4.2, "VCC", 1.4)], w=5, h=5, ref_pre="#PWR", value_key=True)

_sym("GND", "地", [
    ("1", "GND", 0, 0, "up", "power"),
], [("line", 0, 0, 0, 2.0), ("line", -2.6, 2.0, 2.6, 2.0),
    ("line", -1.7, 3.2, 1.7, 3.2), ("line", -0.8, 4.4, 0.8, 4.4)],
    w=5, h=5, ref_pre="#PWR", value_key=True)

# ---- 连接器 ----
def _conn(n: int):
    pins = [(str(i + 1), "Pin" + str(i + 1), -6.0, -((n - 1) * 2.54) / 2 + i * 2.54, "right", "passive")
            for i in range(n)]
    body = [("rect", -3.0, -((n - 1) * 2.54) / 2 - 1.27, 4.0, (n - 1) * 2.54 + 2.54)]
    _sym(f"CONN_{n}", f"{n} 针连接器", pins, body,
         w=8, h=max(6, (n - 1) * 2.54 + 4), ref_pre="J")


for _n in (2, 3, 4, 5, 6, 8, 10):
    _conn(_n)

# ---- 通用 IC 方框 ----
def _ic(n: int, pins_per_side: int = None):
    per = pins_per_side or max(2, (n + 1) // 2)
    left = per
    right = n - per
    height = max(10.0, (max(left, right) + 1) * 2.54)
    hw = 6.0
    body = [("rect", -hw, -height / 2, hw * 2, height)]
    pins = []
    idx = 1
    for i in range(left):
        y = -((left - 1) * 2.54) / 2 + i * 2.54
        pins.append((str(idx), f"P{idx}", -hw - 3.8, y, "right", "bidirectional"))
        idx += 1
    for i in range(right - 1, -1, -1):
        y = -((right - 1) * 2.54) / 2 + i * 2.54
        pins.append((str(idx), f"P{idx}", hw + 3.8, y, "left", "bidirectional"))
        idx += 1
    _sym(f"IC_{n}", f"{n} 脚 IC", pins, body, w=hw * 2 + 8, h=height, ref_pre="U")


for _n in (6, 8, 14, 16, 20, 24, 28):
    _ic(_n)

# ---- 其他 ----
_sym("XTAL", "晶振（2 脚）", [
    ("1", "X1", -5, 0, "right", "passive"),
    ("2", "X2", 5, 0, "left", "passive"),
], [("line", -2.5, -3, -2.5, 3), ("line", 2.5, -3, 2.5, 3),
    ("rect", -1.2, -2.2, 2.4, 4.4)], w=10, h=8, ref_pre="Y")

_sym("XTAL4", "晶振（4 脚）", [
    ("1", "X1", -6, -2.54, "right", "passive"),
    ("3", "X2", 6, -2.54, "left", "passive"),
    ("2", "GND", -6, 2.54, "right", "passive"),
    ("4", "GND", 6, 2.54, "left", "passive"),
], [("rect", -3.4, -3.8, 6.8, 7.6), ("line", -2.4, -2.4, 2.4, -2.4),
    ("line", 2.4, -2.4, 2.4, 2.4), ("line", 2.4, 2.4, -2.4, 2.4),
    ("line", -2.4, 2.4, -2.4, -2.4)], w=12, h=10, ref_pre="Y")

_sym("SW_PUSH", "轻触开关", [
    ("1", "A", -6, 0, "right", "passive"),
    ("2", "B", 6, 0, "left", "passive"),
], [("circle", -3.4, 0, 0.7), ("circle", 3.4, 0, 0.7),
    ("line", -3.4, -1.2, 3.4, -1.2), ("line", 0, -1.2, 0, -3.0)],
    w=12, h=8, ref_pre="SW")

_sym("SW_SPDT", "单刀双掷开关", [
    ("2", "COM", -6, 0, "right", "passive"),
    ("1", "NO", 6, -2.54, "left", "passive"),
    ("3", "NC", 6, 2.54, "left", "passive"),
], [("circle", -3.4, 0, 0.7), ("circle", 3.4, -2.54, 0.7), ("circle", 3.4, 2.54, 0.7),
    ("line", -2.8, 0, 2.8, -2.0)], w=12, h=10, ref_pre="SW")

_sym("BUZZER", "蜂鸣器", [
    ("1", "+", -6, 0, "right", "passive"),
    ("2", "-", 6, 0, "left", "passive"),
], [("arc", 0, 2.4, 4.2, 180, 360), ("line", -4.2, 2.4, 4.2, 2.4),
    ("text", 0, 0.6, "BZ", 1.4)], w=10, h=9, ref_pre="BZ")

_sym("REG3", "三端稳压器", [
    ("1", "IN", -8, 0, "right", "power"),
    ("2", "GND", 0, 7, "up", "power"),
    ("3", "OUT", 8, 0, "left", "power"),
], [("rect", -4.5, -3.5, 9, 7), ("text", 0, 1.0, "REG", 1.3)], w=16, h=14, ref_pre="U")

_sym("TESTPOINT", "测试点", [
    ("1", "TP", 0, 0, "up", "passive"),
], [("circle", 0, -1.6, 1.6)], w=4, h=4, ref_pre="TP", value_key=False)

_sym("MOUNT_HOLE", "安装孔", [], [("circle", 0, 0, 2.2)], w=5, h=5, ref_pre="H")

POWER_SYMBOLS = ("VCC", "GND")


def symbol_names() -> List[str]:
    return sorted(SYMBOLS)


def symbol_info(key: str) -> Dict[str, Any]:
    if key not in SYMBOLS:
        raise SchError(f"未知符号 {key!r}，可选：{', '.join(symbol_names())}")
    return SYMBOLS[key]


# --------------------------------------------------------------------------
# 数据模型
# --------------------------------------------------------------------------
def _new_sheet(name: str = "Sheet1") -> Dict[str, Any]:
    return dict(name=name, width=210.0, height=148.0,
                components=[], wires=[], junctions=[], labels=[], glabels=[],
                powers=[], texts=[], notes=[])


class Schematic:
    def __init__(self, name: str = "schematic"):
        self.name = name
        self.sheets: List[Dict[str, Any]] = [_new_sheet()]
        self.meta: Dict[str, Any] = {"created": datetime.now().isoformat(timespec="seconds")}

    # ---------------- 页 ----------------
    def sheet(self, index: int = 0) -> Dict[str, Any]:
        if index < 0 or index >= len(self.sheets):
            raise SchError(f"没有第 {index} 页（共 {len(self.sheets)} 页）")
        return self.sheets[index]

    def add_sheet(self, name: Optional[str] = None) -> Dict[str, Any]:
        nm = name or f"Sheet{len(self.sheets) + 1}"
        sh = _new_sheet(nm)
        self.sheets.append(sh)
        return sh

    # ---------------- 元件 ----------------
    def add_component(self, symbol: str, ref: str, x: float, y: float,
                      value: str = "", footprint: str = "", rotation: float = 0.0,
                      mirror: bool = False, sheet: int = 0,
                      pin_nets: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        info = symbol_info(symbol)
        sh = self.sheet(sheet)
        if any(c["ref"] == ref for s in self.sheets for c in s["components"]):
            raise SchError(f"位号 {ref} 已存在")
        comp = dict(ref=ref, symbol=symbol, value=value or symbol, footprint=footprint,
                    x=float(x), y=float(y), rotation=float(rotation) % 360,
                    mirror=bool(mirror), pin_nets=dict(pin_nets or {}))
        sh["components"].append(comp)
        return comp

    def find_component(self, ref: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        for sh in self.sheets:
            for c in sh["components"]:
                if c["ref"] == ref:
                    return c, sh
        raise SchError(f"没有位号 {ref}")

    def move_component(self, ref: str, x=None, y=None, rotation=None,
                       mirror=None) -> Dict[str, Any]:
        comp, _ = self.find_component(ref)
        if x is not None:
            comp["x"] = float(x)
        if y is not None:
            comp["y"] = float(y)
        if rotation is not None:
            comp["rotation"] = float(rotation) % 360
        if mirror is not None:
            comp["mirror"] = bool(mirror)
        return comp

    def delete_component(self, ref: str) -> None:
        comp, sh = self.find_component(ref)
        sh["components"].remove(comp)

    # ---------------- 连线 ----------------
    def add_wire(self, x1: float, y1: float, x2: float, y2: float, sheet: int = 0) -> Dict[str, Any]:
        if math.hypot(x2 - x1, y2 - y1) < 1e-6:
            raise SchError("导线长度为 0")
        w = dict(start=[float(x1), float(y1)], end=[float(x2), float(y2)])
        self.sheet(sheet)["wires"].append(w)
        return w

    def add_polyline(self, points: Sequence[Sequence[float]], sheet: int = 0) -> List[Dict[str, Any]]:
        out = []
        pts = [(float(p[0]), float(p[1])) for p in points]
        for a, b in zip(pts, pts[1:]):
            out.append(self.add_wire(a[0], a[1], b[0], b[1], sheet))
        return out

    def add_junction(self, x: float, y: float, sheet: int = 0) -> Dict[str, Any]:
        j = dict(x=float(x), y=float(y))
        self.sheet(sheet)["junctions"].append(j)
        return j

    def add_label(self, text: str, x: float, y: float, sheet: int = 0,
                  rotation: float = 0.0, global_label: bool = False) -> Dict[str, Any]:
        if not text:
            raise SchError("标签内容不能为空")
        item = dict(text=str(text), x=float(x), y=float(y), rotation=float(rotation))
        self.sheet(sheet)["glabels" if global_label else "labels"].append(item)
        return item

    def add_power(self, net: str, x: float, y: float, sheet: int = 0, kind: str = "VCC") -> Dict[str, Any]:
        """电源符号：直接代表一个全局网络。kind = VCC / GND。"""
        if kind not in POWER_SYMBOLS:
            raise SchError("kind 只能是 VCC 或 GND")
        p = dict(net=str(net), x=float(x), y=float(y), kind=kind)
        sh = self.sheet(sheet)
        sh["powers"].append(p)
        return p

    def add_text(self, text: str, x: float, y: float, size: float = 1.8, sheet: int = 0):
        t = dict(text=text, x=float(x), y=float(y), size=float(size))
        self.sheet(sheet)["texts"].append(t)
        return t

    # ---------------- 引脚世界坐标 ----------------
    @staticmethod
    def pin_world(comp: Dict[str, Any], pin) -> Tuple[float, float]:
        # pin 是元组 (number, name, x, y, orient, etype)
        px, py = (pin["x"], pin["y"]) if isinstance(pin, dict) else (pin[2], pin[3])
        if comp.get("mirror"):
            px = -px
        rx, ry = _rot(px, py, comp.get("rotation", 0.0))
        return comp["x"] + rx, comp["y"] + ry

    def iter_pins(self):
        """遍历所有引脚：(sheet_idx, sheet, comp, pin, world_xy)"""
        for si, sh in enumerate(self.sheets):
            for comp in sh["components"]:
                info = SYMBOLS.get(comp["symbol"])
                if not info:
                    continue
                for pin in info["pins"]:
                    wx, wy = self.pin_world(comp, pin)
                    yield si, sh, comp, pin, (wx, wy)

    # ---------------- 连通性求解 ----------------
    def solve(self) -> Dict[str, Any]:
        """把几何连接关系解算成网络。跨页通过电源符号与全局标签合并。"""
        # 每页单独求解
        sheet_results = []
        for si, sh in enumerate(self.sheets):
            sheet_results.append(self._solve_sheet(si, sh))

        # 全局合并：按「电源名 / 全局标签名」合并
        merged: Dict[str, Dict[str, Any]] = {}
        anon: List[Dict[str, Any]] = []
        for res in sheet_results:
            for g in res:
                key = g.get("global_name")
                if key:
                    if key in merged:
                        merged[key]["members"].extend(g["members"])
                        merged[key]["names"].extend(g["names"])
                    else:
                        merged[key] = g
                else:
                    anon.append(g)

        nets: List[Dict[str, Any]] = []
        counter = [1]

        def finalize(g: Dict[str, Any], name: str) -> None:
            members = []
            seen = set()
            for (ref, num, pname, etype, value, footprint, is_power) in g["members"]:
                k = (ref, num)
                if k in seen:
                    continue
                seen.add(k)
                members.append(dict(ref=ref, pin=num, pin_name=pname, etype=etype,
                                    value=value, footprint=footprint, power=is_power))
            if not members:
                return
            members.sort(key=lambda m: (m["ref"], m["pin"]))
            nets.append(dict(name=name, members=members, power=bool(g.get("powers")),
                             global_label=bool(g.get("glabels"))))

        for g in merged.values():
            finalize(g, g["global_name"])
        for g in anon:
            local = sorted({n for n in g["names"] if n})
            if len(local) == 1:
                finalize(g, local[0])
            elif len(local) > 1:
                # 多个不同标签连在一起 → 用第一个命名，但记录下来供 ERC 报冲突
                g["label_conflict"] = local
                finalize(g, local[0])
            else:
                finalize(g, f"N${counter[0]}")
                counter[0] += 1

        # 重名网络合并（例如两页都用了同名局部标签）
        byname: Dict[str, Dict[str, Any]] = {}
        out: List[Dict[str, Any]] = []
        for n in nets:
            if n["name"] in byname:
                byname[n["name"]]["members"].extend(n["members"])
            else:
                byname[n["name"]] = n
                out.append(n)
        for n in out:
            seen = set()
            uniq = []
            for m in n["members"]:
                k = (m["ref"], m["pin"])
                if k not in seen:
                    seen.add(k)
                    uniq.append(m)
            n["members"] = sorted(uniq, key=lambda m: (m["ref"], m["pin"]))

        out.sort(key=lambda n: (n["name"].startswith("N$"), n["name"]))
        return dict(nets=out, sheets=len(self.sheets), pin_count=sum(len(n["members"]) for n in out))

    def _solve_sheet(self, si: int, sh: Dict[str, Any]) -> List[Dict[str, Any]]:
        wires = sh["wires"]
        nw = len(wires)
        # 节点：0..nw-1 = 导线；之后依次是引脚、标签、电源
        parent: List[int] = list(range(0))
        payloads: List[Dict[str, Any]] = []

        def add_node(payload):
            parent.append(len(parent))
            payloads.append(payload)
            return len(parent) - 1

        def find(k):
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for w in wires:
            add_node(dict(kind="wire", wire=w, names=[], powers=[]))

        # 导线之间：端点重合 / T 型接入
        for i in range(nw):
            a1, a2 = wires[i]["start"], wires[i]["end"]
            for j in range(i + 1, nw):
                b1, b2 = wires[j]["start"], wires[j]["end"]
                same = (math.hypot(a1[0] - b1[0], a1[1] - b1[1]) < TOL or
                        math.hypot(a1[0] - b2[0], a1[1] - b2[1]) < TOL or
                        math.hypot(a2[0] - b1[0], a2[1] - b1[1]) < TOL or
                        math.hypot(a2[0] - b2[0], a2[1] - b2[1]) < TOL)
                if same:
                    union(i, j)
                    continue
                # T 型：某端点落在另一条上
                if (_pt_seg(a1[0], a1[1], b1[0], b1[1], b2[0], b2[1]) < TOL or
                        _pt_seg(a2[0], a2[1], b1[0], b1[1], b2[0], b2[1]) < TOL or
                        _pt_seg(b1[0], b1[1], a1[0], a1[1], a2[0], a2[1]) < TOL or
                        _pt_seg(b2[0], b2[1], a1[0], a1[1], a2[0], a2[1]) < TOL):
                    union(i, j)

        def wire_at(pt) -> Optional[int]:
            best, bd = None, 1e9
            for i, w in enumerate(wires):
                d = _pt_seg(pt[0], pt[1], w["start"][0], w["start"][1],
                            w["end"][0], w["end"][1])
                if d < TOL and d < bd:
                    best, bd = i, d
            return best

        # 引脚
        pin_nodes = []
        for comp in sh["components"]:
            info = SYMBOLS.get(comp["symbol"])
            if not info:
                continue
            for pin in info["pins"]:
                wx, wy = self.pin_world(comp, pin)
                nid = add_node(dict(kind="pin", ref=comp["ref"], pin=pin,
                                    value=comp["value"], footprint=comp.get("footprint", ""),
                                    pos=(wx, wy)))
                wi = wire_at((wx, wy))
                if wi is not None:
                    union(nid, wi)
                pin_nodes.append((nid, comp, pin, (wx, wy)))

        # 局部标签
        for lb in sh["labels"]:
            nid = add_node(dict(kind="label", name=lb["text"], pos=(lb["x"], lb["y"])))
            wi = wire_at((lb["x"], lb["y"]))
            if wi is not None:
                union(nid, wi)
            else:
                payloads[nid]["names"].append(lb["text"])

        # 全局标签
        for lb in sh["glabels"]:
            nid = add_node(dict(kind="glabel", name=lb["text"], pos=(lb["x"], lb["y"])))
            wi = wire_at((lb["x"], lb["y"]))
            if wi is not None:
                union(nid, wi)

        # 电源符号
        for p in sh["powers"]:
            nid = add_node(dict(kind="power", name=p["net"], pos=(p["x"], p["y"])))
            wi = wire_at((p["x"], p["y"]))
            if wi is not None:
                union(nid, wi)

        # 汇总
        groups: Dict[int, Dict[str, Any]] = {}
        for nid, pl in enumerate(payloads):
            root = find(nid)
            g = groups.setdefault(root, dict(members=[], names=[], powers=[],
                                             glabels=[], global_name=None))
            if pl["kind"] == "pin":
                p = pl["pin"]
                g["members"].append((pl["ref"], p[0], p[1], p[5], pl["value"],
                                     pl["footprint"], p[5] == "power"))
            elif pl["kind"] == "label":
                g["names"].append(pl["name"])
            elif pl["kind"] == "glabel":
                g["glabels"].append(pl["name"])
            elif pl["kind"] == "power":
                g["powers"].append(pl["name"])

        # 电源 / 全局标签 → 该组的全局名
        out = []
        for g in groups.values():
            if not g["members"] and not g["names"] and not g["glabels"] and not g["powers"]:
                continue
            pnames = sorted(set(g["powers"]))
            gnames = sorted(set(g["glabels"]))
            if len(pnames) == 1:
                g["global_name"] = pnames[0]
            elif len(pnames) > 1:
                g["power_conflict"] = pnames
                g["global_name"] = pnames[0]
            elif len(gnames) == 1:
                g["global_name"] = gnames[0]
            elif len(gnames) > 1:
                g["glabel_conflict"] = gnames
                g["global_name"] = gnames[0]
            out.append(g)
        return out

    # ---------------- 网表 ----------------
    def nets_detail(self) -> List[Dict[str, Any]]:
        return self.solve()["nets"]

    def netlist(self) -> Dict[str, List[str]]:
        return {n["name"]: [f"{m['ref']}.{m['pin']}" for m in n["members"]]
                for n in self.nets_detail()}

    def netlist_by_ref(self) -> Dict[str, Dict[str, str]]:
        """{ref: {pin: net}}，给 PCB 前向标注用。"""
        out: Dict[str, Dict[str, str]] = {}
        for n in self.nets_detail():
            for m in n["members"]:
                out.setdefault(m["ref"], {})[m["pin"]] = n["name"]
        return out

    def components_with_footprint(self) -> List[Dict[str, Any]]:
        out = []
        for sh in self.sheets:
            for c in sh["components"]:
                if c["symbol"] in POWER_SYMBOLS:
                    continue
                info = SYMBOLS.get(c["symbol"], {})
                out.append(dict(ref=c["ref"], symbol=c["symbol"], value=c["value"],
                                footprint=c.get("footprint", ""),
                                pins=len(info.get("pins", []))))
        return out

    # ---------------- ERC ----------------
    def erc(self) -> Dict[str, Any]:
        errors: List[Dict[str, Any]] = []
        warnings: List[Dict[str, Any]] = []

        def E(t, msg, ref=""):
            errors.append(dict(type=t, level="error", ref=ref, message=msg))

        def W(t, msg, ref=""):
            warnings.append(dict(type=t, level="warning", ref=ref, message=msg))

        # 位号重复
        refs: Dict[str, int] = {}
        for sh in self.sheets:
            for c in sh["components"]:
                refs[c["ref"]] = refs.get(c["ref"], 0) + 1
        for r, n in refs.items():
            if n > 1:
                E("dup_ref", f"位号 {r} 出现了 {n} 次")

        # 连接关系冲突（求解阶段记录）
        for si, sh in enumerate(self.sheets):
            groups = self._solve_sheet(si, sh)
            for g in groups:
                if g.get("power_conflict"):
                    E("power_short", f"同一网络上接了不同电源：{' / '.join(g['power_conflict'])}（第 {si+1} 页）")
                if g.get("glabel_conflict"):
                    W("glabel_conflict", f"同一网络上有多个全局标签：{' / '.join(g['glabel_conflict'])}")
                if g.get("label_conflict"):
                    W("label_conflict",
                      f"同一网络上存在多个不同标签：{' / '.join(g['label_conflict'])}")

        # 引脚级检查
        nets = self.nets_detail()
        pin2net: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for n in nets:
            for m in n["members"]:
                pin2net[(m["ref"], m["pin"])] = n

        # 单端网络
        for n in nets:
            if len(n["members"]) == 1 and not n.get("power"):
                m = n["members"][0]
                if m["etype"] == "power":
                    E("power_single",
                      f"电源引脚 {m['ref']}.{m['pin']}({m['pin_name']}) 单独成网，没有接到电源符号", m["ref"])
                elif m["etype"] != "notconnected":
                    W("single_pin", f"网络 {n['name']} 只连了 1 个引脚（{m['ref']}.{m['pin']}）", m["ref"])

        # 输出冲突
        for n in nets:
            outs = [m for m in n["members"] if m["etype"] == "output"]
            if len(outs) > 1:
                E("output_conflict",
                  f"网络 {n['name']} 接了 {len(outs)} 个输出引脚："
                  + "、".join(f"{m['ref']}.{m['pin']}" for m in outs),
                  outs[0]["ref"])

        # 悬空 / 电源未连接
        for si, sh, comp, pin, pos in self.iter_pins():
            if pin[4] == "notconnected":
                continue
            key = (comp["ref"], pin[0])
            if key in pin2net:
                continue
            if pin[4] == "power":
                E("power_unconnected", f"{comp['ref']}.{pin[0]}({pin[1]}) 电源引脚未连接", comp["ref"])
            else:
                W("floating", f"{comp['ref']}.{pin[0]}({pin[1]}) 悬空未连接", comp["ref"])

        # 缺封装（影响 PCB 联动）
        for c in self.components_with_footprint():
            if not c["footprint"]:
                W("no_footprint", f"{c['ref']}（{c['value']}）没有指定 PCB 封装，前向标注时会跳过", c["ref"])

        # 近似网络名（大小写 / 仅差空格）
        names = [n["name"] for n in nets if not n["name"].startswith("N$")]
        low: Dict[str, List[str]] = {}
        for nm in names:
            low.setdefault(nm.strip().lower(), []).append(nm)
        for k, v in low.items():
            if len(set(v)) > 1:
                W("similar_net", f"网络名几乎相同，可能想连在一起：{' / '.join(sorted(set(v)))}")

        return dict(ok=len(errors) == 0, error_count=len(errors),
                    warning_count=len(warnings), errors=errors, warnings=warnings,
                    nets=len(nets),
                    summary=(f"ERC 通过（{len(warnings)} 条提示，{len(nets)} 个网络）" if not errors
                             else f"ERC 发现 {len(errors)} 个错误、{len(warnings)} 条提示"))

    def check_design(self, checks: List[Dict[str, Any]]) -> Dict[str, Any]:
        """设计断言检查（见模块级 check_design 的详细说明）。"""
        return check_design(self, checks)

    # ---------------- 序列化 ----------------
    def to_dict(self) -> Dict[str, Any]:
        return dict(name=self.name, version=SCHEMATIC_VERSION, sheets=self.sheets,
                    meta=self.meta)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Schematic":
        s = cls(data.get("name", "schematic"))
        s.sheets = data.get("sheets") or [_new_sheet()]
        for sh in s.sheets:
            for k in ("components", "wires", "junctions", "labels", "glabels",
                      "powers", "texts", "notes"):
                sh.setdefault(k, [])
        s.meta = data.get("meta", {})
        return s

    def save(self, path: str) -> str:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        return path

    @classmethod
    def load(cls, path: str) -> "Schematic":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))


# --------------------------------------------------------------------------
# 导出：KiCad 网表 / SPICE 网表
# --------------------------------------------------------------------------
def _q(s: str) -> str:
    return (s or "").replace('"', '\\"')


def to_kicad_netlist(sch: Schematic, footprint_lib: str = "pcbmt") -> str:
    """导出 KiCad 风格网表（(export ...) S-expr），KiCad 可直接导入做 PCB。"""
    nets = sch.nets_detail()
    comps = [c for c in sch.components_with_footprint()]
    L = ['(export (version "E")']
    L.append(f'  (design (source "{_q(sch.name)}.kicad_sch") '
             f'(date "{datetime.now():%Y-%m-%d}") (tool "pcbmt {SCHEMATIC_VERSION}"))')
    L.append("  (components")
    for c in comps:
        fp = f'{footprint_lib}:{c["footprint"]}' if c.get("footprint") else ""
        L.append(f'    (comp (ref "{_q(c["ref"])}") (value "{_q(c["value"])}") '
                 f'(footprint "{_q(fp)}") '
                 f'(libsource (lib "{footprint_lib}") (part "{_q(c["symbol"])}")))')
    L.append("  )")
    L.append("  (nets")
    for i, n in enumerate(nets, start=1):
        L.append(f'    (net (code "{i}") (name "{_q(n["name"])}")')
        for m in n["members"]:
            L.append(f'      (node (ref "{_q(m["ref"])}") (pin "{_q(m["pin"])}") '
                     f'(pinfunction "{_q(m["pin_name"])}") (pintype "{m["etype"]}"))')
        L.append("    )")
    L.append("  )")
    L.append(")")
    return "\n".join(L) + "\n"


SPICE_PREFIX = {"R": "R", "C": "C", "CP": "C", "L": "L", "D": "D", "LED": "D",
                "D_ZENER": "D", "D_SCHOTTKY": "D", "Q_NPN": "Q", "Q_PNP": "Q",
                "Q_NMOS": "M", "Q_PMOS": "M"}


def to_spice(sch: Schematic) -> str:
    """导出 SPICE 网表（只含基础器件，IC 用 X 占位）。"""
    nets = sch.nets_detail()
    pin_net = {}
    for n in nets:
        for m in n["members"]:
            pin_net[(m["ref"], m["pin"])] = n["name"].replace("$", "_")
    L = [f"* {sch.name}  (generated by pcbmt {SCHEMATIC_VERSION})"]
    by_ref = {}
    for sh in sch.sheets:
        for c in sh["components"]:
            if c["symbol"] in POWER_SYMBOLS:
                continue
            by_ref[c["ref"]] = c
    for ref in sorted(by_ref):
        c = by_ref[ref]
        info = SYMBOLS.get(c["symbol"])
        if not info:
            continue
        pre = SPICE_PREFIX.get(c["symbol"], "X")
        nodes = []
        for pin in info["pins"]:
            nodes.append(pin_net.get((ref, pin[0]), "NC"))
        value = (c.get("value") or "").split()[0] if c.get("value") else ""
        if pre == "X":
            L.append(f"{ref} {' '.join(nodes)} {c['symbol']}   ; {value}")
        else:
            L.append(f"{ref} {' '.join(nodes)} {value or '1'}")
    L.append(".end")
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------
# 设计断言检查（对标 dsh-kicad check_design：需求写成数值断言，由工具判定）
# --------------------------------------------------------------------------
_VALUE_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6,
               "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9,
               "meg": 1e6, "MEG": 1e6, "Meg": 1e6}


def parse_value(text) -> Optional[float]:
    """解析元件值里的 SI 数值：10k→10000、100nF→1e-7、4.7u→4.7e-6、4R7→4.7、2.2MΩ→2.2e6。

    解析不了返回 None（对应检查记为 cannot_verify，绝不算通过）。
    """
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d+)R(\d+)", s)  # 4R7 → 4.7
    if m:
        try:
            return float(f"{m.group(1)}.{m.group(2)}")
        except ValueError:
            return None
    m = re.fullmatch(r"([0-9]*\.?[0-9]+)\s*([pnuµμmkKMG]|meg|MEG|Meg)?\s*[A-Za-zΩµμ]*", s)
    if not m:
        return None
    try:
        num = float(m.group(1))
    except ValueError:
        return None
    mult = _VALUE_MULT.get(m.group(2) or "", 1.0)
    return num * mult


def _norm_expect(v, kind_hint: str = "") -> Optional[float]:
    """断言里的 min/max 支持数值或 SI 字符串（"10k" / "100n"）。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return parse_value(v)


def check_design(sch: "Schematic", checks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """原理图设计断言检查。每条检查是一个 dict，支持 4 类：

    - ``{"kind":"led_current","led":"D1","min":0.002,"max":0.02,"rail":"VCC","rail_voltage":3.3,"vf":2.0}``
      LED 电流 = (导轨电压 − Vf) / 串联电阻（电阻接到 rail 网，或接到含 GND 的网做低边限流）
    - ``{"kind":"resistance","between":["SDA","VCC"],"min":1000,"max":100000}``
      两网络之间直连电阻的阻值范围（上拉/下拉/串联限流；多个并联取等效值）
    - ``{"kind":"capacitance","between":["3V3","GND"],"min":1e-6,"max":1e-3}``
      两网络之间所有电容之和（去耦容量；没有电容则实测 0，属于可判定的失败）
    - ``{"kind":"same_net","includes":["U1.8","C1.1"],"net":"VCC"}``
      指定引脚必须共网（可选再校验网络名）

    min/max 支持数值或 SI 字符串（"10k"、"100n"）。
    **无法验证 ≠ 通过**：依据不足的检查返回 cannot_verify，整体 ok=False —— 与 dsh-kicad 同一哲学。
    """
    results: List[Dict[str, Any]] = []
    nets = sch.nets_detail()
    pin2net: Dict[Tuple[str, str], str] = {}
    for n in nets:
        for m in n["members"]:
            pin2net[(m["ref"], m["pin"])] = n["name"]
    net_names = {n["name"] for n in nets}
    comps = {c["ref"]: c for sh in sch.sheets for c in sh["components"]}
    ref_pins = sch.netlist_by_ref()  # {ref: {pin: net}}

    def pins_of(ref: str) -> Dict[str, str]:
        return ref_pins.get(ref, {})

    def _resistor_nets(r: str) -> Optional[set]:
        vals = set(pins_of(r).values())
        return vals if len(vals) == 2 else None

    for i, ch in enumerate(checks):
        cid = str(ch.get("id") or f"chk{i + 1}")
        kind = str(ch.get("kind") or "")
        base = dict(id=cid, kind=kind)

        def cv(status, actual=None, expect=None, message=""):
            base.update(status=status, actual=actual, expect=expect, message=message)
            results.append(base)

        if kind == "led_current":
            led = str(ch.get("led") or "")
            rail = str(ch.get("rail") or "")
            rail_v = ch.get("rail_voltage")
            vf = ch.get("vf", 2.0)
            if led not in comps:
                cv("cannot_verify", message=f"原理图里没有位号 {led}")
                continue
            if rail_v is None or rail not in net_names:
                cv("cannot_verify", message="需要给出 rail（电源网络名）与 rail_voltage（该网络电压），才能数值判定")
                continue
            lpins = pins_of(led)
            lnets = set(lpins.values())
            if len(lnets) != 2:
                cv("cannot_verify", message=f"{led} 的引脚没有全部连上（当前 {len(lnets)} 个网络）")
                continue
            r_val = None
            r_ref = None
            for ref in comps:
                if not ref.upper().startswith("R"):
                    continue
                vs = _resistor_nets(ref)
                if not vs:
                    continue
                other = vs - lnets
                if len(other) == 1:
                    o = next(iter(other))
                    if o == rail or "GND" in o.upper():
                        v = parse_value(comps[ref].get("value"))
                        if v and v > 0:
                            r_val, r_ref = v, ref
                            break
            if r_val is None:
                cv("cannot_verify",
                   message=f"没有找到 {led} 的串联电阻（一只脚在 LED 网络、另一只脚在 {rail} 或 GND 类网络）")
                continue
            cur = (float(rail_v) - float(vf)) / r_val
            lo, hi = _norm_expect(ch.get("min")), _norm_expect(ch.get("max"))
            ok = (lo is None or cur >= lo) and (hi is None or cur <= hi)
            cv("pass" if ok else "fail",
               actual=round(cur * 1000, 2), expect=f"{lo or 0}~{hi or '∞'} A",
               message=f"{led} 电流 ≈ ({rail_v:g}−{vf:g})V / {r_ref}={r_val:g}Ω = {cur * 1000:.1f} mA"
                       + ("" if ok else "，超出断言范围"))

        elif kind == "resistance":
            between = ch.get("between") or []
            if len(between) != 2:
                cv("cannot_verify", message="resistance 断言需要 between: [网络A, 网络B]")
                continue
            a, b = str(between[0]), str(between[1])
            vals = []
            for ref in comps:
                if not ref.upper().startswith("R"):
                    continue
                vs = _resistor_nets(ref)
                if vs and set(map(str, between)) == vs:
                    v = parse_value(comps[ref].get("value"))
                    if v:
                        vals.append((ref, v))
            if not vals:
                cv("cannot_verify", message=f"{a} 与 {b} 之间没有直连电阻，无法判定")
                continue
            if len(vals) == 1:
                eq = vals[0][1]
                detail = f"{vals[0][0]}={vals[0][1]:g}Ω"
            else:  # 并联等效
                eq = 1.0 / sum(1.0 / v for _, v in vals)
                detail = " ∥ ".join(f"{r}={v:g}Ω" for r, v in vals)
            lo, hi = _norm_expect(ch.get("min")), _norm_expect(ch.get("max"))
            ok = (lo is None or eq >= lo) and (hi is None or eq <= hi)
            cv("pass" if ok else "fail",
               actual=round(eq, 2), expect=f"{lo or 0}~{hi or '∞'} Ω",
               message=f"{a}↔{b} 等效电阻 {detail} = {eq:g}Ω" + ("" if ok else "，超出断言范围"))

        elif kind == "capacitance":
            between = ch.get("between") or []
            if len(between) != 2:
                cv("cannot_verify", message="capacitance 断言需要 between: [网络A, 网络B]")
                continue
            a, b = str(between[0]), str(between[1])
            total, parts = 0.0, []
            for ref in comps:
                if not ref.upper().startswith("C"):
                    continue
                vs = _resistor_nets(ref)
                if vs and set(map(str, between)) == vs:
                    v = parse_value(comps[ref].get("value"))
                    if v:
                        total += v
                        parts.append(f"{ref}={v:g}F")
            lo, hi = _norm_expect(ch.get("min")), _norm_expect(ch.get("max"))
            ok = (lo is None or total >= lo) and (hi is None or total <= hi)
            cv("pass" if ok else "fail",
               actual=total, expect=f"{lo or 0}~{hi or '∞'} F",
               message=f"{a}↔{b} 电容合计 {' + '.join(parts) if parts else '0（没有电容）'} = {total:g}F"
                       + ("" if ok else "，超出断言范围"))

        elif kind == "same_net":
            includes = [str(x) for x in (ch.get("includes") or [])]
            want_net = ch.get("net")
            if not includes:
                cv("cannot_verify", message="same_net 断言需要 includes: [\"位号.引脚\", ...]")
                continue
            got = []
            for item in includes:
                if "." not in item:
                    got = None
                    break
                r, p = item.split(".", 1)
                n = pin2net.get((r, p))
                if n is None:
                    got = None
                    break
                got.append(n)
            if got is None:
                cv("cannot_verify", message=f"引脚 {item} 不在网表里（位号或引脚号不对）")
                continue
            uniq = set(got)
            if len(uniq) != 1:
                cv("fail", actual=sorted(uniq), expect="同一网络",
                   message=f"{', '.join(includes)} 没有共网：{' / '.join(sorted(uniq))}")
                continue
            actual = next(iter(uniq))
            if want_net and actual != str(want_net):
                cv("fail", actual=actual, expect=str(want_net),
                   message=f"这些引脚共网于 {actual}，断言要求 {want_net}")
                continue
            cv("pass", actual=actual, message=f"{', '.join(includes)} 共网于 {actual}")

        else:
            cv("cannot_verify", message=f"未知断言类型 {kind!r}（支持 led_current / resistance / capacitance / same_net）")

    n_pass = sum(1 for r in results if r["status"] == "pass")
    n_fail = sum(1 for r in results if r["status"] == "fail")
    n_cv = sum(1 for r in results if r["status"] == "cannot_verify")
    return dict(ok=n_fail == 0 and n_cv == 0 and bool(results),
                pass_count=n_pass, fail_count=n_fail, cannot_verify_count=n_cv,
                results=results,
                summary=(f"设计断言 {n_pass}/{len(results)} 全部通过"
                         if n_fail == 0 and n_cv == 0 and results else
                         f"设计断言：通过 {n_pass}，失败 {n_fail}，无法验证 {n_cv}"
                         + ("（无法验证不算通过，请补全依据）" if n_cv else "")))


# --------------------------------------------------------------------------
# 渲染 SVG
# --------------------------------------------------------------------------
def _arc_path(cx, cy, r, a1, a2) -> str:
    x1, y1 = cx + r * math.cos(math.radians(a1)), cy + r * math.sin(math.radians(a1))
    x2, y2 = cx + r * math.cos(math.radians(a2)), cy + r * math.sin(math.radians(a2))
    large = 1 if abs(a2 - a1) > 180 else 0
    sweep = 1 if a2 > a1 else 0
    return f"M {x1:.3f},{y1:.3f} A {r:.3f},{r:.3f} 0 {large},{sweep} {x2:.3f},{y2:.3f}"


def render_svg(sch: Schematic, scale: float = 4.0, theme: str = "dark",
               sheet_index: int = 0) -> str:
    sh = sch.sheet(sheet_index)
    W, H = sh.get("width", 210.0), sh.get("height", 148.0)
    if theme == "light":
        bg, ink, wirec, lbl, gridc = "#ffffff", "#1a1a1a", "#0b6b3a", "#0b4f8a", "#e8eef5"
    else:
        bg, ink, wirec, lbl, gridc = "#0f1419", "#e6eef7", "#3ddc97", "#4fa8ff", "#182230"

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W*scale:.0f}" height="{H*scale:.0f}" '
           f'viewBox="0 0 {W:.2f} {H:.2f}">',
           f'<rect x="0" y="0" width="{W}" height="{H}" fill="{bg}"/>']
    # 网格
    out.append(f'<g stroke="{gridc}" stroke-width="0.08">')
    for x in range(0, int(W) + 1, 10):
        out.append(f'<line x1="{x}" y1="0" x2="{x}" y2="{H}"/>')
    for y in range(0, int(H) + 1, 10):
        out.append(f'<line x1="0" y1="{y}" x2="{W}" y2="{y}"/>')
    out.append('</g>')

    # 导线
    out.append(f'<g stroke="{wirec}" stroke-width="0.35" fill="none">')
    for w in sh["wires"]:
        out.append(f'<line x1="{w["start"][0]:.3f}" y1="{w["start"][1]:.3f}" '
                   f'x2="{w["end"][0]:.3f}" y2="{w["end"][1]:.3f}"/>')
    out.append('</g>')
    # 结点
    for j in sh["junctions"]:
        out.append(f'<circle cx="{j["x"]:.3f}" cy="{j["y"]:.3f}" r="0.45" fill="{wirec}"/>')

    # 元件
    for comp in sh["components"]:
        info = SYMBOLS.get(comp["symbol"])
        if not info:
            continue
        tf = f'translate({comp["x"]:.3f},{comp["y"]:.3f}) rotate({comp["rotation"]:.1f})' \
             + (' scale(-1,1)' if comp.get("mirror") else '')
        out.append(f'<g transform="{tf}">')
        out.append(f'<g stroke="{ink}" stroke-width="0.3" fill="none">')
        for prim in info["body"]:
            kind = prim[0]
            if kind == "line":
                out.append(f'<line x1="{prim[1]}" y1="{prim[2]}" x2="{prim[3]}" y2="{prim[4]}"/>')
            elif kind == "rect":
                out.append(f'<rect x="{prim[1]}" y="{prim[2]}" width="{prim[3]}" height="{prim[4]}"/>')
            elif kind == "circle":
                out.append(f'<circle cx="{prim[1]}" cy="{prim[2]}" r="{prim[3]}"/>')
            elif kind == "arc":
                out.append(f'<path d="{_arc_path(prim[1], prim[2], prim[3], prim[4], prim[5])}"/>')
            elif kind == "poly":
                pts = list(prim[1:])
                s = " ".join(f"{pts[i]},{pts[i+1]}" for i in range(0, len(pts) - 1, 2))
                out.append(f'<polyline points="{s}"/>')
            elif kind == "text":
                out.append(f'<text x="{prim[1]}" y="{prim[2]}" font-size="{prim[4]}" '
                           f'fill="{ink}" stroke="none" text-anchor="middle" '
                           f'font-family="monospace">{prim[3]}</text>')
        out.append('</g>')
        # 引脚
        for pin in info["pins"]:
            px, py = pin[2], pin[3]
            d = {"down": (0, 2.54), "up": (0, -2.54), "left": (-2.54, 0), "right": (2.54, 0)}[pin[4]]
            out.append(f'<line x1="{px}" y1="{py}" x2="{px+d[0]}" y2="{py+d[1]}" '
                       f'stroke="{ink}" stroke-width="0.3"/>')
            out.append(f'<circle cx="{px}" cy="{py}" r="0.22" fill="{wirec}"/>')
        # 位号与值
        out.append(f'<text x="{info["w"]/2+1.2:.2f}" y="{-info["h"]/2:.2f}" font-size="2.2" '
                   f'fill="{ink}" font-family="monospace">{comp["ref"]}</text>')
        out.append(f'<text x="{info["w"]/2+1.2:.2f}" y="{-info["h"]/2+2.6:.2f}" font-size="1.8" '
                   f'fill="{lbl}" font-family="monospace">{comp.get("value","")}</text>')
        out.append('</g>')

    # 局部标签
    for lb in sh["labels"]:
        out.append(f'<text x="{lb["x"]:.3f}" y="{lb["y"]-0.8:.3f}" font-size="2.0" fill="{lbl}" '
                   f'font-family="monospace">{_esc(lb["text"])}</text>')
    # 全局标签
    for lb in sh["glabels"]:
        out.append(f'<polygon points="{lb["x"]:.2f},{lb["y"]-1.2:.2f} {lb["x"]+1.2:.2f},{lb["y"]:.2f} '
                   f'{lb["x"]:.2f},{lb["y"]+1.2:.2f} {lb["x"]-1.2:.2f},{lb["y"]:.2f}" fill="{lbl}" opacity="0.5"/>')
        out.append(f'<text x="{lb["x"]+1.8:.3f}" y="{lb["y"]+0.8:.3f}" font-size="2.0" fill="{lbl}" '
                   f'font-family="monospace">{_esc(lb["text"])}</text>')
    # 电源符号
    for p in sh["powers"]:
        x, y = p["x"], p["y"]
        if p["kind"] == "GND":
            out.append(f'<line x1="{x}" y1="{y}" x2="{x}" y2="{y+2}" stroke="{ink}" stroke-width="0.3"/>')
            out.append(f'<line x1="{x-2.6}" y1="{y+2}" x2="{x+2.6}" y2="{y+2}" stroke="{ink}" stroke-width="0.3"/>')
            out.append(f'<line x1="{x-1.7}" y1="{y+3.2}" x2="{x+1.7}" y2="{y+3.2}" stroke="{ink}" stroke-width="0.3"/>')
            out.append(f'<line x1="{x-0.8}" y1="{y+4.4}" x2="{x+0.8}" y2="{y+4.4}" stroke="{ink}" stroke-width="0.3"/>')
            out.append(f'<text x="{x+3.4}" y="{y+3:.2f}" font-size="2.0" fill="{lbl}" '
                       f'font-family="monospace">{_esc(p["net"])}</text>')
        else:
            out.append(f'<line x1="{x}" y1="{y}" x2="{x}" y2="{y-2.5}" stroke="{ink}" stroke-width="0.3"/>')
            out.append(f'<line x1="{x-2.5}" y1="{y-2.5}" x2="{x+2.5}" y2="{y-2.5}" stroke="{ink}" stroke-width="0.3"/>')
            out.append(f'<text x="{x+3.4}" y="{y-2:.2f}" font-size="2.0" fill="{lbl}" '
                       f'font-family="monospace">{_esc(p["net"])}</text>')

    # 文字
    for t in sh["texts"]:
        out.append(f'<text x="{t["x"]:.3f}" y="{t["y"]:.3f}" font-size="{t["size"]}" '
                   f'fill="{ink}" font-family="monospace">{_esc(t["text"])}</text>')

    # 图框
    out.append(f'<rect x="5" y="5" width="{W-10}" height="{H-10}" fill="none" '
               f'stroke="{lbl}" stroke-width="0.2" opacity="0.6"/>')
    out.append(f'<text x="8" y="{H-8}" font-size="3" fill="{ink}" font-family="monospace">'
               f'{_esc(sch.name)} / {_esc(sh["name"])}</text>')
    out.append('</svg>')
    return "\n".join(out)


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --------------------------------------------------------------------------
# 批量重编号（对标嘉立创EDA「位号重排」）
# --------------------------------------------------------------------------
def renumber(sch: "Schematic", start: int = 1,
             families: Optional[Sequence[str]] = None) -> Dict[str, str]:
    """按位置批量重排位号（先上后下、自左向右，行按 y 每 5mm 量化），返回 {旧: 新}。

    只处理带字母前缀的位号（R1→R 族），同前缀一族分别编号；
    用两阶段改名（旧→临时→新）避免位号互相覆盖。
    """
    items = []
    for si, s in enumerate(sch.sheets):
        for c in s["components"]:
            m = re.match(r"^([A-Za-z]+)\d+$", str(c["ref"]))
            if not m:
                continue
            prefix = m.group(1)
            if families and prefix not in families:
                continue
            items.append((prefix, str(c["ref"]), float(c["x"]), float(c["y"]), si))
    if not items:
        return {}

    def order_key(it):
        _, _, x, y, si = it
        return (round(y / 5.0), x, si)

    plan: List[Tuple[str, str]] = []           # (旧, 新)
    for prefix in sorted({it[0] for it in items}):
        fam = sorted([it for it in items if it[0] == prefix], key=order_key)
        n = start
        for it in fam:
            plan.append((it[1], f"{prefix}{n}"))
            n += 1
    real = [(o, w) for o, w in plan if o != w]

    for i, (old, _) in enumerate(real):
        comp, _ = sch.find_component(old)
        comp["ref"] = f"__ren{i}__"
    for i, (old, new) in enumerate(real):
        comp, _ = sch.find_component(f"__ren{i}__")
        comp["ref"] = new
    return dict(real)
