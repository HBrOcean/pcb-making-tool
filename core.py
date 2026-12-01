"""
PCBMakingTool Core —— 零依赖「可编辑 PCB」设计内核
=============================================
纯 Python 标准库实现，无任何第三方依赖。

能力：
  * 数据模型：板框 / 元件 / 焊盘 / 走线 / 过孔 / 丝印 / 网络
  * 内置常见封装库（0603/0805/SOT-23/SOIC-8/DIP-8/排针/QFP-32/TO-220...）
  * 编辑操作：放置/移动/旋转/删除元件、画线、过孔、改板框、对齐、阵列
  * 自动布线：同网络焊盘的 MST + 45 度折线，撞线自动翻层
  * 检查：DRC（线宽/间距/短路/板边距）+ 网络连通性
  * 渲染：SVG（按层着色，可用于预览/文档/邮件）
  * 导出：KiCad 8 .kicad_pcb / Gerber RS-274X / Excellon 钻孔 / BOM CSV / 网表
  * 导入：解析已有 .kicad_pcb
"""
from __future__ import annotations

import csv
import hashlib
import heapq
import io
import json
import math
import os
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

VERSION = "2.2.0"
MM = 1.0
LAYERS = ("F.Cu", "B.Cu", "F.SilkS", "B.SilkS", "Edge.Cuts")
COPPER_LAYERS = ("F.Cu", "B.Cu")

# --------------------------------------------------------------------------
# 工艺档位（数据来自嘉立创公开工艺能力，2024-2025）
#   https://www.jlc.com/portal/q7i35541.html
# --------------------------------------------------------------------------
PROCESS_PROFILES: Dict[str, Dict[str, Any]] = {
    "jlc_standard": {
        "label": "嘉立创 1oz 双面常规（5/5mil）",
        "note": "最稳妥的量产档：线宽/线距 0.127mm，过孔 0.3/0.6mm",
        "min_track_width": 0.127,
        "min_clearance": 0.127,
        "min_pad_gap": 0.127,
        "min_edge_clearance": 0.3,      # CNC 锣边 0.3 / V-CUT 0.4
        "min_via_drill": 0.3,
        "min_via_dia": 0.6,
        "min_drill": 0.3,
        "min_annular_ring": 0.13,
        "min_hole_gap": 0.254,          # 孔边到孔边
        "min_mask_sliver": 0.1,         # 阻焊桥
        "mask_expansion": 0.05,         # 阻焊单边外扩
        "min_silk_width": 0.15,
        "min_text_height": 0.8,
        "silk_to_pad": 0.0,
    },
    "jlc_tight": {
        "label": "嘉立创 1oz 双面高精（4/4mil）",
        "note": "能力边界档：线宽/线距 0.1mm，过孔 0.3/0.5mm，需加价且良率下降",
        "min_track_width": 0.1,
        "min_clearance": 0.1,
        "min_pad_gap": 0.1,
        "min_edge_clearance": 0.3,
        "min_via_drill": 0.3,
        "min_via_dia": 0.5,
        "min_drill": 0.3,
        "min_annular_ring": 0.1,
        "min_hole_gap": 0.254,
        "min_mask_sliver": 0.1,
        "mask_expansion": 0.05,
        "min_silk_width": 0.15,
        "min_text_height": 0.8,
        "silk_to_pad": 0.0,
    },
    "jlc_2oz": {
        "label": "嘉立创 2oz 双面（6.5/6.5mil）",
        "note": "大电流档：线宽/线距 0.16mm，过孔 0.3/0.7mm",
        "min_track_width": 0.16,
        "min_clearance": 0.16,
        "min_pad_gap": 0.16,
        "min_edge_clearance": 0.3,
        "min_via_drill": 0.3,
        "min_via_dia": 0.7,
        "min_drill": 0.3,
        "min_annular_ring": 0.18,
        "min_hole_gap": 0.254,
        "min_mask_sliver": 0.1,
        "mask_expansion": 0.05,
        "min_silk_width": 0.15,
        "min_text_height": 0.8,
        "silk_to_pad": 0.0,
    },
    "prototype": {
        "label": "教学/手工打样（宽松）",
        "note": "热转印/感光板常用档，线宽 0.2mm 起，容错高",
        "min_track_width": 0.2,
        "min_clearance": 0.2,
        "min_pad_gap": 0.2,
        "min_edge_clearance": 0.5,
        "min_via_drill": 0.4,
        "min_via_dia": 0.8,
        "min_drill": 0.4,
        "min_annular_ring": 0.2,
        "min_hole_gap": 0.4,
        "min_mask_sliver": 0.15,
        "mask_expansion": 0.05,
        "min_silk_width": 0.2,
        "min_text_height": 1.0,
        "silk_to_pad": 0.0,
    },
}

DEFAULT_RULES: Dict[str, float] = {
    k: v for k, v in PROCESS_PROFILES["jlc_standard"].items()
    if isinstance(v, (int, float))
}

LAYER_COLORS = {
    "F.Cu": "#e04b3a",
    "B.Cu": "#2f7de1",
    "F.SilkS": "#f2f2f2",
    "B.SilkS": "#9aa7b4",
    "Edge.Cuts": "#ffd24a",
    "pad": "#c9a227",
    "via": "#b8c1cc",
    "drill": "#101418",
}


class PCBError(Exception):
    """内核抛出的可读错误，插件层会把它转成友好的提示。"""


# --------------------------------------------------------------------------
# 几何工具
# --------------------------------------------------------------------------
def _pt_seg_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / l2
    t = 0.0 if t < 0 else (1.0 if t > 1 else t)
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _seg_intersect(p1, p2, p3, p4) -> bool:
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    d1 = cross(p3, p4, p1)
    d2 = cross(p3, p4, p2)
    d3 = cross(p1, p2, p3)
    d4 = cross(p1, p2, p4)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return True
    # 处理共线/端点接触的退化情况
    eps = 1e-9
    if abs(d1) < eps and _pt_seg_dist(p1[0], p1[1], *p3, *p4) < 1e-9:
        return True
    if abs(d2) < eps and _pt_seg_dist(p2[0], p2[1], *p3, *p4) < 1e-9:
        return True
    return False


def seg_seg_dist(a, b, c, d) -> float:
    if _seg_intersect(a, b, c, d):
        return 0.0
    return min(
        _pt_seg_dist(a[0], a[1], c[0], c[1], d[0], d[1]),
        _pt_seg_dist(b[0], b[1], c[0], c[1], d[0], d[1]),
        _pt_seg_dist(c[0], c[1], a[0], a[1], b[0], b[1]),
        _pt_seg_dist(d[0], d[1], a[0], a[1], b[0], b[1]),
    )


def _pt_aabb_dist(px: float, py: float, hw: float, hh: float) -> float:
    dx = abs(px) - hw
    dy = abs(py) - hh
    if dx <= 0 and dy <= 0:
        return 0.0
    return math.hypot(max(dx, 0.0), max(dy, 0.0))


def _seg_hits_aabb(ax, ay, bx, by, hw, hh) -> bool:
    """Liang-Barsky 线段-轴对齐矩形相交判定。"""
    t0, t1 = 0.0, 1.0
    dx, dy = bx - ax, by - ay
    for pv, qv in ((-dx, ax + hw), (dx, hw - ax), (-dy, ay + hh), (dy, hh - ay)):
        if abs(pv) < 1e-12:
            if qv < 0:
                return False
        else:
            t = qv / pv
            if pv < 0:
                if t > t1:
                    return False
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return False
                if t < t1:
                    t1 = t
    return t0 <= t1


def seg_rect_dist(a, b, cx: float, cy: float, w: float, h: float, rot: float) -> float:
    """线段到（可旋转）矩形的**精确**距离；相交返回 0。"""
    ax, ay = rotate_pt(a[0] - cx, a[1] - cy, -rot)
    bx, by = rotate_pt(b[0] - cx, b[1] - cy, -rot)
    hw, hh = w / 2.0, h / 2.0
    if _seg_hits_aabb(ax, ay, bx, by, hw, hh):
        return 0.0
    d = min(_pt_aabb_dist(ax, ay, hw, hh), _pt_aabb_dist(bx, by, hw, hh))
    for px, py in ((hw, hh), (-hw, hh), (hw, -hh), (-hw, -hh)):
        d = min(d, _pt_seg_dist(px, py, ax, ay, bx, by))
    return d


def rect_rect_dist(r1, r2) -> float:
    """两个旋转矩形 (cx,cy,w,h,rot) 之间的精确距离；相交/包含返回 0。"""
    cx1, cy1, w1, h1, rot1 = r1
    cx2, cy2, w2, h2, rot2 = r2
    corners = []
    for sx, sy in ((1, 1), (-1, 1), (-1, -1), (1, -1)):
        rx, ry = rotate_pt(sx * w1 / 2.0, sy * h1 / 2.0, rot1)
        corners.append((cx1 + rx, cy1 + ry))
    d = 1e18
    for i in range(4):
        d = min(d, seg_rect_dist(corners[i], corners[(i + 1) % 4], cx2, cy2, w2, h2, rot2))
        if d == 0.0:
            return 0.0
    # 处理「r2 完全被 r1 包含」的情况
    for sx, sy in ((1, 1), (-1, 1), (-1, -1), (1, -1)):
        rx, ry = rotate_pt(sx * w2 / 2.0, sy * h2 / 2.0, rot2)
        px, py = rotate_pt(cx2 + rx - cx1, cy2 + ry - cy1, -rot1)
        if abs(px) <= w1 / 2.0 and abs(py) <= h1 / 2.0:
            return 0.0
    return d


def rotate_pt(px: float, py: float, deg: float) -> Tuple[float, float]:
    if not deg:
        return px, py
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return px * c - py * s, px * s + py * c


def round_n(v: float, n: int = 4) -> float:
    return float(f"{v:.{n}f}")


def _rect_aabb(cx: float, cy: float, w: float, h: float, rot: float) -> Tuple[float, float, float, float]:
    """旋转矩形的轴对齐包围盒 (x0, y0, x1, y1)。"""
    r = math.radians(rot or 0.0)
    c, s = abs(math.cos(r)), abs(math.sin(r))
    hw = (w * c + h * s) / 2.0
    hh = (w * s + h * c) / 2.0
    return (cx - hw, cy - hh, cx + hw, cy + hh)


def _aabb_gap(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    """两个轴对齐包围盒的间距（负值=重叠深度，取两轴重叠的最大值）。"""
    dx = max(a[0], b[0]) - min(a[2], b[2])
    dy = max(a[1], b[1]) - min(a[3], b[3])
    if dx < 0 and dy < 0:
        return max(dx, dy)
    return max(dx, dy)


def _parallel_overlap_len(a1, a2, b1, b2) -> float:
    """两条共线/平行线段沿轴向的重叠长度（不平行返回 0）。"""
    d = (a2[0] - a1[0], a2[1] - a1[1])
    la = math.hypot(d[0], d[1])
    if la < 1e-9:
        return 0.0
    ux, uy = d[0] / la, d[1] / la
    db = (b2[0] - b1[0], b2[1] - b1[1])
    lb = math.hypot(db[0], db[1])
    if lb < 1e-9:
        return 0.0
    cross = abs(ux * db[1] / lb - uy * db[0] / lb)
    if cross > 0.05:  # 夹角 > ~3°，不算平行
        return 0.0
    pa = (0.0, la)
    pb = sorted(((b1[0] - a1[0]) * ux + (b1[1] - a1[1]) * uy,
                 (b2[0] - a1[0]) * ux + (b2[1] - a1[1]) * uy))
    return max(0.0, min(pa[1], pb[1]) - max(pa[0], pb[0]))


def ipc2221_width(current_a: float, delta_t: float = 10.0, copper_oz: float = 1.0,
                  internal: bool = False) -> float:
    """IPC-2221 载流线宽（mm）。外层 k=0.048，内层 k=0.024；铜厚 1oz≈0.035mm。"""
    k = 0.024 if internal else 0.048
    area_mil2 = (current_a / (k * (delta_t ** 0.44))) ** (1.0 / 0.725)
    t_mm = max(copper_oz, 0.5) * 0.035
    return area_mil2 * 0.00064516 / t_mm


# --------------------------------------------------------------------------
# 封装库
# --------------------------------------------------------------------------
# pad 元组: (number, x, y, w, h, shape, drill, type)
# shape: rect | roundrect | circle | oval ; type: smd | tht
FOOTPRINTS: Dict[str, Dict[str, Any]] = {}


def _fp(name: str, desc: str, body: Tuple[float, float], pads, silk=None, courtyard=None):
    FOOTPRINTS[name] = dict(name=name, desc=desc, body=body, pads=pads,
                            silk=silk or [], courtyard=courtyard or ())


def _quad_pads(pitch: float, count_per_side: int, body: float, pad_along: float, pad_out: float,
               offset: float, start_num: int = 1, rot: float = 0.0, shape="rect"):
    """生成四边 QFP/QFN 焊盘。

    pad_along = 沿边方向的焊盘宽度（pitch 方向）
    pad_out   = 垂直于边的焊盘长度（伸出方向）
    左边/右边：尺寸 (pad_out, pad_along)；上边/下边：尺寸 (pad_along, pad_out)
    """
    pads = []
    n = start_num
    span = (count_per_side - 1) * pitch
    arr = [-span / 2 + i * pitch for i in range(count_per_side)]
    for y in arr:  # 左边：从下往上
        pads.append((str(n), -offset, -y, pad_out, pad_along, shape, 0, "smd"))
        n += 1
    for x in arr:  # 下边：从左往右
        pads.append((str(n), x, offset, pad_along, pad_out, shape, 0, "smd"))
        n += 1
    for y in arr[::-1]:  # 右边：从上往下
        pads.append((str(n), offset, -y, pad_out, pad_along, shape, 0, "smd"))
        n += 1
    for x in arr[::-1]:  # 上边：从右往左
        pads.append((str(n), x, -offset, pad_along, pad_out, shape, 0, "smd"))
        n += 1
    return pads


_fp("R_0603", "0603 电阻/电容 (1.6x0.8mm)", (1.6, 0.8), [
    ("1", -0.7375, 0, 0.8, 0.95, "roundrect", 0, "smd"),
    ("2", 0.7375, 0, 0.8, 0.95, "roundrect", 0, "smd"),
])
_fp("R_0805", "0805 电阻/电容 (2.0x1.25mm)", (2.0, 1.25), [
    ("1", -0.9125, 0, 1.0, 1.45, "roundrect", 0, "smd"),
    ("2", 0.9125, 0, 1.0, 1.45, "roundrect", 0, "smd"),
])
_fp("R_1206", "1206 电阻/电容 (3.2x1.6mm)", (3.2, 1.6), [
    ("1", -1.475, 0, 1.15, 1.8, "roundrect", 0, "smd"),
    ("2", 1.475, 0, 1.15, 1.8, "roundrect", 0, "smd"),
])
_fp("LED_0805", "0805 LED", (2.0, 1.25), [
    ("1", -0.9375, 0, 1.0, 1.2, "rect", 0, "smd"),
    ("2", 0.9375, 0, 1.0, 1.2, "rect", 0, "smd"),
], silk=[(-0.6, -0.75, 0.5, 1.4)])
_fp("SOT-23", "SOT-23 三极管/MOS", (2.9, 1.3), [
    ("1", -0.95, 0.95, 0.9, 1.0, "roundrect", 0, "smd"),
    ("2", 0.95, 0.95, 0.9, 1.0, "roundrect", 0, "smd"),
    ("3", 0.0, -0.95, 0.9, 1.0, "roundrect", 0, "smd"),
])
_fp("SOT-23-5", "SOT-23-5", (2.9, 1.6), [
    ("1", -0.95, 1.1, 0.6, 1.0, "roundrect", 0, "smd"),
    ("2", 0.0, 1.1, 0.6, 1.0, "roundrect", 0, "smd"),
    ("3", 0.95, 1.1, 0.6, 1.0, "roundrect", 0, "smd"),
    ("4", 0.95, -1.1, 0.6, 1.0, "roundrect", 0, "smd"),
    ("5", -0.95, -1.1, 0.6, 1.0, "roundrect", 0, "smd"),
])
_fp("SOIC-8", "SOIC-8 (1.27mm)", (4.9, 3.9), [
    ("1", -2.7, -1.905, 1.55, 0.6, "roundrect", 0, "smd"),
    ("2", -2.7, -0.635, 1.55, 0.6, "roundrect", 0, "smd"),
    ("3", -2.7, 0.635, 1.55, 0.6, "roundrect", 0, "smd"),
    ("4", -2.7, 1.905, 1.55, 0.6, "roundrect", 0, "smd"),
    ("5", 2.7, 1.905, 1.55, 0.6, "roundrect", 0, "smd"),
    ("6", 2.7, 0.635, 1.55, 0.6, "roundrect", 0, "smd"),
    ("7", 2.7, -0.635, 1.55, 0.6, "roundrect", 0, "smd"),
    ("8", 2.7, -1.905, 1.55, 0.6, "roundrect", 0, "smd"),
])
_fp("DIP-8", "DIP-8 直插 (2.54mm)", (8.0, 6.6), [
    ("1", -3.81, -3.81, 1.6, 1.6, "rect", 0.8, "tht"),
    ("2", -3.81, -1.27, 1.6, 1.6, "circle", 0.8, "tht"),
    ("3", -3.81, 1.27, 1.6, 1.6, "circle", 0.8, "tht"),
    ("4", -3.81, 3.81, 1.6, 1.6, "circle", 0.8, "tht"),
    ("5", 3.81, 3.81, 1.6, 1.6, "circle", 0.8, "tht"),
    ("6", 3.81, 1.27, 1.6, 1.6, "circle", 0.8, "tht"),
    ("7", 3.81, -1.27, 1.6, 1.6, "circle", 0.8, "tht"),
    ("8", 3.81, -3.81, 1.6, 1.6, "circle", 0.8, "tht"),
])
_fp("HDR-1x4", "排针 1x4 直插 (2.54mm)", (10.16, 2.54), [
    (str(i + 1), -3.81 + i * 2.54, 0, 1.7, 1.7, "rect" if i == 0 else "circle", 1.0, "tht")
    for i in range(4)
])
_fp("HDR-1x8", "排针 1x8 直插 (2.54mm)", (20.32, 2.54), [
    (str(i + 1), -8.89 + i * 2.54, 0, 1.7, 1.7, "rect" if i == 0 else "circle", 1.0, "tht")
    for i in range(8)
])
_fp("HDR-2x4", "排针 2x4 直插 (2.54mm)", (10.16, 5.08), [
    (str(2 * i + 1), -3.81 + i * 2.54, -1.27, 1.7, 1.7, "rect" if i == 0 else "circle", 1.0, "tht")
    for i in range(4)
] + [
    (str(2 * i + 2), -3.81 + i * 2.54, 1.27, 1.7, 1.7, "circle", 1.0, "tht")
    for i in range(4)
])
_fp("QFP-32", "LQFP-32 (0.8mm, 7x7mm)", (7.0, 7.0),
    _quad_pads(0.8, 8, 7.0, 0.55, 1.5, 4.1))
_fp("QFN-24", "QFN-24 (0.5mm, 4x4mm)", (4.0, 4.0),
    _quad_pads(0.5, 6, 4.0, 0.3, 0.8, 1.95))
_fp("TO-220", "TO-220 三脚 (卧倒)", (10.0, 4.6), [
    ("1", -2.54, 0, 2.2, 2.6, "rect", 1.1, "tht"),
    ("2", 0.0, 0, 2.2, 2.6, "circle", 1.1, "tht"),
    ("3", 2.54, 0, 2.2, 2.6, "circle", 1.1, "tht"),
])
_fp("SW-TACT-6mm", "6x6 轻触开关", (6.0, 6.0), [
    ("1", -3.25, -2.25, 1.0, 1.5, "roundrect", 0, "smd"),
    ("2", -3.25, 2.25, 1.0, 1.5, "roundrect", 0, "smd"),
    ("3", 3.25, -2.25, 1.0, 1.5, "roundrect", 0, "smd"),
    ("4", 3.25, 2.25, 1.0, 1.5, "roundrect", 0, "smd"),
])
_fp("XTAL-3225", "3225 贴片晶振", (3.2, 2.5), [
    ("1", -1.1, 0.85, 1.1, 0.8, "roundrect", 0, "smd"),
    ("2", 1.1, 0.85, 1.1, 0.8, "roundrect", 0, "smd"),
    ("3", 1.1, -0.85, 1.1, 0.8, "roundrect", 0, "smd"),
    ("4", -1.1, -0.85, 1.1, 0.8, "roundrect", 0, "smd"),
])
_fp("TP-1mm", "1mm 测试点", (1.0, 1.0), [
    ("1", 0, 0, 0.8, 0.8, "circle", 0, "smd"),
])
_fp("MH-M3", "M3 安装孔 (3.2mm)", (3.2, 3.2), [
    ("1", 0, 0, 3.2, 3.2, "circle", 3.2, "tht"),
])
_fp("BAT-18650", "18650 电池座焊盘", (20.0, 20.0), [
    ("1", -9.5, 0, 3.0, 3.0, "circle", 0, "smd"),
    ("2", 9.5, 0, 3.0, 3.0, "circle", 0, "smd"),
])

# 常用排针（1x2 ~ 1x6）
for _n in (2, 3, 5, 6):
    _fp(f"HDR-1x{_n}", f"排针 1x{_n} 直插 (2.54mm)", ((_n - 1) * 2.54 + 2.54, 2.54), [
        (str(i + 1), -( _n - 1) * 1.27 + i * 2.54, 0, 1.7, 1.7,
         "rect" if i == 0 else "circle", 1.0, "tht") for i in range(_n)
    ])

_fp("SOD-123", "SOD-123 贴片二极管", (3.6, 1.7), [
    ("1", -1.0, 0, 1.1, 1.5, "roundrect", 0, "smd"),
    ("2", 1.0, 0, 1.1, 1.5, "roundrect", 0, "smd"),
])
_fp("MSOP-8", "MSOP-8 / VSSOP-8 (0.65mm)", (3.0, 3.0), [
    ("1", -2.2, -0.975, 1.5, 0.45, "roundrect", 0, "smd"),
    ("2", -2.2, -0.325, 1.5, 0.45, "roundrect", 0, "smd"),
    ("3", -2.2, 0.325, 1.5, 0.45, "roundrect", 0, "smd"),
    ("4", -2.2, 0.975, 1.5, 0.45, "roundrect", 0, "smd"),
    ("5", 2.2, 0.975, 1.5, 0.45, "roundrect", 0, "smd"),
    ("6", 2.2, 0.325, 1.5, 0.45, "roundrect", 0, "smd"),
    ("7", 2.2, -0.325, 1.5, 0.45, "roundrect", 0, "smd"),
    ("8", 2.2, -0.975, 1.5, 0.45, "roundrect", 0, "smd"),
])
_fp("LQFP-48", "LQFP-48 (0.5mm, 7x7mm)", (7.0, 7.0),
    _quad_pads(0.5, 12, 7.0, 0.3, 1.5, 4.0))
_fp("QFN-32", "QFN-32 (0.5mm, 5x5mm)", (5.0, 5.0),
    _quad_pads(0.5, 8, 5.0, 0.3, 0.8, 2.4))
_fp("CAP-ELEC-5", "电解电容 5mm 直插", (5.0, 5.0), [
    ("1", -1.25, 0, 1.4, 1.4, "rect", 0.6, "tht"),
    ("2", 1.25, 0, 1.4, 1.4, "circle", 0.6, "tht"),
])
_fp("BUZZER-12", "12mm 蜂鸣器 (7.6mm 脚距)", (12.0, 12.0), [
    ("1", -3.8, 0, 1.8, 1.8, "rect", 0.9, "tht"),
    ("2", 3.8, 0, 1.8, 1.8, "circle", 0.9, "tht"),
])
_fp("IND-6", "贴片功率电感 6x6mm", (6.0, 6.0), [
    ("1", -2.4, 0, 1.5, 1.8, "roundrect", 0, "smd"),
    ("2", 2.4, 0, 1.5, 1.8, "roundrect", 0, "smd"),
])


def footprint_names() -> List[str]:
    return sorted(FOOTPRINTS)


def footprint_info(name: str) -> Dict[str, Any]:
    if name not in FOOTPRINTS:
        raise PCBError(f"未知封装 {name!r}，可选：{', '.join(footprint_names())}")
    return FOOTPRINTS[name]


# --------------------------------------------------------------------------
# 数据模型
# --------------------------------------------------------------------------
@dataclass
class Pad:
    number: str
    x: float          # 世界坐标（元件放置后计算得出）
    y: float
    w: float
    h: float
    shape: str = "rect"
    drill: float = 0.0
    type: str = "smd"
    net: str = ""
    layer: str = "F.Cu"
    ref: str = ""     # 所属元件位号
    local_x: float = 0.0
    local_y: float = 0.0
    rotation: float = 0.0   # 元件旋转角，用于精确矩形几何

    def to_dict(self) -> Dict[str, Any]:
        return dict(number=self.number, x=round_n(self.x), y=round_n(self.y),
                    w=self.w, h=self.h, shape=self.shape, drill=self.drill,
                    type=self.type, net=self.net, layer=self.layer, ref=self.ref,
                    local_x=self.local_x, local_y=self.local_y, rotation=self.rotation)

    def rect(self) -> Tuple[float, float, float, float, float]:
        """返回旋转矩形 (cx, cy, w, h, rot)。"""
        return (self.x, self.y, self.w, self.h, self.rotation)

    def seg(self) -> Tuple[Tuple[float, float], Tuple[float, float], float]:
        """把焊盘近似成 capsule：返回 (a, b, r)。会跟随元件旋转角，保证方向一致。"""
        if self.shape == "circle" or abs(self.w - self.h) < 1e-9:
            return (self.x, self.y), (self.x, self.y), max(self.w, self.h) / 2.0
        if self.w > self.h:
            half = (self.w - self.h) / 2.0
            dx, dy = rotate_pt(half, 0.0, self.rotation)
            return (self.x - dx, self.y - dy), (self.x + dx, self.y + dy), self.h / 2.0
        half = (self.h - self.w) / 2.0
        dx, dy = rotate_pt(0.0, half, self.rotation)
        return (self.x - dx, self.y - dy), (self.x + dx, self.y + dy), self.w / 2.0


@dataclass
class Component:
    ref: str
    footprint: str
    x: float
    y: float
    rotation: float = 0.0
    layer: str = "F.Cu"
    value: str = ""
    pads: List[Pad] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return dict(ref=self.ref, footprint=self.footprint, x=round_n(self.x),
                    y=round_n(self.y), rotation=self.rotation, layer=self.layer,
                    value=self.value, pads=[p.to_dict() for p in self.pads])


@dataclass
class Track:
    start: Tuple[float, float]
    end: Tuple[float, float]
    width: float = 0.25
    layer: str = "F.Cu"
    net: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return dict(start=[round_n(self.start[0]), round_n(self.start[1])],
                    end=[round_n(self.end[0]), round_n(self.end[1])],
                    width=self.width, layer=self.layer, net=self.net)


@dataclass
class Via:
    x: float
    y: float
    dia: float = 0.8
    drill: float = 0.4
    net: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return dict(x=round_n(self.x), y=round_n(self.y), dia=self.dia,
                    drill=self.drill, net=self.net)


@dataclass
class TextItem:
    text: str
    x: float
    y: float
    layer: str = "F.SilkS"
    size: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        return dict(text=self.text, x=round_n(self.x), y=round_n(self.y),
                    layer=self.layer, size=self.size)


@dataclass
class CopperPour:
    """铺铜（敷铜区）：嘉立创EDA 的「铺铜」对标实现。

    覆盖区域为矩形（layer 上的 net 网络），生成时已按 clearance 与
    不同网络铜、板框边避让，孤岛自动移除；strips 是最终铜皮的
    一组矩形 [x0, y0, x1, y1]（行合并后的条带，可无缝拼合）。
    """
    layer: str = "F.Cu"
    net: str = "GND"
    x0: float = 0.0
    y0: float = 0.0
    x1: float = 10.0
    y1: float = 10.0
    clearance: float = 0.3
    min_island: float = 4.0        # mm²，孤岛阈值（保留信息用）
    strips: List[List[float]] = field(default_factory=list)
    removed_islands: int = 0
    area_mm2: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return dict(layer=self.layer, net=self.net,
                    rect=[round_n(self.x0), round_n(self.y0), round_n(self.x1), round_n(self.y1)],
                    clearance=self.clearance, min_island=self.min_island,
                    strips=[[round_n(a), round_n(b), round_n(c), round_n(d)]
                            for a, b, c, d in self.strips],
                    removed_islands=self.removed_islands,
                    area_mm2=round_n(self.area_mm2, 2))


@dataclass
class Teardrop:
    """泪滴：走线与过孔/焊盘交接处的三角形补铜，提高蚀刻可靠性。"""
    layer: str = "F.Cu"
    net: str = ""
    points: List[Tuple[float, float]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return dict(layer=self.layer, net=self.net,
                    points=[[round_n(x), round_n(y)] for x, y in self.points])


# --------------------------------------------------------------------------
# 电路板
# --------------------------------------------------------------------------
class Board:
    def __init__(self, width: float = 50.0, height: float = 40.0, name: str = "board"):
        self.width = float(width)
        self.height = float(height)
        self.name = name
        self.components: Dict[str, Component] = {}
        self.tracks: List[Track] = []
        self.vias: List[Via] = []
        self.texts: List[TextItem] = []
        self.pours: List[CopperPour] = []        # 铺铜区
        self.teardrops: List[Teardrop] = []      # 泪滴补铜
        self.outline: List[Tuple[float, float]] = []   # 自定义板框，空则用矩形
        self.rules: Dict[str, float] = dict(DEFAULT_RULES)
        self.process: str = "jlc_standard"
        # 网络类：电源/地线可以单独规定线宽与间距（对齐立创「网络类」）
        self.netclasses: Dict[str, Dict[str, Any]] = {
            "Default": {"nets": [], "width": 0.25, "clearance": None},
            "Power": {"nets": ["VCC", "5V", "12V", "VBUS", "VIN", "VBAT"], "width": 0.5, "clearance": 0.15},
            "GND": {"nets": ["GND", "AGND", "DGND", "GNDA", "GNDD"], "width": 0.5, "clearance": 0.15},
            "Signal": {"nets": [], "width": 0.2, "clearance": None},
        }
        self.meta: Dict[str, Any] = {"created": datetime.now().isoformat(timespec="seconds")}

    # ---------------- 板框 ----------------
    def outline_polygon(self) -> List[Tuple[float, float]]:
        if self.outline:
            return list(self.outline)
        return [(0.0, 0.0), (self.width, 0.0), (self.width, self.height), (0.0, self.height)]

    # ---------------- 工艺档位 / 网络类 / 单位 ----------------
    def apply_profile(self, name: str) -> Dict[str, Any]:
        """切换制造工艺档位（jlc_standard / jlc_tight / jlc_2oz / prototype）。"""
        if name not in PROCESS_PROFILES:
            raise PCBError(f"未知工艺档位 {name!r}，可选：{', '.join(PROCESS_PROFILES)}")
        prof = PROCESS_PROFILES[name]
        for k, v in prof.items():
            if isinstance(v, (int, float)):
                self.rules[k] = float(v)
        self.process = name
        self.meta["process"] = name
        return dict(name=name, label=prof["label"], note=prof["note"],
                    rules={k: v for k, v in prof.items() if isinstance(v, (int, float))})

    def netclass_of(self, net: str) -> str:
        """按网络名匹配网络类（先精确匹配，再按前缀，最后回落到 Default）。"""
        if not net:
            return "Default"
        for cname, c in self.netclasses.items():
            if net in (c.get("nets") or []):
                return cname
        up = net.upper()
        for cname, c in self.netclasses.items():
            for n in (c.get("nets") or []):
                if up.startswith(n.upper()):
                    return cname
        return "Default"

    def width_for(self, net: str, default: float = 0.25) -> float:
        cname = self.netclass_of(net)
        w = self.netclasses.get(cname, {}).get("width")
        return float(w) if w else float(default)

    def clearance_for(self, net_a: str, net_b: str) -> float:
        """两个网络之间的最小间距：取两者网络类间距的较大值，再与全局规则取大。"""
        base = float(self.rules["min_clearance"])
        ca = self.netclasses.get(self.netclass_of(net_a), {}).get("clearance")
        cb = self.netclasses.get(self.netclass_of(net_b), {}).get("clearance")
        vals = [base] + [float(x) for x in (ca, cb) if x]
        return max(vals)

    def set_process_mm(self, unit: str = "mm") -> str:
        """单位提示（数据始终以 mm 存储，此方法只用于导出/显示换算）。"""
        if unit not in ("mm", "mil"):
            raise PCBError("unit 只能是 'mm' 或 'mil'")
        return unit

    def set_size(self, width: float, height: float) -> None:
        if width <= 0 or height <= 0:
            raise PCBError("板子尺寸必须为正数")
        self.width, self.height = float(width), float(height)
        self.outline = []

    def set_outline(self, points: Sequence[Sequence[float]]) -> None:
        pts = [(float(p[0]), float(p[1])) for p in points]
        if len(pts) < 3:
            raise PCBError("板框至少需要 3 个点")
        self.outline = pts
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        self.width = max(xs) - min(xs)
        self.height = max(ys) - min(ys)

    # ---------------- 元件 ----------------
    def _rebuild_pads(self, comp: Component, netmap: Optional[Dict[str, str]] = None) -> None:
        info = footprint_info(comp.footprint)
        old = {p.number: p.net for p in comp.pads}
        pads: List[Pad] = []
        for (num, px, py, w, h, shape, drill, typ) in info["pads"]:
            rx, ry = rotate_pt(px, py, comp.rotation)
            net = ""
            if netmap and num in netmap:
                net = netmap[num]
            elif num in old and old[num]:
                net = old[num]
            pads.append(Pad(number=num, x=comp.x + rx, y=comp.y + ry, w=w, h=h,
                            shape=shape, drill=drill, type=typ, net=net,
                            layer=comp.layer, ref=comp.ref,
                            local_x=px, local_y=py, rotation=comp.rotation))
        comp.pads = pads

    def place(self, footprint: str, ref: str, x: float, y: float, rotation: float = 0.0,
              layer: str = "F.Cu", value: str = "",
              netmap: Optional[Dict[str, str]] = None) -> Component:
        """放置元件。netmap 形如 {"1": "GND", "2": "VCC"}，键为焊盘编号。"""
        footprint_info(footprint)
        if ref in self.components:
            raise PCBError(f"位号 {ref} 已存在，请换个位号（或用 move_component 移动）")
        if layer not in ("F.Cu", "B.Cu"):
            raise PCBError("layer 只能是 F.Cu（正面）或 B.Cu（背面）")
        comp = Component(ref=ref, footprint=footprint, x=float(x), y=float(y),
                         rotation=float(rotation) % 360.0, layer=layer,
                         value=value or footprint)
        self._rebuild_pads(comp, netmap)
        self.components[ref] = comp
        if not value:
            comp.value = footprint
        return comp

    def move(self, ref: str, x: Optional[float] = None, y: Optional[float] = None,
             rotation: Optional[float] = None, layer: Optional[str] = None) -> Component:
        comp = self._get(ref)
        netmap = {p.number: p.net for p in comp.pads}
        if x is not None:
            comp.x = float(x)
        if y is not None:
            comp.y = float(y)
        if rotation is not None:
            comp.rotation = float(rotation) % 360.0
        if layer is not None:
            if layer not in ("F.Cu", "B.Cu"):
                raise PCBError("layer 只能是 F.Cu 或 B.Cu")
            comp.layer = layer
        self._rebuild_pads(comp, netmap)
        return comp

    def delete(self, ref: str) -> None:
        if ref not in self.components:
            raise PCBError(f"没有位号 {ref}")
        del self.components[ref]

    def _get(self, ref: str) -> Component:
        if ref not in self.components:
            raise PCBError(f"没有位号 {ref}；现有：{', '.join(sorted(self.components)) or '（空）'}")
        return self.components[ref]

    def align(self, refs: Sequence[str], mode: str = "y") -> None:
        comps = [self._get(r) for r in refs]
        if len(comps) < 2:
            return
        if mode == "x":
            target = sum(c.x for c in comps) / len(comps)
            for c in comps:
                self.move(c.ref, x=target)
        elif mode == "y":
            target = sum(c.y for c in comps) / len(comps)
            for c in comps:
                self.move(c.ref, y=target)
        else:
            raise PCBError("align mode 只能是 'x' 或 'y'")

    def array_copy(self, ref: str, dx: float, dy: float, count: int,
                   ref_pattern: str = "{ref}") -> List[str]:
        src = self._get(ref)
        created = []
        for i in range(1, int(count) + 1):
            new_ref = ref_pattern.format(ref=ref, index=i)
            if new_ref in self.components:
                raise PCBError(f"阵列目标位号 {new_ref} 已存在")
            self.place(src.footprint, new_ref, src.x + dx * i, src.y + dy * i,
                       rotation=src.rotation, layer=src.layer, value=src.value,
                       netmap={p.number: p.net for p in src.pads})
            created.append(new_ref)
        return created

    # ---------------- 走线 ----------------
    def add_track(self, x1: float, y1: float, x2: float, y2: float,
                  width: float = 0.25, layer: str = "F.Cu", net: str = "") -> Track:
        if layer not in COPPER_LAYERS:
            raise PCBError("走线只能放在 F.Cu 或 B.Cu")
        if width <= 0:
            raise PCBError("线宽必须为正")
        t = Track((float(x1), float(y1)), (float(x2), float(y2)),
                  float(width), layer, net)
        self.tracks.append(t)
        return t

    def add_polyline(self, points: Sequence[Sequence[float]], width: float = 0.25,
                     layer: str = "F.Cu", net: str = "") -> List[Track]:
        out = []
        pts = [(float(p[0]), float(p[1])) for p in points]
        for a, b in zip(pts, pts[1:]):
            out.append(self.add_track(a[0], a[1], b[0], b[1], width, layer, net))
        return out

    def route_45(self, x1: float, y1: float, x2: float, y2: float, width: float = 0.25,
                 layer: str = "F.Cu", net: str = "") -> List[Track]:
        """生成 45 度折线（两段）。"""
        dx, dy = x2 - x1, y2 - y1
        if abs(dx) < 1e-9 or abs(dy) < 1e-9 or abs(abs(dx) - abs(dy)) < 1e-9:
            return [self.add_track(x1, y1, x2, y2, width, layer, net)]
        if abs(dx) > abs(dy):
            mx = x2 - (abs(dx) - abs(dy)) * (1 if dx > 0 else -1)
            return [self.add_track(x1, y1, mx, y1, width, layer, net),
                    self.add_track(mx, y1, x2, y2, width, layer, net)]
        my = y2 - (abs(dy) - abs(dx)) * (1 if dy > 0 else -1)
        return [self.add_track(x1, y1, x1, my, width, layer, net),
                self.add_track(x1, my, x2, y2, width, layer, net)]

    def add_via(self, x: float, y: float, dia: float = 0.8, drill: float = 0.4,
                net: str = "") -> Via:
        v = Via(float(x), float(y), float(dia), float(drill), net)
        self.vias.append(v)
        return v

    def add_text(self, text: str, x: float, y: float, layer: str = "F.SilkS",
                 size: float = 1.0) -> TextItem:
        t = TextItem(text, float(x), float(y), layer, float(size))
        self.texts.append(t)
        return t

    # ---------------- 网络 ----------------
    def nets(self) -> Dict[str, List[Pad]]:
        out: Dict[str, List[Pad]] = {}
        for c in self.components.values():
            for p in c.pads:
                if p.net:
                    out.setdefault(p.net, []).append(p)
        for t in self.tracks:
            if t.net:
                out.setdefault(t.net, [])
        return out

    def net_of_point(self, x: float, y: float, tol: float = 0.3) -> str:
        for c in self.components.values():
            for p in c.pads:
                if math.hypot(p.x - x, p.y - y) <= max(p.w, p.h) / 2 + tol and p.net:
                    return p.net
        return ""

    # ---------------- 铜元素收集 ----------------
    def copper_items(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for c in self.components.values():
            for p in c.pads:
                a, b, r = p.seg()
                # 直插焊盘两面都有铜，用 "*" 表示
                ply = "*" if p.type == "tht" else p.layer
                rct = (p.x, p.y, p.w, p.h, p.rotation) \
                    if p.shape in ("rect", "roundrect", "oval") and abs(p.w - p.h) > 1e-9 else None
                items.append(dict(kind="pad", ref=f"{c.ref}.{p.number}", net=p.net,
                                  layer=ply, a=a, b=b, r=r, drill=p.drill,
                                  center=(p.x, p.y), w=p.w, h=p.h, shape=p.shape,
                                  rect=rct, phys_layer=p.layer))
        for i, t in enumerate(self.tracks):
            items.append(dict(kind="track", ref=f"T{i}", net=t.net, layer=t.layer,
                              a=t.start, b=t.end, r=t.width / 2.0,
                              center=((t.start[0] + t.end[0]) / 2, (t.start[1] + t.end[1]) / 2),
                              w=t.width, h=t.width, shape="seg"))
        for i, v in enumerate(self.vias):
            items.append(dict(kind="via", ref=f"V{i}", net=v.net, layer="*",
                              a=(v.x, v.y), b=(v.x, v.y), r=v.dia / 2.0,
                              center=(v.x, v.y), w=v.dia, h=v.dia, shape="circle",
                              drill=v.drill))
        return items

    @staticmethod
    def _layer_overlap(l1: str, l2: str) -> bool:
        return l1 == l2 or l1 == "*" or l2 == "*"

    @staticmethod
    def _item_gap(a: Dict[str, Any], b: Dict[str, Any]) -> float:
        """两个铜对象之间的精确间隙（负值表示重叠）。焊盘按旋转矩形算，走线/过孔按胶囊算。"""
        ra, rb = a.get("rect"), b.get("rect")
        if ra and rb:
            return rect_rect_dist(ra, rb)
        if ra:
            return seg_rect_dist(b["a"], b["b"], *ra) - b["r"]
        if rb:
            return seg_rect_dist(a["a"], a["b"], *rb) - a["r"]
        return seg_seg_dist(a["a"], a["b"], b["a"], b["b"]) - a["r"] - b["r"]

    # ---------------- 铺铜（对标嘉立创EDA「铺铜」） ----------------
    def add_pour(self, layer: str, net: str, x0: float, y0: float, x1: float,
                 y1: float, clearance: float = 0.3, min_island: float = 4.0,
                 grid: float = 0.25) -> CopperPour:
        """在 layer 层铺 net 网络的铜。

        规则（与真实 EDA 一致）：
        - 不同网络的铜（走线/焊盘/过孔）按 clearance 避让，板框边同样避让；
        - 同网络铜不避让（直接连上，等效实心连接）；
        - 与网络不连通的孤岛铜自动移除（EasyEDA/AD 的「孤岛移除」）；
        - 输出为行合并矩形条带，可直接进 Gerber region / SVG。
        """
        if x0 > x1:
            x0, x1 = x1, x0
        if y0 > y1:
            y0, y1 = y1, y0
        # 覆盖同层同网且区域相交的旧铺铜，避免叠铜
        self.pours = [p for p in self.pours
                      if not (p.layer == layer and p.net == net
                              and not (p.x1 < x0 or p.x0 > x1 or p.y1 < y0 or p.y0 > y1))]

        poly = self.outline_polygon()
        pxs = [p[0] for p in poly]
        pys = [p[1] for p in poly]
        px0, px1, py0, py1 = min(pxs), max(pxs), min(pys), max(pys)

        items = self.copper_items()
        obstacles = []       # 不同网络的铜（含两面层 "*"）
        anchors = []         # 同网络铜：铺铜必须连上它们，否则是孤岛
        for it in items:
            if not self._layer_overlap(it["layer"], layer):
                continue
            if it["net"] and it["net"] == net:
                anchors.append(it)
            else:
                # 不同网络、以及未连接（无网络）的铜都要避让——空焊盘也是铜
                obstacles.append(it)

        gx0 = max(x0, px0 + clearance)
        gy0 = max(y0, py0 + clearance)
        gx1 = min(x1, px1 - clearance)
        gy1 = min(y1, py1 - clearance)
        if gx1 <= gx0 or gy1 <= gy0:
            raise PCBError("铺铜区域太小（扣除板框避让后没有空间），请扩大区域")

        nx = max(2, int(math.ceil((gx1 - gx0) / grid)) + 1)
        ny = max(2, int(math.ceil((gy1 - gy0) / grid)) + 1)
        cell = ((gx1 - gx0) / (nx - 1), (gy1 - gy0) / (ny - 1))
        filled = [[True] * nx for _ in range(ny)]

        # 每个障碍物先算外接盒（用胶囊端点 a/b，长走线也能覆盖全段），
        # 只在附近的栅格做距离测试。
        # 栅格中心满足 clearance，但条带边缘会向外扩半格，
        # 所以中心要按 clearance + 半格对角线 来避让，保证条带边缘仍满足间距。
        half_diag = math.hypot(cell[0], cell[1]) / 2.0
        for it in obstacles:
            grow = clearance + half_diag + it["r"]
            bx0 = min(it["a"][0], it["b"][0]) - grow
            bx1 = max(it["a"][0], it["b"][0]) + grow
            by0 = min(it["a"][1], it["b"][1]) - grow
            by1 = max(it["a"][1], it["b"][1]) + grow
            ix0 = max(0, int((bx0 - gx0) / cell[0]) - 1)
            ix1 = min(nx - 1, int((bx1 - gx0) / cell[0]) + 2)
            iy0 = max(0, int((by0 - gy0) / cell[1]) - 1)
            iy1 = min(ny - 1, int((by1 - gy0) / cell[1]) + 2)
            for iy in range(iy0, iy1 + 1):
                cy = gy0 + iy * cell[1]
                for ix in range(ix0, ix1 + 1):
                    if not filled[iy][ix]:
                        continue
                    cx = gx0 + ix * cell[0]
                    if self._item_gap(dict(kind="probe", net="", layer=layer,
                                            a=(cx, cy), b=(cx, cy), r=0.0,
                                            center=(cx, cy), w=0.0, h=0.0,
                                            shape="circle"), it) < clearance + half_diag:
                        filled[iy][ix] = False

        # 连通性：从同网络铜的附近栅格 BFS，够不着的都是孤岛，移除
        seed = [[False] * nx for _ in range(ny)]
        for it in anchors:
            grow = it["r"] + max(cell) * 0.75 + max(it["w"], it["h"]) / 2
            bx0 = min(it["a"][0], it["b"][0]) - grow
            bx1 = max(it["a"][0], it["b"][0]) + grow
            by0 = min(it["a"][1], it["b"][1]) - grow
            by1 = max(it["a"][1], it["b"][1]) + grow
            ix0 = max(0, int((bx0 - gx0) / cell[0]))
            ix1 = min(nx - 1, int((bx1 - gx0) / cell[0]) + 1)
            iy0 = max(0, int((by0 - gy0) / cell[1]))
            iy1 = min(ny - 1, int((by1 - gy0) / cell[1]) + 1)
            for iy in range(iy0, iy1 + 1):
                cy = gy0 + iy * cell[1]
                for ix in range(ix0, ix1 + 1):
                    cx = gx0 + ix * cell[0]
                    if filled[iy][ix] and \
                            seg_seg_dist((cx, cy), (cx, cy), it["a"], it["b"]) - it["r"] <= max(cell) * 0.75:
                        seed[iy][ix] = True

        reach = [[False] * nx for _ in range(ny)]
        stack = [(ix, iy) for iy in range(ny) for ix in range(nx) if seed[iy][ix]]
        if not stack:
            raise PCBError(f"铺铜区域内没有 {net} 网络的铜，铺下去会是整片孤岛，已拒绝")
        for ix, iy in stack:
            reach[iy][ix] = True
        while stack:
            ix, iy = stack.pop()
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                jx, jy = ix + dx, iy + dy
                if 0 <= jx < nx and 0 <= jy < ny and filled[jy][jx] and not reach[jy][jx]:
                    reach[jy][jx] = True
                    stack.append((jx, jy))

        removed = 0
        island_area = 0.0
        for iy in range(ny):
            for ix in range(nx):
                if filled[iy][ix] and not reach[iy][ix]:
                    filled[iy][ix] = False
                    island_area += cell[0] * cell[1]
        removed = int(round(island_area / max(min_island, 1e-9))) if island_area else 0

        # 行合并成条带，再纵向合并相同条带，减少矩形数量
        strips: List[List[float]] = []
        runs_by_row: List[List[Tuple[int, int, int]]] = []
        for iy in range(ny):
            runs = []
            ix = 0
            while ix < nx:
                if filled[iy][ix]:
                    jx = ix
                    while jx + 1 < nx and filled[iy][jx + 1]:
                        jx += 1
                    runs.append((ix, jx, iy))
                    ix = jx + 1
                else:
                    ix += 1
            runs_by_row.append(runs)
        iy = 0
        while iy < ny:
            cur = runs_by_row[iy]
            if not cur:
                iy += 1
                continue
            jy = iy
            while jy + 1 < ny and runs_by_row[jy + 1] == cur:
                jy += 1
            for (ix0, ix1, _) in cur:
                strips.append([gx0 + ix0 * cell[0] - cell[0] / 2,
                               gy0 + iy * cell[1] - cell[1] / 2,
                               gx0 + ix1 * cell[0] + cell[0] / 2,
                               gy0 + jy * cell[1] + cell[1] / 2])
            iy = jy + 1
        # 条带半格外扩会溢出安全边界，夹回到避让后的区域
        for s in strips:
            s[0] = max(s[0], gx0)
            s[1] = max(s[1], gy0)
            s[2] = min(s[2], gx1)
            s[3] = min(s[3], gy1)

        area = sum((s[2] - s[0]) * (s[3] - s[1]) for s in strips)
        pour = CopperPour(layer=layer, net=net, x0=x0, y0=y0, x1=x1, y1=y1,
                          clearance=clearance, min_island=min_island,
                          strips=strips, removed_islands=removed,
                          area_mm2=round(area, 2))
        self.pours.append(pour)
        return pour

    def pour_items(self) -> List[Dict[str, Any]]:
        """把铺铜条带转成可参与 DRC 的铜对象（rect 旋转角为 0）。"""
        out: List[Dict[str, Any]] = []
        for pi, p in enumerate(self.pours):
            for si, s in enumerate(p.strips):
                cx, cy = (s[0] + s[2]) / 2, (s[1] + s[3]) / 2
                out.append(dict(kind="pour", ref=f"P{pi}.{si}", net=p.net, layer=p.layer,
                                a=(cx, cy), b=(cx, cy), r=0.0, center=(cx, cy),
                                w=s[2] - s[0], h=s[3] - s[1], shape="rect",
                                rect=(cx, cy, s[2] - s[0], s[3] - s[1], 0.0)))
        return out

    # ---------------- 泪滴 ----------------
    def add_teardrops(self, ratio: float = 2.0, include_pads: bool = False) -> Dict[str, Any]:
        """给过孔（可选含焊盘）与走线交接处加三角形泪滴补铜。

        ratio = 泪滴长度 / 孔盘直径。走线端点接孔、或走线中段穿过孔都能识别
        （按线段最近点匹配）；重复调用会先清空旧泪滴再重建。
        """
        self.teardrops = []
        tol = 0.05
        targets: List[Tuple[str, float, float, float]] = []   # (net, x, y, dia)
        for v in self.vias:
            targets.append((v.net, v.x, v.y, v.dia))
        if include_pads:
            for c in self.components.values():
                for p in c.pads:
                    if p.drill or p.type == "tht" or p.net:
                        targets.append((p.net, p.x, p.y, max(p.w, p.h)))
        count = 0
        for t in self.tracks:
            ax, ay = t.start
            bx, by = t.end
            vx, vy = bx - ax, by - ay
            L = math.hypot(vx, vy)
            if L < 1e-9:
                continue
            ux, uy = vx / L, vy / L
            hw = t.width / 2.0
            px, py = -uy, ux
            for (net, x, y, dia) in targets:
                if not t.net and not net:
                    continue
                if t.net and net and net != t.net:
                    continue
                if dia <= tol:
                    continue
                tt = max(0.0, min(L, (x - ax) * ux + (y - ay) * uy))
                cx_, cy_ = ax + ux * tt, ay + uy * tt
                if math.hypot(cx_ - x, cy_ - y) > dia / 2 + tol:
                    continue
                bl = ratio * dia / 2.0
                at_start = tt <= tol
                at_end = tt >= L - tol
                sides = ((1.0,) if at_start else ((-1.0,) if at_end else (1.0, -1.0)))
                for s in sides:
                    mxx, myy = x + ux * bl * s, y + uy * bl * s
                    pts = [(mxx + px * hw, myy + py * hw),
                           (mxx - px * hw, myy - py * hw),
                           (x, y)]
                    self.teardrops.append(Teardrop(layer=t.layer, net=t.net or net, points=pts))
                    count += 1
        return dict(ok=True, count=count,
                    message=f"已生成 {count} 个泪滴（ratio={ratio}，"
                            f"{'含焊盘' if include_pads else '仅过孔'}）")

    # ---------------- DRC ----------------
    def drc(self) -> Dict[str, Any]:
        rules = self.rules
        errors: List[Dict[str, Any]] = []
        warnings: List[Dict[str, Any]] = []
        items = self.copper_items()
        profile = PROCESS_PROFILES.get(self.process, {})

        def R(k: str, d: float = 0.0) -> float:
            return float(rules.get(k, d))

        def err(t: str, msg: str, x=None, y=None, ref: str = "") -> None:
            errors.append(dict(type=t, level="error", ref=ref, message=msg,
                               x=round_n(x) if x is not None else None,
                               y=round_n(y) if y is not None else None))

        def warn(t: str, msg: str, x=None, y=None, ref: str = "") -> None:
            warnings.append(dict(type=t, level="warning", ref=ref, message=msg,
                                 x=round_n(x) if x is not None else None,
                                 y=round_n(y) if y is not None else None))

        # 1. 走线宽度
        for i, t in enumerate(self.tracks):
            if t.width + 1e-9 < R("min_track_width"):
                err("track_width",
                    f"走线 T{i}（{t.net or '无网络'}）线宽 {t.width:.3f}mm < 工艺下限 {R('min_track_width'):.3f}mm",
                    t.start[0], t.start[1], f"T{i}")

        # 2. 过孔：孔径 / 外径 / 环宽
        for i, v in enumerate(self.vias):
            if v.drill + 1e-9 < R("min_via_drill"):
                err("via_drill", f"过孔 V{i} 孔径 {v.drill:.3f}mm < {R('min_via_drill'):.3f}mm",
                    v.x, v.y, f"V{i}")
            if v.dia + 1e-9 < R("min_via_dia"):
                err("via_size", f"过孔 V{i} 外径 {v.dia:.3f}mm < {R('min_via_dia'):.3f}mm",
                    v.x, v.y, f"V{i}")
            ring = (v.dia - v.drill) / 2.0
            if ring + 1e-9 < R("min_annular_ring"):
                err("annular_ring",
                    f"过孔 V{i} 环宽 {ring:.3f}mm < {R('min_annular_ring'):.3f}mm（易破孔，建议外径 ≥ {v.drill + 2 * R('min_annular_ring'):.2f}mm）",
                    v.x, v.y, f"V{i}")

        # 3. 插件孔：孔径 / 环宽
        for c in self.components.values():
            for p in c.pads:
                if not p.drill:
                    continue
                tag = f"{c.ref}.{p.number}"
                if p.drill + 1e-9 < R("min_drill"):
                    err("pad_drill", f"{tag} 钻孔 {p.drill:.3f}mm < {R('min_drill'):.3f}mm",
                        p.x, p.y, tag)
                ring = (min(p.w, p.h) - p.drill) / 2.0
                if ring + 1e-9 < R("min_annular_ring"):
                    err("annular_ring",
                        f"{tag} 焊盘环宽 {ring:.3f}mm < {R('min_annular_ring'):.3f}mm",
                        p.x, p.y, tag)

        # 4. 孔到孔
        holes = [(v.x, v.y, v.drill, f"V{i}") for i, v in enumerate(self.vias)]
        holes += [(p.x, p.y, p.drill, f"{c.ref}.{p.number}")
                  for c in self.components.values() for p in c.pads if p.drill]
        for i in range(len(holes)):
            for j in range(i + 1, len(holes)):
                x1, y1, d1, n1 = holes[i]
                x2, y2, d2, n2 = holes[j]
                gap = math.hypot(x1 - x2, y1 - y2) - (d1 + d2) / 2.0
                if gap + 1e-9 < R("min_hole_gap"):
                    err("hole_gap",
                        f"{n1} 与 {n2} 孔边间距 {gap:.3f}mm < {R('min_hole_gap'):.3f}mm（钻孔易断钻头）",
                        (x1 + x2) / 2, (y1 + y2) / 2, n1)

        # 5. 间距 / 短路（精确几何 + 网络类间距）
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                if not self._layer_overlap(a["layer"], b["layer"]):
                    continue
                if a["net"] and a["net"] == b["net"]:
                    continue
                gap = self._item_gap(a, b)
                clr = self.clearance_for(a["net"], b["net"])
                cx = (a["center"][0] + b["center"][0]) / 2
                cy = (a["center"][1] + b["center"][1]) / 2
                if gap < -1e-6:
                    err("short",
                        f"短路：{a['ref']}({a['net'] or '-'}) 与 {b['ref']}({b['net'] or '-'}) 重叠 {abs(gap):.3f}mm",
                        cx, cy, a["ref"])
                elif gap + 1e-9 < clr:
                    err("clearance",
                        f"间距 {gap:.3f}mm < {clr:.3f}mm（{a['ref']} ~ {b['ref']}）",
                        cx, cy, a["ref"])

        # 5b. 铺铜 vs 其他铜（铺铜后新画的走线/挪动的元件会在这里被抓出来）
        pour_items = self.pour_items()
        for pi in pour_items:
            for it in items:
                if it["net"] and it["net"] == pi["net"]:
                    continue
                if not self._layer_overlap(it["layer"], pi["layer"]):
                    continue
                gap = self._item_gap(pi, it)
                clr = self.clearance_for(pi["net"], it["net"])
                cx = (pi["center"][0] + it["center"][0]) / 2
                cy = (pi["center"][1] + it["center"][1]) / 2
                if gap < -1e-6:
                    err("pour_short",
                        f"短路：铺铜({pi['net']}) 与 {it['ref']}({it['net'] or '-'}) 重叠 {abs(gap):.3f}mm",
                        cx, cy, it["ref"])
                elif gap + 1e-9 < clr:
                    err("pour_clearance",
                        f"铺铜间距 {gap:.3f}mm < {clr:.3f}mm（铺铜({pi['net']}) ~ {it['ref']}）",
                        cx, cy, it["ref"])
        # 铺铜到板边
        poly = self.outline_polygon()
        p_edges = [(poly[k], poly[(k + 1) % len(poly)]) for k in range(len(poly))]
        for pi in pour_items:
            d = min(seg_rect_dist(e[0], e[1], *pi["rect"]) for e in p_edges)
            if d + 1e-9 < R("min_edge_clearance"):
                warn("pour_edge",
                     f"铺铜({pi['net']}) 距板边 {d:.3f}mm < {R('min_edge_clearance'):.3f}mm",
                     pi["center"][0], pi["center"][1])

        # 6. 阻焊桥（不同网络焊盘之间的阻焊残留）
        pads = [it for it in items if it["kind"] == "pad"]
        for i in range(len(pads)):
            for j in range(i + 1, len(pads)):
                a, b = pads[i], pads[j]
                if a["net"] and a["net"] == b["net"]:
                    continue
                if not self._layer_overlap(a["layer"], b["layer"]):
                    continue
                gap = self._item_gap(a, b)
                bridge = gap - 2 * R("mask_expansion")
                cx = (a["center"][0] + b["center"][0]) / 2
                cy = (a["center"][1] + b["center"][1]) / 2
                if bridge < 0:
                    warn("mask_merge",
                         f"{a['ref']} 与 {b['ref']} 的阻焊开窗连成一片（焊接易连锡）", cx, cy, a["ref"])
                elif bridge + 1e-9 < R("min_mask_sliver"):
                    warn("mask_sliver",
                         f"{a['ref']} 与 {b['ref']} 之间阻焊桥 {bridge:.3f}mm < {R('min_mask_sliver'):.3f}mm",
                         cx, cy, a["ref"])

        # 7. 铜到板边
        poly = self.outline_polygon()
        edges = [(poly[k], poly[(k + 1) % len(poly)]) for k in range(len(poly))]
        for it in items:
            if it.get("rect"):
                d = min(seg_rect_dist(e[0], e[1], *it["rect"]) for e in edges)
            else:
                d = min(seg_seg_dist(it["a"], it["b"], e[0], e[1]) - it["r"] for e in edges)
            if d + 1e-9 < R("min_edge_clearance"):
                err("edge_clearance",
                    f"{it['ref']} 距板边 {d:.3f}mm < {R('min_edge_clearance'):.3f}mm",
                    it["center"][0], it["center"][1], it["ref"])

        # 8. 丝印文字高度
        for t in self.texts:
            if t.size + 1e-9 < R("min_text_height"):
                warn("text_height",
                     f"丝印文字「{t.text}」字高 {t.size}mm < {R('min_text_height'):.2f}mm（印刷易糊）",
                     t.x, t.y)

        # 9. 元件越界
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        for c in self.components.values():
            if not (min(xs) <= c.x <= max(xs) and min(ys) <= c.y <= max(ys)):
                warn("out_of_board", f"元件 {c.ref} 中心在板框外", c.x, c.y, c.ref)

        # 10. 网络连通性
        conn = self.check_connectivity(items)

        return dict(
            ok=len(errors) == 0,
            error_count=len(errors),
            warning_count=len(warnings),
            errors=errors,
            warnings=warnings,
            connectivity=conn,
            rules=dict(rules),
            process=self.process,
            process_label=profile.get("label", self.process),
            summary=(f"DRC 通过（{len(warnings)} 条提示）· 工艺档位：{profile.get('label', self.process)}"
                     if not errors else
                     f"发现 {len(errors)} 个错误、{len(warnings)} 条提示 · 工艺档位：{profile.get('label', self.process)}"),
        )

    # ---------------- DFM 可制造性报告 ----------------
    def dfm_report(self) -> Dict[str, Any]:
        """汇总「实际做到了什么」与「工厂要求什么」，可直接对照下单。"""
        rules = self.rules
        items = self.copper_items()
        profile = PROCESS_PROFILES.get(self.process, {})

        min_track = min([t.width for t in self.tracks], default=None)
        drills = [v.drill for v in self.vias] + \
                 [p.drill for c in self.components.values() for p in c.pads if p.drill]
        min_drill = min(drills, default=None)
        min_via_dia = min([v.dia for v in self.vias], default=None)
        rings = [(v.dia - v.drill) / 2.0 for v in self.vias] + \
                [(min(p.w, p.h) - p.drill) / 2.0
                 for c in self.components.values() for p in c.pads if p.drill]
        min_ring = min(rings, default=None)

        min_clear = None
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                if not self._layer_overlap(a["layer"], b["layer"]):
                    continue
                if a["net"] and a["net"] == b["net"]:
                    continue
                g = self._item_gap(a, b)
                min_clear = g if min_clear is None else min(min_clear, g)

        poly = self.outline_polygon()
        edges = [(poly[k], poly[(k + 1) % len(poly)]) for k in range(len(poly))]
        min_edge = None
        for it in items:
            if it.get("rect"):
                d = min(seg_rect_dist(e[0], e[1], *it["rect"]) for e in edges)
            else:
                d = min(seg_seg_dist(it["a"], it["b"], e[0], e[1]) - it["r"] for e in edges)
            min_edge = d if min_edge is None else min(min_edge, d)

        def row(name: str, actual, key: str) -> Dict[str, Any]:
            limit = float(rules.get(key, 0))
            if actual is None:
                return dict(item=name, actual=None, limit=round_n(limit, 4), ok=True, note="本板未使用")
            return dict(item=name, actual=round_n(actual, 4), limit=round_n(limit, 4),
                        ok=actual + 1e-9 >= limit,
                        note="" if actual + 1e-9 >= limit else "低于工艺下限")

        table = [
            row("最小线宽 mm", min_track, "min_track_width"),
            row("最小间距 mm", min_clear, "min_clearance"),
            row("最小孔径 mm", min_drill, "min_via_drill"),
            row("最小过孔外径 mm", min_via_dia, "min_via_dia"),
            row("最小环宽 mm", min_ring, "min_annular_ring"),
            row("铜到板边 mm", min_edge, "min_edge_clearance"),
        ]
        fails = [t for t in table if not t["ok"]]
        drc = self.drc()
        return dict(
            board=self.name,
            process=self.process,
            process_label=profile.get("label", self.process),
            process_note=profile.get("note", ""),
            layers=2,
            size_mm=[round_n(self.width), round_n(self.height)],
            stats=self.stats(),
            pours=[dict(net=p.net, layer=p.layer, area_mm2=p.area_mm2,
                        strips=len(p.strips), removed_islands=p.removed_islands)
                   for p in self.pours],
            teardrops=len(self.teardrops),
            capability=table,
            pass_factory=len(fails) == 0 and drc["ok"],
            issues=fails,
            drc_summary=drc["summary"],
            suggestion=(f"建议：切到「prototype」档或放宽线宽/间距后重排。" if fails else "当前设计在所选工艺档位内可直接投产。"),
        )

    # ---------------- 元件几何（体检 / 自动布局用） ----------------
    def _comp_aabb(self, ref: str) -> Tuple[float, float, float, float]:
        """元件焊盘集合的轴对齐包围盒。"""
        c = self._get(ref)
        boxes = [_rect_aabb(p.x, p.y, p.w, p.h, p.rotation) for p in c.pads]
        if not boxes:
            body = FOOTPRINTS.get(c.footprint, {}).get("body") or (2.0, 2.0)
            return _rect_aabb(c.x, c.y, body[0], body[1], c.rotation)
        return (min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes))

    def _body_rect(self, comp: "Component") -> Tuple[float, float, float, float, float]:
        """元件本体的旋转矩形（封装 body，未知封装退回焊盘包围盒）。"""
        body = FOOTPRINTS.get(comp.footprint, {}).get("body")
        if not body:
            bb = self._comp_aabb(comp.ref)
            return (comp.x, comp.y, max(bb[2] - bb[0], 0.1), max(bb[3] - bb[1], 0.1), comp.rotation)
        return (comp.x, comp.y, body[0], body[1], comp.rotation)

    @staticmethod
    def _comp_class(c: "Component") -> str:
        fp = (c.footprint or "").upper()
        ref = (c.ref or "").upper()
        if ref.startswith("J") or fp.startswith("HDR") or fp.startswith("CONN"):
            return "connector"
        if "XTAL" in fp or ref.startswith("Y"):
            return "crystal"
        return "generic"

    def _power_nets(self) -> set:
        return {n for n in self.nets() if n and self.netclass_of(n) in ("Power", "GND")}

    # ---------------- 布局体检（对标 dsh-ecad stm32_pcb_layout） ----------------
    def layout_audit(self, decap_max_mm: float = 5.0, edge_max_mm: float = 6.0) -> Dict[str, Any]:
        """布局体检：元件本体重叠、去耦电容离 IC 电源脚、连接器贴边、晶振贴 IC。"""
        errors: List[Dict[str, Any]] = []
        warnings: List[Dict[str, Any]] = []
        infos: List[Dict[str, Any]] = []
        comps = list(self.components.values())
        if not comps:
            return dict(ok=True, errors=[], warnings=[], infos=[], summary="板上没有元件")

        seen = set()
        ics = []
        for c in comps:
            is_ic = (self._comp_class(c) == "generic"
                     and (c.ref.upper().startswith("U") or len(c.pads) >= 8))
            if is_ic and c.ref not in seen:
                seen.add(c.ref)
                ics.append(c)

        # 1. 元件本体重叠
        bodies = {c.ref: _rect_aabb(*self._body_rect(c)) for c in comps}
        for i in range(len(comps)):
            for j in range(i + 1, len(comps)):
                a, b = comps[i], comps[j]
                gap = _aabb_gap(bodies[a.ref], bodies[b.ref])
                if gap < -0.2:
                    errors.append(dict(
                        type="comp_overlap", refs=[a.ref, b.ref],
                        message=f"元件 {a.ref} 与 {b.ref} 本体重叠 ≥{abs(gap):.2f}mm，必须分开"))

        # 2. 去耦电容距离（量「电容中心 ↔ IC 电源焊盘」，QFP 等焊盘离中心远的封装才不会误报）
        power = self._power_nets()
        for c in comps:
            if not c.ref.upper().startswith("C"):
                continue
            nets_c = {p.net for p in c.pads if p.net in power}
            if not nets_c:
                continue
            best = None
            for u in ics:
                if u.ref == c.ref:
                    continue
                for p in u.pads:
                    if p.net not in nets_c:
                        continue
                    d = math.hypot(c.x - p.x, c.y - p.y)
                    if best is None or d < best[0]:
                        best = (d, u.ref, p.net)
            if best and best[0] > decap_max_mm:
                warnings.append(dict(
                    type="decap_distance", ref=c.ref, to=best[1],
                    distance_mm=round_n(best[0], 2),
                    message=(f"去耦电容 {c.ref} 距 {best[1]} 的电源焊盘（{best[2]}）{best[0]:.1f}mm"
                             f"（>{decap_max_mm}mm），高频去耦效果变差，建议 ≤{decap_max_mm}mm")))
            elif best is None:
                infos.append(dict(
                    type="decap_unpaired", ref=c.ref,
                    message=f"电容 {c.ref} 的电源网络没有共网的 IC，去耦对象不明确"))

        # 3. 连接器贴边
        poly = self.outline_polygon()
        edges = [(poly[k], poly[(k + 1) % len(poly)]) for k in range(len(poly))]
        for c in comps:
            if self._comp_class(c) != "connector":
                continue
            d = min(seg_rect_dist(e[0], e[1], *self._body_rect(c)) for e in edges)
            if d > edge_max_mm:
                infos.append(dict(
                    type="connector_edge", ref=c.ref, distance_mm=round_n(d, 2),
                    message=f"连接器 {c.ref} 距板边 {d:.1f}mm，建议贴边摆放（≤{edge_max_mm}mm）便于插接"))

        # 4. 晶振贴 IC
        for c in comps:
            if self._comp_class(c) != "crystal":
                continue
            best = None
            for u in ics:
                d = math.hypot(c.x - u.x, c.y - u.y)
                if best is None or d < best[0]:
                    best = (d, u.ref)
            if best and best[0] > 5.0:
                warnings.append(dict(
                    type="crystal_distance", ref=c.ref, to=best[1],
                    distance_mm=round_n(best[0], 2),
                    message=f"晶振 {c.ref} 距最近的 IC {best[1]} 中心 {best[0]:.1f}mm（>5mm），时钟线过长易受干扰"))

        ok = not errors
        return dict(ok=ok, errors=errors, warnings=warnings, infos=infos,
                    summary=(f"布局体检通过（{len(warnings)} 条提示）" if ok
                             else f"布局有 {len(errors)} 处硬伤（元件重叠）"))

    # ---------------- 布线体检（对标 dsh-ecad stm32_pcb_routing） ----------------
    def _track_chains(self) -> List[List[Tuple[Tuple[float, float], str]]]:
        """把同网络、共端点的走线段拼成折线。返回 [ [((x,y), net), ...], ... ]。"""
        used = [False] * len(self.tracks)

        def key(pt):
            return (round(pt[0], 4), round(pt[1], 4))

        index: Dict[Tuple[float, float], List[int]] = {}
        for i, t in enumerate(self.tracks):
            if t.net:
                index.setdefault(key(t.start), []).append(i)
                index.setdefault(key(t.end), []).append(i)
        chains = []
        for i in range(len(self.tracks)):
            if used[i]:
                continue
            used[i] = True
            t = self.tracks[i]
            pts: List[Tuple[Tuple[float, float], str]] = [(t.start, t.net), (t.end, t.net)]
            while True:
                cand = [j for j in index.get(key(pts[-1][0]), [])
                        if not used[j] and self.tracks[j].net == t.net]
                if not cand:
                    break
                j = cand[0]
                used[j] = True
                tj = self.tracks[j]
                nxt = tj.end if key(tj.start) == key(pts[-1][0]) else tj.start
                pts.append((nxt, tj.net))
            chains.append(pts)
        return chains

    def route_audit(self) -> Dict[str, Any]:
        """布线体检：异网交叉短路（error）、同网自交（info）、直角/锐角折返、单网过孔数、连续短段碎片。"""
        errors: List[Dict[str, Any]] = []
        warnings: List[Dict[str, Any]] = []
        infos: List[Dict[str, Any]] = []
        chains = self._track_chains()

        # 1. 同网自交（无害但难看）
        for pts in chains:
            flagged = False
            for i in range(len(pts) - 1):
                for j in range(i + 2, len(pts) - 1):
                    if _seg_intersect(pts[i][0], pts[i + 1][0], pts[j][0], pts[j + 1][0]):
                        infos.append(dict(
                            type="track_self_cross", net=pts[i][1],
                            x=round_n(pts[i][0][0]), y=round_n(pts[i][0][1]),
                            message=f"网络 {pts[i][1]} 的走线在 ({round_n(pts[i][0][0])},{round_n(pts[i][0][1])}) 附近自交"
                                    f"（同网不影响电气，建议理顺）"))
                        flagged = True
                        break
                if flagged:
                    break

        # 2. 异网交叉 = 短路（DRC 的间距检查是数值近似，这里是显式相交判定）
        trk = self.tracks
        n = len(trk)
        if n <= 4000:
            for i in range(n):
                a = trk[i]
                for j in range(i + 1, n):
                    b = trk[j]
                    if a.layer != b.layer or not a.net or a.net == b.net:
                        continue
                    if _seg_intersect(a.start, a.end, b.start, b.end):
                        errors.append(dict(
                            type="track_short", refs=[f"T{i}", f"T{j}"],
                            nets=[a.net, b.net],
                            message=f"走线 T{i}({a.net}) 与 T{j}({b.net}) 直接交叉 = 短路，必须改道"))
        if errors:
            warnings.append(dict(type="short_summary", count=len(errors),
                                 message=f"共发现 {len(errors)} 处异网走线交叉短路"))

        # 3. 折角与碎片
        right = sharp = 0
        for pts in chains:
            short_run = 0
            for i in range(len(pts) - 2):
                d1 = (pts[i + 1][0][0] - pts[i][0][0], pts[i + 1][0][1] - pts[i][0][1])
                d2 = (pts[i + 2][0][0] - pts[i + 1][0][0], pts[i + 2][0][1] - pts[i + 1][0][1])
                l1, l2 = math.hypot(*d1), math.hypot(*d2)
                if l1 < 1e-9 or l2 < 1e-9:
                    continue
                if l1 < 0.6:
                    short_run += 1
                cosang = max(-1.0, min(1.0, (d1[0] * d2[0] + d1[1] * d2[1]) / (l1 * l2)))
                turn = math.degrees(math.acos(cosang))  # 0=直行 90=直角 ≥130=折返
                if 84 <= turn <= 96:
                    right += 1
                elif turn >= 130:
                    sharp += 1
            if short_run >= 3:
                infos.append(dict(type="track_fragments",
                                  message="存在连续 3 段以上的短段（布线碎片），建议重布这一段"))
        if right:
            warnings.append(dict(
                type="track_right_angle", count=right,
                message=f"发现 {right} 处直角走线（建议 45° 折角：直角处蚀刻易残留酸角、阻抗不连续）"))
        if sharp:
            warnings.append(dict(
                type="track_sharp_turn", count=sharp,
                message=f"发现 {sharp} 处 ≥130° 锐角折返，建议改走 45° 或分两段拐"))
        via_by_net: Dict[str, int] = {}
        for v in self.vias:
            via_by_net[v.net] = via_by_net.get(v.net, 0) + 1
        for n, k in sorted(via_by_net.items()):
            if k > 3:
                warnings.append(dict(
                    type="via_count", net=n, count=k,
                    message=f"网络 {n} 用了 {k} 个过孔（>3），换层越多回流路径越差"))
        lens: Dict[str, float] = {}
        for t in self.tracks:
            if t.net:
                lens[t.net] = lens.get(t.net, 0.0) + math.hypot(
                    t.end[0] - t.start[0], t.end[1] - t.start[1])
        return dict(ok=not errors, errors=errors, warnings=warnings, infos=infos,
                    track_length_by_net={k: round_n(v, 1) for k, v in sorted(lens.items())},
                    summary=(f"布线体检通过：{len(chains)} 条折线 / {len(self.vias)} 个过孔"
                             + (f"，直角 {right} 处" if right else ""))
                    if not errors else f"布线有 {len(errors)} 处自交叉")

    # ---------------- EMC 基础检查（对标 dsh-ecad stm32_emc） ----------------
    def emc_check(self, currents: Optional[Dict[str, float]] = None,
                  parallel_mm: float = 15.0, xtalk_gap: float = 0.35) -> Dict[str, Any]:
        """EMC 基础检查：载流线宽（IPC-2221）、平行长段串扰、差分对、回流路径提示。

        currents 形如 {"VCC": 0.5, "MOTOR": 1.2}（A）；未声明电流的电源网络按 0.5A 估算。
        """
        violations: List[Dict[str, Any]] = []
        warnings: List[Dict[str, Any]] = []
        infos: List[Dict[str, Any]] = []
        declared = {str(k): float(v) for k, v in (currents or {}).items()}
        power_nets = sorted(n for n in self.nets() if n and self.netclass_of(n) in ("Power", "GND"))
        eff: Dict[str, float] = {}
        for n in power_nets:
            if n in declared:
                eff[n] = declared.pop(n)
            else:
                eff[n] = 0.5
                infos.append(dict(
                    type="current_unknown", net=n,
                    message=f"电源网络 {n} 未声明电流，按 0.5A 估算（emc_check 支持 currents 参数精确声明）"))
        for n, cur in declared.items():
            if n in self.nets():
                eff[n] = cur
            else:
                infos.append(dict(type="current_no_net", net=n,
                                  message=f"声明的网络 {n} 在板上不存在"))

        # 1. 载流线宽
        copper_oz = 2.0 if "2oz" in self.process else 1.0
        for n, cur in sorted(eff.items()):
            if cur < 0.2:
                continue
            need = ipc2221_width(cur, copper_oz=copper_oz)
            widths = [t.width for t in self.tracks if t.net == n]
            pour_a = sum(p.area_mm2 for p in self.pours if p.net == n)
            if not widths:
                if pour_a <= 0:
                    infos.append(dict(type="unrouted_power", net=n,
                                      message=f"电源网络 {n} 尚未布线也没有铺铜"))
                continue
            actual = min(widths)
            if actual + 1e-9 < need:
                violations.append(dict(
                    type="current_width", net=n, current_a=cur,
                    need_mm=round_n(need, 3), actual_mm=round_n(actual, 3),
                    message=(f"电源网 {n} 载流 {cur:g}A 需要线宽 ≥{need:.2f}mm（IPC-2221 @ {copper_oz:g}oz/ΔT10°C），"
                             f"实际最小 {actual:.2f}mm —— 加宽走线（pcb_set_net_widths）或铺铜分流")))

        # 2. 平行长段串扰
        trk = self.tracks
        pair_len: Dict[Tuple[str, str], float] = {}
        if len(trk) <= 1500:
            for i in range(len(trk)):
                a = trk[i]
                if not a.net:
                    continue
                for j in range(i + 1, len(trk)):
                    b = trk[j]
                    if not b.net or a.net == b.net or a.layer != b.layer:
                        continue
                    ov = _parallel_overlap_len(a.start, a.end, b.start, b.end)
                    if ov <= 0:
                        continue
                    gap = seg_seg_dist(a.start, a.end, b.start, b.end) - a.width / 2 - b.width / 2
                    if gap <= xtalk_gap:
                        key2 = tuple(sorted((a.net, b.net)))
                        pair_len[key2] = pair_len.get(key2, 0.0) + ov
        else:
            infos.append(dict(type="crosstalk_skipped",
                              message=f"走线段数 {len(trk)} 过多，串扰扫描已跳过"))
        sensitive = ("CLK", "XTAL", "OSC", "SW", "RESET", "EN", "PWM", "RF", "ANT")
        for (na, nb), L in sorted(pair_len.items(), key=lambda kv: -kv[1]):
            if L < parallel_mm:
                continue
            is_sens = any(w in (na + " " + nb).upper() for w in sensitive)
            item = dict(type="crosstalk", nets=[na, nb], parallel_mm=round_n(L, 1),
                        message=f"{na} 与 {nb} 贴身平行 {L:.1f}mm（间距≤{xtalk_gap}mm）")
            if is_sens:
                item["message"] += "，涉及敏感信号（时钟/开关/复位），建议拉开间距或用地线隔离"
                violations.append(item)
            else:
                item["message"] += "，有串扰风险"
                warnings.append(item)

        # 3. 差分对
        by_base: Dict[str, Dict[str, str]] = {}
        for n in self.nets():
            if not n:
                continue
            m = re.match(r"^(.+?)[-_]([PNM])$", n.upper())
            if m:
                by_base.setdefault(m.group(1), {})[m.group(2)] = n
        for base, sfx in sorted(by_base.items()):
            if not ("P" in sfx and "N" in sfx):
                continue
            na, nb = sfx["P"], sfx["N"]
            tr_a = [t for t in trk if t.net == na][:40]
            tr_b = [t for t in trk if t.net == nb][:40]
            if not tr_a or not tr_b:
                continue
            gaps, L = [], 0.0
            for a in tr_a:
                for b in tr_b:
                    gaps.append(seg_seg_dist(a.start, a.end, b.start, b.end))
                    if a.layer == b.layer:
                        L += _parallel_overlap_len(a.start, a.end, b.start, b.end)
            infos.append(dict(
                type="diff_pair", nets=[na, nb],
                min_gap_mm=round_n(min(gaps), 3), parallel_mm=round_n(L, 1),
                message=(f"差分对 {na}/{nb}：最小间距 {min(gaps):.2f}mm、平行走线 {L:.1f}mm"
                         f"（等长等距请人工确认）")))

        # 4. 回流路径提示
        gnd = [n for n in power_nets if n.upper().startswith("GND")]
        if gnd and not self.pours and len(self.nets()) > 5:
            infos.append(dict(
                type="return_path", net=gnd[0],
                message="板上还没有铺铜：建议底层铺 GND 铜为信号提供回流路径（铺完重跑 DRC）"))

        return dict(ok=not violations, violations=violations, warnings=warnings, infos=infos,
                    currents={n: round_n(v, 3) for n, v in sorted(eff.items())},
                    summary=(f"EMC 检查通过（{len(warnings)} 条提示）" if not violations
                             else f"EMC 有 {len(violations)} 条违规（载流线宽/串扰）"))

    # ---------------- 按网络批量改线宽（对标 eda_pcb_set_net_track_width） ----------------
    def set_net_widths(self, width: float, nets: Sequence[str],
                       prefix_match: bool = False) -> Dict[str, Any]:
        """按网络名批量修改走线线宽（电源/GND 一键加粗）。prefix_match=True 时按前缀匹配（如 GND 匹配 GND、DGND）。"""
        if width <= 0:
            raise PCBError("线宽必须为正数")
        wmin = float(self.rules.get("min_track_width", 0.1))
        if width + 1e-9 < wmin:
            raise PCBError(f"线宽 {width}mm 低于工艺下限 {wmin}mm（可用 pcb_set_process 换档位，或选更大线宽）")
        names = [str(n) for n in nets if str(n)]
        changed = 0
        by_net: Dict[str, int] = {}
        for t in self.tracks:
            hit = (t.net in names) if not prefix_match else \
                any(t.net and t.net.upper().startswith(n.upper()) for n in names)
            if hit:
                t.width = float(width)
                changed += 1
                by_net[t.net] = by_net.get(t.net, 0) + 1
        return dict(changed=changed, by_net=by_net,
                    message=(f"已把 {changed} 段走线改为 {width}mm："
                             + "、".join(f"{k}×{v}" for k, v in sorted(by_net.items())))
                    if changed else "没有匹配到任何走线（先布线或检查网络名）")

    # ---------------- 自动布局（对标 dsh-kicad auto_place / dsh-ecad stm32_pcb_place） ----------------
    def auto_place(self, fit_board: bool = False, margin: float = 5.0,
                   clear_tracks: bool = True) -> Dict[str, Any]:
        """启发式自动布局：连接器沿底边贴边、IC 板中央网格、晶振贴 IC、
        去耦电容贴其 IC 电源脚、其余小件按共用网络邻居就近，螺旋搜索避让重叠。

        默认清空走线/过孔/泪滴（布局变了旧走线必然悬空），之后重跑 pcb_autoroute。
        fit_board=True 时按元件实际占位收缩板框（宽度/高度向上取整到 0.5mm）。
        """
        if not self.components:
            return dict(placed=[], counts={}, note="板上没有元件")
        if clear_tracks:
            self.tracks.clear()
            self.vias.clear()
            self.teardrops.clear()

        comps = list(self.components.values())

        def cls(c: "Component") -> str:
            k = self._comp_class(c)
            if k == "generic" and (c.ref.upper().startswith("U") or len(c.pads) >= 8):
                return "ic"
            return k

        conns = sorted([c for c in comps if cls(c) == "connector"], key=lambda c: c.x)
        ics = sorted([c for c in comps if cls(c) == "ic"], key=lambda c: (-len(c.pads), c.ref))
        crystals = [c for c in comps if cls(c) == "crystal"]
        rest = [c for c in comps if cls(c) == "generic"]
        caps = [c for c in rest if c.ref.upper().startswith("C")]
        others = [c for c in rest if not c.ref.upper().startswith("C")]
        power = self._power_nets()

        def body_wh(c: "Component") -> Tuple[float, float]:
            br = self._body_rect(c)
            return max(br[2], 2.0), max(br[3], 2.0)

        m = max(float(margin), 2.0)
        placed_boxes: Dict[str, Tuple[float, float, float, float]] = {}

        def try_place(c: "Component", x: float, y: float) -> bool:
            bw, bh = body_wh(c)
            for r in range(60):
                step = 1.5 * r
                cands = [(x, y)] if r == 0 else [
                    (x + step * math.cos(a * math.pi / 4), y + step * math.sin(a * math.pi / 4))
                    for a in range(8)]
                for cx, cy in cands:
                    cx = min(max(cx, m), max(self.width - m, m))
                    cy = min(max(cy, m), max(self.height - m, m))
                    bb = _rect_aabb(cx, cy, bw, bh, c.rotation)
                    if all(_aabb_gap(bb, pb) >= 1.0 for pb in placed_boxes.values()):
                        self.move(c.ref, x=round_n(cx), y=round_n(cy))
                        placed_boxes[c.ref] = self._comp_aabb(c.ref)
                        return True
            # 兜底：保留在原位置（重叠交给 layout_audit 报告）
            placed_boxes[c.ref] = self._comp_aabb(c.ref)
            return False

        # 1. 连接器：沿底边均布（贴边便于插接）
        n = len(conns)
        x_lo, x_hi = m + 4.0, self.width - m - 4.0
        for i, c in enumerate(conns):
            x = (x_lo + (x_hi - x_lo) * i / (n - 1)) if n > 1 else (x_lo + x_hi) / 2
            try_place(c, x, self.height - m - 1.0)

        # 2. IC：板中央网格（焊盘多的排前面）
        if ics:
            cols = max(1, int(math.ceil(math.sqrt(len(ics)))))
            max_w = max(body_wh(c)[0] for c in ics)
            max_h = max(body_wh(c)[1] for c in ics)
            sx, sy = max_w + 8.0, max_h + 8.0
            ox = self.width / 2 - (cols - 1) * sx / 2
            oy = self.height / 2 - ((len(ics) - 1) // cols) * sy / 2
            for i, c in enumerate(ics):
                try_place(c, ox + (i % cols) * sx, oy + (i // cols) * sy)

        # 3. 晶振：贴最近的 IC
        for c in crystals:
            if ics:
                u = min(ics, key=lambda u: math.hypot(c.x - u.x, c.y - u.y))
                _, uh = body_wh(u)
                try_place(c, u.x, u.y - uh / 2 - 4.0)
            else:
                try_place(c, self.width / 2, self.height / 2)

        # 4. 去耦电容：贴其 IC 的电源焊盘（每焊盘一颗；同侧多颗沿垂直方向错开，择优摆放）
        used_pads: set = set()
        cap_count: Dict[str, int] = {}
        cap_centers: List[Tuple[float, float]] = []
        for c in caps:
            nets_c = {p.net for p in c.pads if p.net in power}
            best = None
            for u in ics:
                for p in u.pads:
                    if p.net in nets_c and (u.ref, p.number) not in used_pads:
                        d = math.hypot(p.x - c.x, p.y - c.y)
                        if best is None or d < best[0]:
                            best = (d, u, p)
            if best is None:  # 电源脚都被占了就退回任意电源脚
                for u in ics:
                    for p in u.pads:
                        if p.net in nets_c:
                            d = math.hypot(p.x - c.x, p.y - c.y)
                            if best is None or d < best[0]:
                                best = (d, u, p)
            if best:
                _, u, p = best
                used_pads.add((u.ref, p.number))
                dx, dy = p.x - u.x, p.y - u.y
                L = math.hypot(dx, dy) or 1.0
                ux, uy = dx / L, dy / L
                base = (p.x + ux * 2.5, p.y + uy * 2.5)
                k = cap_count.get(u.ref, 0)
                cap_count[u.ref] = k + 1
                cands = [base]
                if k:
                    px, py = -uy, ux
                    for s in (3.4, -3.4, 6.8, -6.8):
                        cands.append((base[0] + px * s, base[1] + py * s))

                def pick(tgts):
                    free = [t for t in tgts
                            if all(math.hypot(t[0] - cc[0], t[1] - cc[1]) >= 3.4
                                   for cc in cap_centers)]
                    pool = free or tgts
                    return min(pool, key=lambda t: math.hypot(t[0] - p.x, t[1] - p.y))

                tgt = pick(cands)
                try_place(c, tgt[0], tgt[1])
                cap_centers.append((c.x, c.y))
            else:
                try_place(c, self.width / 2, self.height / 2)
                cap_centers.append((c.x, c.y))

        # 5. 其余小件：按共用网络的邻居均值就近
        for c in others:
            nets_c = {p.net for p in c.pads if p.net}
            anchors = [(b.x, b.y) for b in ics + conns
                       if {p.net for p in b.pads} & nets_c]
            if anchors:
                tx = sum(p[0] for p in anchors) / len(anchors)
                ty = sum(p[1] for p in anchors) / len(anchors)
            else:
                tx, ty = self.width / 2, self.height / 2
            try_place(c, tx, ty)

        # 6. 自适应板框
        new_size = None
        if fit_board and placed_boxes:
            x0 = min(bb[0] for bb in placed_boxes.values())
            y0 = min(bb[1] for bb in placed_boxes.values())
            x1 = max(bb[2] for bb in placed_boxes.values())
            y1 = max(bb[3] for bb in placed_boxes.values())
            w = math.ceil((x1 - x0 + 2 * m) * 2) / 2.0
            h = math.ceil((y1 - y0 + 2 * m) * 2) / 2.0
            dx, dy = -x0 + m, -y0 + m
            if abs(dx) > 1e-9 or abs(dy) > 1e-9:
                for c in comps:
                    self.move(c.ref, x=round_n(c.x + dx), y=round_n(c.y + dy))
            self.set_size(w, h)
            new_size = [round_n(w), round_n(h)]

        return dict(
            placed=[dict(ref=c.ref, at=[c.x, c.y]) for c in sorted(comps, key=lambda c: c.ref)],
            counts=dict(connectors=len(conns), ics=len(ics), crystals=len(crystals),
                        caps=len(caps), others=len(others)),
            board_size=new_size,
            note=("布局完成：连接器沿底边、IC 居中、去耦电容贴电源脚；"
                  "走线/过孔已清空，请重跑 pcb_autoroute，再跑 pcb_run_drc 复核"
                  if clear_tracks else "布局完成（保留走线：大概率已悬空，建议重布）"),
        )

    def check_connectivity(self, items: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        items = items or self.copper_items()
        nets = self.nets()
        out = []
        tol = 0.01
        for net, pads in nets.items():
            if len(pads) < 2:
                continue
            members = [it for it in items if it["net"] == net]
            if len(members) < 2:
                out.append(dict(net=net, pad_count=len(pads), groups=0,
                                connected=False, message=f"网络 {net} 有 {len(pads)} 个焊盘但没有任何走线"))
                continue
            parent = list(range(len(members)))

            def find(k):
                while parent[k] != k:
                    parent[k] = parent[parent[k]]
                    k = parent[k]
                return k

            def union(a, b):
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra

            for i in range(len(members)):
                for j in range(i + 1, len(members)):
                    if not self._layer_overlap(members[i]["layer"], members[j]["layer"]):
                        continue
                    if self._item_gap(members[i], members[j]) <= tol:
                        union(i, j)
            groups = len({find(i) for i in range(len(members))})
            out.append(dict(net=net, pad_count=len(pads), groups=groups,
                            connected=groups == 1,
                            message=(f"网络 {net} 已连通（{len(members)} 个铜对象）" if groups == 1
                                     else f"网络 {net} 有 {groups} 个分离的铜块，尚未连通")))
        return out

    # ---------------- 一次性只读体检（对标 dsh-eda-mcp eda_design_audit） ----------------
    def audit(self, currents: Optional[Dict[str, float]] = None,
              parallel_mm: float = 15.0) -> Dict[str, Any]:
        """综合体检：DRC + DFM + 布局 + 布线 + EMC + 连通性，一次给全。

        返回 sections（各项明细）+ checklist（下单前待办）+ summary。只读，不改板子。
        """
        drc = self.drc()
        dfm = self.dfm_report()
        layout = self.layout_audit()
        routing = self.route_audit()
        emc = self.emc_check(currents, parallel_mm=parallel_mm)
        unrouted = [c["net"] for c in drc["connectivity"] if not c["connected"]]
        no_net_pads = [f"{c.ref}.{p.number}" for c in self.components.values()
                       for p in c.pads if not p.net]

        checklist = []
        if drc["error_count"]:
            checklist.append(f"先修 DRC 的 {drc['error_count']} 个错误（pcb_run_drc 看清单）")
        if unrouted:
            checklist.append(f"连通未布完的网络：{('、'.join(unrouted[:6]))}"
                             + ("…" if len(unrouted) > 6 else "") + "（pcb_autoroute）")
        if no_net_pads:
            checklist.append(f"{len(no_net_pads)} 个焊盘没挂网络：{('、'.join(no_net_pads[:5]))}"
                             + ("…" if len(no_net_pads) > 5 else ""))
        if not dfm["pass_factory"]:
            checklist.append("DFM 未达工厂工艺下限（pcb_dfm_report 看哪项超标）")
        if not routing["ok"]:
            checklist.append("布线体检有硬伤（异网走线交叉短路），先改道")
        if not layout["ok"]:
            checklist.append("布局体检有元件重叠")
        if emc["violations"]:
            checklist.append("EMC 违规：载流线宽/串扰（pcb_emc_check 看明细）")
        if not self.pours and len(self.nets()) > 4:
            checklist.append("建议给 GND 铺铜（pcb_add_pour）后重跑 DRC")
        if not self.teardrops and self.vias:
            checklist.append("建议加泪滴（pcb_add_teardrops）提高可靠性")
        if not checklist:
            checklist.append("全部通过：可走 pcb_fab_export 出制造包")

        n_err = drc["error_count"] + len(layout["errors"]) + len(routing["errors"]) + len(emc["violations"])
        n_warn = drc["warning_count"] + len(layout["warnings"]) + len(routing["warnings"]) \
            + len(emc["warnings"]) + (0 if dfm["pass_factory"] else 1)
        return dict(
            ok=n_err == 0 and not unrouted,
            sections=dict(drc=dict(ok=drc["ok"], errors=drc["errors"], warnings=drc["warnings"],
                                   summary=drc["summary"]),
                          dfm=dict(pass_factory=dfm["pass_factory"], issues=dfm["issues"],
                                   summary=dfm["drc_summary"]),
                          layout=dict(ok=layout["ok"], errors=layout["errors"],
                                      warnings=layout["warnings"], infos=layout["infos"],
                                      summary=layout["summary"]),
                          routing=dict(ok=routing["ok"], errors=routing["errors"],
                                       warnings=routing["warnings"], infos=routing["infos"],
                                       summary=routing["summary"]),
                          emc=dict(ok=emc["ok"], violations=emc["violations"],
                                   warnings=emc["warnings"], infos=emc["infos"],
                                   summary=emc["summary"])),
            unrouted=unrouted,
            no_net_pads=no_net_pads[:20],
            checklist=checklist,
            error_count=n_err,
            warning_count=n_warn,
            summary=(f"体检通过：{n_warn} 条提示，{'、'.join(checklist[:2])}"
                     if n_err == 0 and not unrouted else
                     f"体检发现 {n_err} 个错误 / {len(unrouted)} 个未连通网络，按 checklist 逐项修复"),
        )

    # ---------------- 自动布线 ----------------
    def _escape_point(self, pad: Pad) -> Tuple[float, float]:
        """焊盘朝外的引出点：从焊盘 capsule 离元件中心较远的一端再向外推一个半径。"""
        comp = self.components.get(pad.ref)
        if comp is None:
            return (pad.x, pad.y)
        a, b, r = pad.seg()
        da = math.hypot(a[0] - comp.x, a[1] - comp.y)
        db = math.hypot(b[0] - comp.x, b[1] - comp.y)
        px, py = a if da >= db else b
        dx, dy = px - comp.x, py - comp.y
        d = math.hypot(dx, dy)
        if d < 1e-9:
            return (px, py)
        return (px + dx / d * r, py + dy / d * r)

    def autoroute(self, nets: Optional[Sequence[str]] = None, width: float = 0.25,
                  grid: float = 0.25, prefer_layer: str = "F.Cu",
                  max_expand: int = 250000) -> Dict[str, Any]:
        """双层网格 A* 迷宫布线。失败的网络会退回 MST 直连方案。"""
        if nets:
            targets = list(nets)
        else:
            targets = [n for n, p in self.nets().items() if len(p) >= 2]
            # 焊盘少的网络先布：小网络更容易被后来的长线堵死
            targets.sort(key=lambda n: len(self.nets().get(n, [])))
        if not targets:
            return dict(routed_nets=0, track_count=0, via_count=0,
                        note="没有需要布线的网络（每个网络至少要有 2 个焊盘）", conflicts=[])

        poly = self.outline_polygon()
        pad_mm = 3.0
        x0 = min(p[0] for p in poly) - pad_mm
        y0 = min(p[1] for p in poly) - pad_mm
        x1 = max(p[0] for p in poly) + pad_mm
        y1 = max(p[1] for p in poly) + pad_mm
        nx = int(math.ceil((x1 - x0) / grid))
        ny = int(math.ceil((y1 - y0) / grid))
        class_clr = max([float(c.get("clearance") or 0) for c in self.netclasses.values()] + [0.0])
        clr = max(float(self.rules["min_clearance"]), class_clr)

        blocks: Dict[Tuple[int, int, str], set] = {}
        blocks_via: Dict[Tuple[int, int, str], set] = {}

        def _mark(store, a, b, r, net_tag, layers, expand):
            ax, ay = a
            bx, by = b
            rad = r + expand
            ix0 = max(0, int(math.floor((min(ax, bx) - rad - x0) / grid)))
            ix1 = min(nx, int(math.ceil((max(ax, bx) + rad - x0) / grid)))
            iy0 = max(0, int(math.floor((min(ay, by) - rad - y0) / grid)))
            iy1 = min(ny, int(math.ceil((max(ay, by) + rad - y0) / grid)))
            for ix in range(ix0, ix1 + 1):
                cx = x0 + ix * grid
                for iy in range(iy0, iy1 + 1):
                    cy = y0 + iy * grid
                    if _pt_seg_dist(cx, cy, ax, ay, bx, by) - r <= expand + 1e-9:
                        for ly in layers:
                            store.setdefault((ix, iy, ly), set()).add(net_tag)

        def _mark_rect(store, rct, tag, layers, expand):
            cx, cy, w, h, rot = rct
            rad = max(w, h) / 2.0 + expand
            ix0 = max(0, int(math.floor((cx - rad - x0) / grid)))
            ix1 = min(nx, int(math.ceil((cx + rad - x0) / grid)))
            iy0 = max(0, int(math.floor((cy - rad - y0) / grid)))
            iy1 = min(ny, int(math.ceil((cy + rad - y0) / grid)))
            for ix in range(ix0, ix1 + 1):
                px = x0 + ix * grid
                for iy in range(iy0, iy1 + 1):
                    py = y0 + iy * grid
                    lx, ly = rotate_pt(px - cx, py - cy, -rot)
                    if _pt_aabb_dist(lx, ly, w / 2.0, h / 2.0) <= expand + 1e-9:
                        for ly2 in layers:
                            store.setdefault((ix, iy, ly2), set()).add(tag)

        def _mark_both(a, b, r, tag, layers, expand_track, expand_via):
            _mark(blocks, a, b, r, tag, layers, expand_track)
            _mark(blocks_via, a, b, r, tag, layers, expand_via)

        grow = clr + width / 2.0 + grid * 0.5
        grow_via = clr + 0.4 + grid * 0.5
        for it in self.copper_items():
            tag = it["net"] or f"@{it['ref']}"
            layers = ("F.Cu", "B.Cu") if it["layer"] == "*" else (it["layer"],)
            if it.get("rect"):
                _mark_rect(blocks, it["rect"], tag, layers, grow)
                _mark_rect(blocks_via, it["rect"], tag, layers, grow_via)
            else:
                _mark_both(it["a"], it["b"], it["r"], tag, layers, grow, grow_via)

        def cell_of(x, y):
            return (min(nx, max(0, int(round((x - x0) / grid)))),
                    min(ny, max(0, int(round((y - y0) / grid)))))

        def passable(ix, iy, layer, net, endpoints=(), use_via=False):
            if (ix, iy) in endpoints:      # 起终点焊盘本身永远可进出
                return True
            lname = "F.Cu" if layer == 0 else ("B.Cu" if layer == 1 else layer)
            store = blocks_via if use_via else blocks
            s = store.get((ix, iy, lname))
            if not s:
                return True
            return s <= {net}

        DIRS = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
                (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142)]

        def astar(start, goal, net, start_layers=(0, 1), end_layers=(0, 1)):
            sx, sy = start
            gx, gy = goal
            eps = (start, goal)
            heap = []
            came: Dict[Tuple[int, int, int], Optional[Tuple[int, int, int]]] = {}
            gcost: Dict[Tuple[int, int, int], float] = {}
            for li in start_layers:
                if passable(sx, sy, "F.Cu" if li == 0 else "B.Cu", net, eps):
                    st0 = (sx, sy, li)
                    gcost[st0] = 0.0
                    came[st0] = None
                    heapq.heappush(heap, (math.hypot(sx - gx, sy - gy), 0.0, sx, sy, li, 0))
            if not heap:
                return None
            expansions = 0
            while heap:
                f, g, ix, iy, li, _ = heapq.heappop(heap)
                if (ix, iy) == (gx, gy) and li in end_layers:
                    path = []
                    st = (ix, iy, li)
                    while st is not None:
                        path.append(st)
                        st = came[st]
                    return path[::-1]
                if g > gcost.get((ix, iy, li), 1e18) + 1e-9:
                    continue
                expansions += 1
                if expansions > max_expand:
                    return None
                for dx, dy, c in DIRS:
                    jx, jy = ix + dx, iy + dy
                    if not (0 <= jx <= nx and 0 <= jy <= ny):
                        continue
                    if dx and dy:
                        if not passable(ix + dx, iy, li, net, eps) or \
                           not passable(ix, iy + dy, li, net, eps):
                            continue
                    if not passable(jx, jy, li, net, eps):
                        continue
                    ng = g + c
                    st = (jx, jy, li)
                    if ng + 1e-9 < gcost.get(st, 1e18):
                        gcost[st] = ng
                        came[st] = (ix, iy, li)
                        h = math.hypot(jx - gx, jy - gy)
                        heapq.heappush(heap, (ng + h, ng, jx, jy, li, 0))
                other = 1 - li
                if (ix, iy) not in eps and \
                   passable(ix, iy, other, net, eps, use_via=True) and \
                   passable(ix, iy, li, net, eps, use_via=True):
                    ng = g + 12.0
                    st = (ix, iy, other)
                    if ng + 1e-9 < gcost.get(st, 1e18):
                        gcost[st] = ng
                        came[st] = (ix, iy, li)
                        h = math.hypot(ix - gx, iy - gy)
                        heapq.heappush(heap, (ng + h, ng, ix, iy, other, 0))
            return None

        def rdp(points, eps):
            if len(points) <= 2:
                return points
            a, b = points[0], points[-1]
            dmax, idx = -1.0, 0
            for i in range(1, len(points) - 1):
                d = _pt_seg_dist(points[i][0], points[i][1], a[0], a[1], b[0], b[1])
                if d > dmax:
                    dmax, idx = d, i
            if dmax > eps:
                left = rdp(points[:idx + 1], eps)
                right = rdp(points[idx:], eps)
                return left[:-1] + right
            return [a, b]

        made_tracks = 0
        made_vias = 0
        conflicts: List[Dict[str, Any]] = []
        routed = 0

        # 第一遍：为每个焊盘生成朝外的扇出短段，先把出口占住（fanout-first）
        for net in targets:
            for p in self.nets().get(net, []):
                ep = self._escape_point(p)
                if math.hypot(ep[0] - p.x, ep[1] - p.y) > 0.05:
                    lyr = "F.Cu" if p.type == "tht" else ("F.Cu" if p.layer == "F.Cu" else "B.Cu")
                    self.add_track(p.x, p.y, ep[0], ep[1], width, lyr, net)
                    made_tracks += 1
                    _mark_both((p.x, p.y), ep, width / 2.0, net, (lyr,), grow, grow_via)

        for net in targets:
            pads = self.nets().get(net, [])
            if len(pads) < 2:
                continue
            centers = [(p.x, p.y) for p in pads]
            in_tree = [0]
            rest = list(range(1, len(centers)))
            edges = []
            while rest:
                best = None
                for i in in_tree:
                    for j in rest:
                        d = math.hypot(centers[i][0] - centers[j][0], centers[i][1] - centers[j][1])
                        if best is None or d < best[0]:
                            best = (d, i, j)
                edges.append((best[1], best[2]))
                in_tree.append(best[2])
                rest.remove(best[2])

            ok_any = False
            for i, j in edges:
                pa, pb = pads[i], pads[j]

                def _layers_of(p):
                    if p.type == "tht":
                        return (0, 1)
                    return (0,) if p.layer == "F.Cu" else (1,)

                # 从焊盘「外端」起布，避免 QFP 这类密集引脚在封装内部出不来
                ea = self._escape_point(pa)
                eb = self._escape_point(pb)
                a, b = ea, eb
                path = astar(cell_of(*a), cell_of(*b), net,
                             start_layers=_layers_of(pa), end_layers=_layers_of(pb))
                if path is None:
                    conflicts.append(dict(net=net, from_=[round_n(a[0]), round_n(a[1])],
                                          to=[round_n(b[0]), round_n(b[1])],
                                          note="A* 未找到通路，保留给手动布线"))
                    continue
                ok_any = True
                # 规整路径：只合并「方向完全一致」的连续格子，绝不跨障碍抄近路
                segs: List[Tuple[Tuple[float, float], Tuple[float, float], str]] = []
                npts = len(path)
                k = 0
                while k < npts - 1:
                    li = path[k][2]
                    m = k
                    while m < npts - 1 and path[m + 1][2] == li:
                        m += 1
                    keys = [k]
                    for t in range(k + 1, m):
                        d1 = (path[t][0] - path[t - 1][0], path[t][1] - path[t - 1][1])
                        d2 = (path[t + 1][0] - path[t][0], path[t + 1][1] - path[t][1])
                        if d1 != d2:
                            keys.append(t)
                    keys.append(m)
                    for u, v in zip(keys, keys[1:]):
                        p = (x0 + path[u][0] * grid, y0 + path[u][1] * grid)
                        q = (x0 + path[v][0] * grid, y0 + path[v][1] * grid)
                        if math.hypot(q[0] - p[0], q[1] - p[1]) > 1e-6:
                            segs.append((p, q, "F.Cu" if li == 0 else "B.Cu"))
                    if m < npts - 1:
                        vx, vy = x0 + path[m][0] * grid, y0 + path[m][1] * grid
                        if not any(math.hypot(vv.x - vx, vv.y - vy) < 0.2 for vv in self.vias):
                            self.add_via(vx, vy, net=net)
                            made_vias += 1
                            _mark_both((vx, vy), (vx, vy), 0.4, net, ("F.Cu", "B.Cu"), grow, grow_via)
                    k = m + 1
                for (p, q, l) in segs:
                    self.add_track(p[0], p[1], q[0], q[1], width, l, net)
                    made_tracks += 1
                    _mark_both(p, q, width / 2.0, net, (l,), grow, grow_via)
            if ok_any:
                routed += 1

        note = f"已为 {routed}/{len(targets)} 个网络布线：{made_tracks} 段走线"
        if made_vias:
            note += f"、{made_vias} 个过孔"
        if conflicts:
            note += f"；{len(conflicts)} 条连接未布通"
        return dict(routed_nets=routed, track_count=made_tracks, via_count=made_vias,
                    note=note, conflicts=conflicts)

    def _autoroute_mst(self, nets: Optional[Sequence[str]] = None, width: float = 0.25,
                       prefer_layer: str = "F.Cu") -> Dict[str, Any]:
        targets = list(nets) if nets else [n for n, p in self.nets().items() if len(p) >= 2]
        made: List[int] = []
        failed: List[Dict[str, Any]] = []
        flipped = 0
        for net in targets:
            pads = self.nets().get(net, [])
            if len(pads) < 2:
                continue
            # 起止点用焊盘「外端」，避免走线横穿封装体压到相邻引脚
            nodes = [self._escape_point(p) for p in pads]
            in_tree = [0]
            rest = list(range(1, len(nodes)))
            edges = []
            while rest:
                best = None
                for i in in_tree:
                    for j in rest:
                        d = math.hypot(nodes[i][0] - nodes[j][0], nodes[i][1] - nodes[j][1])
                        if best is None or d < best[0]:
                            best = (d, i, j)
                edges.append((best[1], best[2]))
                in_tree.append(best[2])
                rest.remove(best[2])
            for i, j in edges:
                a, b = nodes[i], nodes[j]
                placed = False
                for layer in (prefer_layer, "B.Cu" if prefer_layer == "F.Cu" else "F.Cu"):
                    segs = self._segs_45(a, b)
                    if self._path_clear(segs, width, layer, net):
                        for s in segs:
                            self.add_track(s[0][0], s[0][1], s[1][0], s[1][1], width, layer, net)
                            made.append(len(self.tracks) - 1)
                        placed = True
                        break
                if not placed:
                    other = "B.Cu" if prefer_layer == "F.Cu" else "F.Cu"
                    segs = self._segs_45(a, b)
                    if self._path_clear(segs, width, other, net):
                        self.add_via(a[0], a[1], net=net)
                        self.add_via(b[0], b[1], net=net)
                        flipped += 1
                        for s in segs:
                            self.add_track(s[0][0], s[0][1], s[1][0], s[1][1], width, other, net)
                            made.append(len(self.tracks) - 1)
                        failed.append(dict(net=net, from_=[round_n(a[0]), round_n(a[1])],
                                           to=[round_n(b[0]), round_n(b[1])],
                                           note="直线路径冲突，已翻到 " + other + " 并加过孔"))
                    else:
                        failed.append(dict(net=net, from_=[round_n(a[0]), round_n(a[1])],
                                           to=[round_n(b[0]), round_n(b[1])],
                                           note="两层均有冲突，已跳过该连接，需手动布线"))
        return dict(routed_nets=len(targets), track_count=len(made), via_count=flipped,
                    note=f"已为 {len(targets)} 个网络生成 {len(made)} 段走线"
                         + (f"，{flipped} 处翻层" if flipped else ""),
                    conflicts=failed)

    @staticmethod
    def _segs_45(a, b) -> List[Tuple[Tuple[float, float], Tuple[float, float]]]:
        x1, y1 = a
        x2, y2 = b
        dx, dy = x2 - x1, y2 - y1
        if abs(dx) < 1e-9 or abs(dy) < 1e-9 or abs(abs(dx) - abs(dy)) < 1e-9:
            return [((x1, y1), (x2, y2))]
        if abs(dx) > abs(dy):
            mx = x2 - (abs(dx) - abs(dy)) * (1 if dx > 0 else -1)
            return [((x1, y1), (mx, y1)), ((mx, y1), (x2, y2))]
        my = y2 - (abs(dy) - abs(dx)) * (1 if dy > 0 else -1)
        return [((x1, y1), (x1, my)), ((x1, my), (x2, y2))]

    def _path_clear(self, segs, width: float, layer: str, net: str) -> bool:
        items = self.copper_items()
        for s in segs:
            probe = dict(kind="track", ref="probe", net=net, layer=layer,
                         a=s[0], b=s[1], r=width / 2.0, center=s[0], w=width, h=width, shape="seg")
            for it in items:
                if it["net"] and it["net"] == net:
                    continue
                if not self._layer_overlap(it["layer"], layer):
                    continue
                if self._item_gap(probe, it) < self.rules["min_clearance"]:
                    return False
        return True

    # ---------------- 序列化 ----------------
    def to_dict(self) -> Dict[str, Any]:
        return dict(name=self.name, version=VERSION,
                    width=round_n(self.width), height=round_n(self.height),
                    outline=[[round_n(x), round_n(y)] for x, y in self.outline],
                    rules=dict(self.rules), meta=dict(self.meta),
                    process=self.process, netclasses=json.loads(json.dumps(self.netclasses)),
                    components=[c.to_dict() for c in self.components.values()],
                    tracks=[t.to_dict() for t in self.tracks],
                    vias=[v.to_dict() for v in self.vias],
                    texts=[t.to_dict() for t in self.texts],
                    pours=[p.to_dict() for p in self.pours],
                    teardrops=[t.to_dict() for t in self.teardrops])

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Board":
        b = cls(data.get("width", 50), data.get("height", 40), data.get("name", "board"))
        b.outline = [tuple(p) for p in data.get("outline", [])]
        b.rules.update(data.get("rules", {}))
        b.process = data.get("process", "jlc_standard")
        if data.get("netclasses"):
            b.netclasses = data["netclasses"]
        b.meta = data.get("meta", {})
        for cd in data.get("components", []):
            comp = Component(ref=cd["ref"], footprint=cd["footprint"], x=cd["x"], y=cd["y"],
                             rotation=cd.get("rotation", 0), layer=cd.get("layer", "F.Cu"),
                             value=cd.get("value", ""))
            b._rebuild_pads(comp, {p["number"]: p.get("net", "") for p in cd.get("pads", [])})
            b.components[comp.ref] = comp
        for t in data.get("tracks", []):
            b.tracks.append(Track(tuple(t["start"]), tuple(t["end"]), t.get("width", 0.25),
                                  t.get("layer", "F.Cu"), t.get("net", "")))
        for v in data.get("vias", []):
            b.vias.append(Via(v["x"], v["y"], v.get("dia", 0.8), v.get("drill", 0.4), v.get("net", "")))
        for t in data.get("texts", []):
            b.texts.append(TextItem(t["text"], t["x"], t["y"], t.get("layer", "F.SilkS"),
                                    t.get("size", 1.0)))
        for pd in data.get("pours", []):
            r = pd.get("rect", [0, 0, 10, 10])
            b.pours.append(CopperPour(
                layer=pd.get("layer", "F.Cu"), net=pd.get("net", "GND"),
                x0=r[0], y0=r[1], x1=r[2], y1=r[3],
                clearance=pd.get("clearance", 0.3),
                min_island=pd.get("min_island", 4.0),
                strips=[list(s) for s in pd.get("strips", [])],
                removed_islands=pd.get("removed_islands", 0),
                area_mm2=pd.get("area_mm2", 0.0)))
        for td in data.get("teardrops", []):
            b.teardrops.append(Teardrop(layer=td.get("layer", "F.Cu"), net=td.get("net", ""),
                                        points=[tuple(p) for p in td.get("points", [])]))
        return b

    def save(self, path: str) -> str:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        return path

    @classmethod
    def load(cls, path: str) -> "Board":
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    def snapshot(self) -> Dict[str, Any]:
        return self.to_dict()

    def restore(self, snap: Dict[str, Any]) -> None:
        other = Board.from_dict(snap)
        self.__dict__.update(other.__dict__)

    def stats(self) -> Dict[str, Any]:
        tht = sum(1 for c in self.components.values() for p in c.pads if p.type == "tht")
        smd = sum(1 for c in self.components.values() for p in c.pads if p.type == "smd")
        return dict(
            name=self.name,
            size_mm=dict(w=round_n(self.width), h=round_n(self.height)),
            area_mm2=round_n(self.width * self.height, 1),
            components=len(self.components),
            pads=tht + smd, tht_pads=tht, smd_pads=smd,
            tracks=len(self.tracks), vias=len(self.vias),
            nets=len([n for n in self.nets() if n]),
            pours=len(self.pours),
            pour_area_mm2=round_n(sum(p.area_mm2 for p in self.pours), 1),
            teardrops=len(self.teardrops),
            total_track_length_mm=round_n(sum(math.hypot(t.end[0] - t.start[0], t.end[1] - t.start[1])
                                              for t in self.tracks), 2),
        )

    def summary_text(self) -> str:
        s = self.stats()
        lines = [
            f"板名：{s['name']}",
            f"尺寸：{s['size_mm']['w']} x {s['size_mm']['h']} mm（{s['area_mm2']} mm²）",
            f"元件：{s['components']} 个，焊盘 {s['pads']} 个（贴片 {s['smd_pads']} / 直插 {s['tht_pads']}）",
            f"走线：{s['tracks']} 段，总长 {s['total_track_length_mm']} mm；过孔 {s['vias']} 个",
            f"网络：{s['nets']} 个"
            + (f"；铺铜 {s['pours']} 块共 {s['pour_area_mm2']} mm²" if s["pours"] else "")
            + (f"；泪滴 {s['teardrops']} 个" if s["teardrops"] else ""),
        ]
        if self.components:
            lines.append("元件清单：" + "，".join(
                f"{c.ref}({c.footprint})" for c in sorted(self.components.values(), key=lambda x: x.ref)))
        return "\n".join(lines)


# --------------------------------------------------------------------------
# SVG 渲染
# --------------------------------------------------------------------------
def render_svg(board: Board, scale: float = 10.0, theme: str = "dark",
               show_silk: bool = True, show_refs: bool = True,
               layers: Optional[Sequence[str]] = None) -> str:
    """把板子渲染成 SVG 字符串（scale = 每毫米多少像素）。"""
    poly = board.outline_polygon()
    pad_mm = 4.0
    ox = min(p[0] for p in poly) - pad_mm
    oy = min(p[1] for p in poly) - pad_mm
    W = (max(p[0] for p in poly) - min(p[0] for p in poly)) + pad_mm * 2
    H = (max(p[1] for p in poly) - min(p[1] for p in poly)) + pad_mm * 2

    if theme == "light":
        bg, board_fill, board_stroke = "#f2f4f7", "#ffffff", "#c9d1d9"
        silk, text_c = "#8792a2", "#3c4756"
    else:
        bg, board_fill, board_stroke = "#11161d", "#1a3a2e", "#ffd24a"
        silk, text_c = "#e8eef5", "#cfd8e3"

    def X(x):
        return (x - ox) * scale

    def Y(y):
        return (y - oy) * scale

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W*scale:.0f}" height="{H*scale:.0f}" '
           f'viewBox="0 0 {W*scale:.2f} {H*scale:.2f}">',
           f'<rect x="0" y="0" width="{W*scale:.2f}" height="{H*scale:.2f}" fill="{bg}"/>']

    # 板框
    pts = " ".join(f"{X(p[0]):.2f},{Y(p[1]):.2f}" for p in poly)
    out.append(f'<polygon points="{pts}" fill="{board_fill}" stroke="{board_stroke}" '
               f'stroke-width="{max(1.0, 0.12*scale):.2f}"/>')

    want = set(layers) if layers else None

    def want_layer(l):
        return want is None or l in want

    # 底层走线（先画）
    if want_layer("B.Cu"):
        for p in board.pours:                      # 底层铺铜（先画，走线压在上面）
            if p.layer == "B.Cu":
                col = LAYER_COLORS["B.Cu"]
                for s in p.strips:
                    out.append(f'<rect x="{X(s[0]):.2f}" y="{Y(s[1]):.2f}" '
                               f'width="{(s[2]-s[0])*scale:.2f}" height="{(s[3]-s[1])*scale:.2f}" '
                               f'fill="{col}" fill-opacity="0.55"/>')
        for t in board.tracks:
            if t.layer == "B.Cu":
                out.append(f'<line x1="{X(t.start[0]):.2f}" y1="{Y(t.start[1]):.2f}" '
                           f'x2="{X(t.end[0]):.2f}" y2="{Y(t.end[1]):.2f}" '
                           f'stroke="{LAYER_COLORS["B.Cu"]}" stroke-opacity="0.85" '
                           f'stroke-width="{t.width*scale:.2f}" stroke-linecap="round"/>')
    # 顶层走线
    if want_layer("F.Cu"):
        for p in board.pours:                      # 顶层铺铜
            if p.layer == "F.Cu":
                col = LAYER_COLORS["F.Cu"]
                for s in p.strips:
                    out.append(f'<rect x="{X(s[0]):.2f}" y="{Y(s[1]):.2f}" '
                               f'width="{(s[2]-s[0])*scale:.2f}" height="{(s[3]-s[1])*scale:.2f}" '
                               f'fill="{col}" fill-opacity="0.55"/>')
        for t in board.tracks:
            if t.layer == "F.Cu":
                out.append(f'<line x1="{X(t.start[0]):.2f}" y1="{Y(t.start[1]):.2f}" '
                           f'x2="{X(t.end[0]):.2f}" y2="{Y(t.end[1]):.2f}" '
                           f'stroke="{LAYER_COLORS["F.Cu"]}" stroke-width="{t.width*scale:.2f}" '
                           f'stroke-linecap="round"/>')
        for td in board.teardrops:                 # 泪滴补铜
            if td.layer == "F.Cu":
                pts = " ".join(f"{X(px):.2f},{Y(py):.2f}" for px, py in td.points)
                out.append(f'<polygon points="{pts}" fill="{LAYER_COLORS["F.Cu"]}"/>')

    # 丝印
    if show_silk and want_layer("F.SilkS"):
        for c in board.components.values():
            info = FOOTPRINTS.get(c.footprint, dict(body=(4, 4), silk=[]))
            bw, bh = info["body"]
            if c.layer == "F.Cu":
                out.append(
                    f'<g transform="translate({X(c.x):.2f},{Y(c.y):.2f}) rotate({c.rotation:.1f})">'
                    f'<rect x="{-bw/2*scale:.2f}" y="{-bh/2*scale:.2f}" '
                    f'width="{bw*scale:.2f}" height="{bh*scale:.2f}" fill="none" '
                    f'stroke="{silk}" stroke-opacity="0.55" stroke-width="{0.1*scale:.2f}"/>')
                for (sx, sy, sw, sh) in info.get("silk", []):
                    out.append(f'<rect x="{sx*scale:.2f}" y="{sy*scale:.2f}" width="{sw*scale:.2f}" '
                               f'height="{sh*scale:.2f}" fill="{silk}" fill-opacity="0.35"/>')
                if show_refs:
                    out.append(f'<text x="0" y="{-bh/2*scale - 2:.2f}" font-size="{1.1*scale:.2f}" '
                               f'font-family="monospace" fill="{text_c}" text-anchor="middle">{c.ref}</text>')
                out.append('</g>')

    # 焊盘
    for c in board.components.values():
        for p in c.pads:
            col = LAYER_COLORS["pad"] if p.layer == "F.Cu" else "#8f7a2a"
            out.append(f'<g opacity="{1.0 if p.layer=="F.Cu" else 0.75}">')
            if p.shape == "circle":
                out.append(f'<circle cx="{X(p.x):.2f}" cy="{Y(p.y):.2f}" '
                           f'r="{max(p.w,p.h)/2*scale:.2f}" fill="{col}"/>')
            else:
                rx = min(p.w, p.h) * 0.25 * scale if p.shape == "roundrect" else 0
                out.append(f'<rect x="{X(p.x-p.w/2):.2f}" y="{Y(p.y-p.h/2):.2f}" '
                           f'width="{p.w*scale:.2f}" height="{p.h*scale:.2f}" rx="{rx:.2f}" fill="{col}"/>')
            if p.drill:
                out.append(f'<circle cx="{X(p.x):.2f}" cy="{Y(p.y):.2f}" r="{p.drill/2*scale:.2f}" '
                           f'fill="{LAYER_COLORS["drill"]}"/>')
            out.append('</g>')

    # 过孔
    for v in board.vias:
        out.append(f'<circle cx="{X(v.x):.2f}" cy="{Y(v.y):.2f}" r="{v.dia/2*scale:.2f}" '
                   f'fill="{LAYER_COLORS["via"]}"/>'
                   f'<circle cx="{X(v.x):.2f}" cy="{Y(v.y):.2f}" r="{v.drill/2*scale:.2f}" '
                   f'fill="{LAYER_COLORS["drill"]}"/>')
    for td in board.teardrops:                     # 底层泪滴
        if td.layer == "B.Cu":
            pts = " ".join(f"{X(px):.2f},{Y(py):.2f}" for px, py in td.points)
            out.append(f'<polygon points="{pts}" fill="{LAYER_COLORS["B.Cu"]}" fill-opacity="0.85"/>')

    # 文字
    for t in board.texts:
        out.append(f'<text x="{X(t.x):.2f}" y="{Y(t.y):.2f}" font-size="{t.size*scale:.2f}" '
                   f'font-family="monospace" fill="{text_c}">{_esc(t.text)}</text>')

    # 比例尺
    bar = 10 * scale
    out.append(f'<line x1="8" y1="{H*scale-12:.2f}" x2="{8+bar:.2f}" y2="{H*scale-12:.2f}" '
               f'stroke="{text_c}" stroke-width="2"/>')
    out.append(f'<text x="8" y="{H*scale-16:.2f}" font-size="11" font-family="monospace" '
               f'fill="{text_c}">10 mm</text>')
    out.append('</svg>')
    return "\n".join(out)


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def render_html(board: Board, scale: float = 10.0, title: Optional[str] = None) -> str:
    svg = render_svg(board, scale)
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8">'
            f'<title>{_esc(title or board.name)}</title>'
            f'<style>body{{margin:0;background:#0b0e13;display:flex;flex-direction:column;'
            f'align-items:center;font-family:system-ui,sans-serif;color:#cfd8e3}}'
            f'pre{{text-align:left;padding:16px;font-size:12px;line-height:1.6}}</style></head><body>'
            f'{svg}<pre>{_esc(board.summary_text())}</pre></body></html>')


# --------------------------------------------------------------------------
# KiCad 导出 / 导入
# --------------------------------------------------------------------------
def to_kicad_pcb(board: Board, project: Optional[str] = None) -> str:
    project = project or board.name
    net_names = sorted({n for n in board.nets() if n})
    net_id = {n: i + 1 for i, n in enumerate(net_names)}
    L: List[str] = []
    L.append('(kicad_pcb (version 20240108) (generator "pcbmt") (generator_version "1.0")')
    L.append('  (general (thickness 1.6))')
    L.append(f'  (paper "A4")')
    L.append('  (layers')
    L.append('    (0 "F.Cu" signal)')
    L.append('    (31 "B.Cu" signal)')
    L.append('    (32 "B.Adhes" user "B.Adhesive")')
    L.append('    (33 "F.Adhes" user "F.Adhesive")')
    L.append('    (34 "B.Paste" user)')
    L.append('    (35 "F.Paste" user)')
    L.append('    (36 "B.SilkS" user "B.Silkscreen")')
    L.append('    (37 "F.SilkS" user "F.Silkscreen")')
    L.append('    (38 "B.Mask" user)')
    L.append('    (39 "F.Mask" user)')
    L.append('    (44 "Edge.Cuts" user)')
    L.append('  )')
    L.append('  (setup (pad_to_mask_clearance 0))')
    L.append(f'  (title_block (title "{_q(project)}") (date "{datetime.now():%Y-%m-%d}") '
             f'(rev "1.0") (company "PCBMakingTool"))')
    L.append('  (net 0 "")')
    for n in net_names:
        L.append(f'  (net {net_id[n]} "{_q(n)}")')

    # 元件
    for c in sorted(board.components.values(), key=lambda x: x.ref):
        info = FOOTPRINTS.get(c.footprint, dict(body=(4, 4), silk=[], name=c.footprint))
        bw, bh = info["body"]
        L.append(f'  (footprint "pcbmt:{c.footprint}" (layer "{c.layer}")')
        L.append(f'    (at {c.x:.4f} {c.y:.4f} {c.rotation:.4f})')
        ref_y = -bh / 2 - 1.2
        L.append(f'    (property "Reference" "{_q(c.ref)}" (at {c.x:.4f} {c.y + ref_y:.4f} {c.rotation:.1f}) '
                 f'(layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))')
        L.append(f'    (property "Value" "{_q(c.value)}" (at {c.x:.4f} {c.y + bh/2 + 1.2:.4f} {c.rotation:.1f}) '
                 f'(layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))')
        L.append(f'    (attr {"through_hole" if any(p.type=="tht" for p in c.pads) else "smd"})')
        L.append(f'    (fp_rect (start {-bw/2:.3f} {-bh/2:.3f}) (end {bw/2:.3f} {bh/2:.3f}) '
                 f'(stroke (width 0.12) (type solid)) (fill none) (layer "F.SilkS"))')
        for (sx, sy, sw, sh) in info.get("silk", []):
            L.append(f'    (fp_rect (start {sx:.3f} {sy:.3f}) (end {sx+sw:.3f} {sy+sh:.3f}) '
                     f'(stroke (width 0.12) (type solid)) (fill solid) (layer "F.SilkS"))')
        for p in c.pads:
            shape = "circle" if p.shape == "circle" else ("oval" if p.shape == "oval" else
                                                          ("roundrect" if p.shape == "roundrect" else "rect"))
            layers = (f'"{c.layer}" "{_mask_layer(c.layer)}" "{_paste_layer(c.layer)}"'
                      if p.type == "smd" else f'"*.Cu" "*.Mask"')
            L.append(f'    (pad "{p.number}" {p.type} {shape} (at {p.local_x:.4f} {p.local_y:.4f}) '
                     f'(size {p.w:.4f} {p.h:.4f}) (layers {layers})'
                     + (f' (roundrect_rratio 0.25)' if shape == "roundrect" else '')
                     + (f' (drill {p.drill:.3f})' if p.drill else '')
                     + (f' (net {net_id.get(p.net, 0)} "{_q(p.net)}")' if p.net else '')
                     + ')')
        L.append('  )')

    # 板框
    poly = board.outline_polygon()
    for a, b in zip(poly, poly[1:] + poly[:1]):
        L.append(f'  (gr_line (start {a[0]:.4f} {a[1]:.4f}) (end {b[0]:.4f} {b[1]:.4f}) '
                 f'(stroke (width 0.1) (type default)) (layer "Edge.Cuts"))')

    # 走线
    for t in board.tracks:
        net = f' (net {net_id[t.net]} "{_q(t.net)}")' if t.net else ''
        L.append(f'  (segment (start {t.start[0]:.4f} {t.start[1]:.4f}) '
                 f'(end {t.end[0]:.4f} {t.end[1]:.4f}) (width {t.width:.4f}) '
                 f'(layer "{t.layer}"){net})')
    # 过孔
    for v in board.vias:
        net = f' (net {net_id[v.net]} "{_q(v.net)}")' if v.net else ''
        L.append(f'  (via (at {v.x:.4f} {v.y:.4f}) (size {v.dia:.3f}) (drill {v.drill:.3f}) '
                 f'(layers "F.Cu" "B.Cu"){net})')
    # 丝印文字
    for t in board.texts:
        L.append(f'  (gr_text "{_q(t.text)}" (at {t.x:.4f} {t.y:.4f}) (layer "{t.layer}") '
                 f'(effects (font (size {t.size:.2f} {t.size:.2f}) (thickness 0.15))))')
    L.append(')')
    return "\n".join(L) + "\n"


def _q(s: str) -> str:
    return (s or "").replace('"', '\\"')


def _mask_layer(layer: str) -> str:
    return "F.Mask" if layer == "F.Cu" else "B.Mask"


def _paste_layer(layer: str) -> str:
    return "F.Paste" if layer == "F.Cu" else "B.Paste"


def _sexpr(text: str) -> List[Any]:
    tokens = re.findall(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()]+', text)
    stack: List[List[Any]] = [[]]
    for tk in tokens:
        if tk == "(":
            new: List[Any] = []
            stack[-1].append(new)
            stack.append(new)
        elif tk == ")":
            if len(stack) > 1:
                stack.pop()
        else:
            if tk.startswith('"'):
                tk = tk[1:-1].replace('\\"', '"')
            stack[-1].append(tk)
    return stack[0]


def _find_all(node, key: str) -> List[List[Any]]:
    out = []
    if isinstance(node, list):
        for ch in node:
            if isinstance(ch, list) and ch and ch[0] == key:
                out.append(ch)
            else:
                out.extend(_find_all(ch, key))
    return out


def _child(node, key: str):
    if isinstance(node, list):
        for ch in node:
            if isinstance(ch, list) and ch and ch[0] == key:
                return ch
    return None


def _num(s, default=0.0) -> float:
    try:
        return float(s)
    except (TypeError, ValueError):
        return default


def from_kicad_pcb(text: str, name: str = "imported") -> Board:
    """从 KiCad .kicad_pcb 文本导入（支持常见 5/6/7/8 格式）。"""
    tree = _sexpr(text)
    root = None
    for node in tree:
        if isinstance(node, list) and node and node[0] == "kicad_pcb":
            root = node
            break
    if root is None:
        raise PCBError("不是合法的 kicad_pcb 文件（未找到 kicad_pcb 根节点）")

    net_names: Dict[str, str] = {}
    for n in _find_all(root, "net"):
        if len(n) >= 3:
            net_names[str(n[1])] = str(n[2])
        elif len(n) >= 2:
            net_names[str(n[1])] = str(n[1])

    comps = []
    pads_all = []
    tracks = []
    vias = []
    edge_pts: List[Tuple[float, float]] = []

    for fp in _find_all(root, "footprint"):
        lib = str(fp[1]) if len(fp) > 1 and isinstance(fp[1], str) else "unknown"
        short = lib.split(":")[-1]
        layer_node = _child(fp, "layer")
        layer = str(layer_node[1]) if layer_node and len(layer_node) > 1 else "F.Cu"
        at = _child(fp, "at") or ["at", "0", "0", "0"]
        x, y = _num(at[1]), _num(at[2])
        rot = _num(at[3]) if len(at) > 3 else 0.0
        ref, value = "", ""
        for pr in _find_all(fp, "property") + _find_all(fp, "fp_text"):
            if len(pr) >= 3:
                if pr[1] in ("Reference", "reference"):
                    ref = str(pr[2])
                elif pr[1] in ("Value", "value"):
                    value = str(pr[2])
        if not ref:
            ref = f"U{len(comps)+1}"
        pads = []
        for pad in _find_all(fp, "pad"):
            num = str(pad[1]) if len(pad) > 1 else "1"
            ptype = str(pad[2]) if len(pad) > 2 else "smd"
            pat = _child(pad, "at") or ["at", "0", "0", "0"]
            size = _child(pad, "size") or ["size", "1", "1"]
            drill_node = _child(pad, "drill")
            net_node = _child(pad, "net")
            net = ""
            if net_node and len(net_node) >= 3:
                net = str(net_node[2])
            elif net_node and len(net_node) >= 2:
                net = net_names.get(str(net_node[1]), "")
            px, py = _num(pat[1]), _num(pat[2])
            shape = "circle" if ptype == "tht" else "rect"
            for cand in pad[3:]:
                if isinstance(cand, str) and cand in ("circle", "rect", "roundrect", "oval", "custom"):
                    shape = cand
                    break
            w, h = _num(size[1], 1.0), _num(size[2], 1.0)
            drill = 0.0
            if drill_node and len(drill_node) > 1:
                drill = _num(drill_node[1])
            pads.append(dict(number=num, x=px, y=py, w=w, h=h, shape=shape,
                             drill=drill, type="tht" if ptype == "tht" else "smd",
                             net=net, layer=layer))
        comps.append(dict(ref=ref, footprint=short, x=x, y=y, rotation=rot,
                          layer=layer, value=value or short, pads=pads))
        pads_all.extend(pads)

    for seg in _find_all(root, "segment"):
        s = _child(seg, "start") or ["start", "0", "0"]
        e = _child(seg, "end") or ["end", "0", "0"]
        w = _child(seg, "width") or ["width", "0.25"]
        l = _child(seg, "layer") or ["layer", "F.Cu"]
        nt = _child(seg, "net")
        net = ""
        if nt and len(nt) >= 3:
            net = str(nt[2])
        elif nt and len(nt) >= 2:
            net = net_names.get(str(nt[1]), "")
        tracks.append(dict(start=[_num(s[1]), _num(s[2])], end=[_num(e[1]), _num(e[2])],
                           width=_num(w[1], 0.25), layer=str(l[1]), net=net))

    for v in _find_all(root, "via"):
        at = _child(v, "at") or ["at", "0", "0"]
        size = _child(v, "size") or ["size", "0.8"]
        drill = _child(v, "drill") or ["drill", "0.4"]
        nt = _child(v, "net")
        net = ""
        if nt and len(nt) >= 3:
            net = str(nt[2])
        elif nt and len(nt) >= 2:
            net = net_names.get(str(nt[1]), "")
        vias.append(dict(x=_num(at[1]), y=_num(at[2]), dia=_num(size[1], 0.8),
                         drill=_num(drill[1], 0.4), net=net))

    for ln in _find_all(root, "gr_line"):
        lay = _child(ln, "layer")
        if lay and len(lay) > 1 and str(lay[1]) == "Edge.Cuts":
            s = _child(ln, "start")
            e = _child(ln, "end")
            if s and e:
                p1 = (_num(s[1]), _num(s[2]))
                p2 = (_num(e[1]), _num(e[2]))
                if not edge_pts:
                    edge_pts.append(p1)
                if edge_pts[-1] != p1:
                    edge_pts.append(p1)
                edge_pts.append(p2)

    xs = [c["x"] for c in comps] + [p[0] for p in edge_pts]
    ys = [c["y"] for c in comps] + [p[1] for p in edge_pts]
    width = (max(xs) - min(xs)) if xs else 50.0
    height = (max(ys) - min(ys)) if ys else 40.0

    b = Board(max(width, 5.0) + 10.0, max(height, 5.0) + 10.0, name=name)
    if len(edge_pts) >= 3:
        uniq = []
        for p in edge_pts:
            if not uniq or (abs(p[0] - uniq[-1][0]) > 1e-6 or abs(p[1] - uniq[-1][1]) > 1e-6):
                uniq.append(p)
        if len(uniq) >= 3 and uniq[0] == uniq[-1]:
            uniq.pop()
        b.outline = uniq
        b.width = max(p[0] for p in uniq) - min(p[0] for p in uniq)
        b.height = max(p[1] for p in uniq) - min(p[1] for p in uniq)

    for c in comps:
        comp = Component(ref=c["ref"], footprint=c["footprint"], x=c["x"], y=c["y"],
                         rotation=c["rotation"], layer=c["layer"], value=c["value"])
        pads = []
        for pd in c["pads"]:
            rx, ry = rotate_pt(pd["x"], pd["y"], c["rotation"])
            pads.append(Pad(number=pd["number"], x=c["x"] + rx, y=c["y"] + ry,
                            w=pd["w"], h=pd["h"], shape=pd["shape"], drill=pd["drill"],
                            type=pd["type"], net=pd["net"], layer=c["layer"],
                            ref=c["ref"], local_x=pd["x"], local_y=pd["y"],
                            rotation=c["rotation"]))
        comp.pads = pads
        b.components[comp.ref] = comp

    for t in tracks:
        b.tracks.append(Track(tuple(t["start"]), tuple(t["end"]), t["width"], t["layer"], t["net"]))
    for v in vias:
        b.vias.append(Via(v["x"], v["y"], v["dia"], v["drill"], v["net"]))
    return b


# --------------------------------------------------------------------------
# Gerber (RS-274X) / Excellon / BOM / 网表
# --------------------------------------------------------------------------
def _g(v: float) -> int:
    return int(round(v * 1e6))


class _Apertures:
    def __init__(self):
        self.defs: List[str] = []
        self.map: Dict[Tuple[str, Any], int] = {}
        self.n = 10

    def get(self, shape: str, a: float, b: float = 0.0) -> int:
        key = (shape, round(a, 4), round(b, 4))
        if key in self.map:
            return self.map[key]
        code = self.n
        self.n += 1
        if shape == "C":
            self.defs.append(f"%ADD{code}C,{a:.6f}*%")
        elif shape == "R":
            self.defs.append(f"%ADD{code}R,{a:.6f}X{b:.6f}*%")
        elif shape == "O":
            self.defs.append(f"%ADD{code}O,{a:.6f}X{b:.6f}*%")
        self.map[key] = code
        return code


def to_gerber(board: Board) -> Dict[str, str]:
    """导出 Gerber，返回 {文件名: 内容}。"""
    files: Dict[str, str] = {}
    base = board.name
    header = ["G04 PCBMakingTool 1.0 - Gerber RS-274X*", "%FSLAX46Y46*%", "%MOMM*%", "%LPD*%",
              "G01*"]

    layer_map = {"F.Cu": "gtl", "B.Cu": "gbl", "F.SilkS": "gto", "B.SilkS": "gbs",
                 "Edge.Cuts": "gm1"}

    for layer, ext in layer_map.items():
        ap = _Apertures()
        body: List[str] = []
        cur = None

        def use(code):
            nonlocal cur
            if cur != code:
                body.append(f"D{code}*")
                cur = code

        if layer in COPPER_LAYERS:
            for p in board.pours:                  # 铺铜：条带 → Gerber region
                if p.layer != layer:
                    continue
                for s in p.strips:
                    body.append("G36*")
                    body.append(f"X{_g(s[0])}Y{_g(s[1])}D02*")
                    body.append(f"X{_g(s[2])}Y{_g(s[1])}D01*")
                    body.append(f"X{_g(s[2])}Y{_g(s[3])}D01*")
                    body.append(f"X{_g(s[0])}Y{_g(s[3])}D01*")
                    body.append("G37*")
            for td in board.teardrops:             # 泪滴：多边形 region
                if td.layer != layer:
                    continue
                body.append("G36*")
                body.append(f"X{_g(td.points[0][0])}Y{_g(td.points[0][1])}D02*")
                for px, py in td.points[1:] + td.points[:1]:
                    body.append(f"X{_g(px)}Y{_g(py)}D01*")
                body.append("G37*")
            for t in board.tracks:
                if t.layer != layer:
                    continue
                use(ap.get("C", t.width))
                body.append(f"X{_g(t.start[0])}Y{_g(t.start[1])}D02*")
                body.append(f"X{_g(t.end[0])}Y{_g(t.end[1])}D01*")
            for c in board.components.values():
                for p in c.pads:
                    if p.layer != layer:
                        continue
                    if p.shape == "circle" or abs(p.w - p.h) < 1e-9:
                        use(ap.get("C", max(p.w, p.h)))
                    elif p.shape == "oval":
                        use(ap.get("O", p.w, p.h))
                    else:
                        use(ap.get("R", p.w, p.h))
                    body.append(f"X{_g(p.x)}Y{_g(p.y)}D03*")
            for v in board.vias:
                use(ap.get("C", v.dia))
                body.append(f"X{_g(v.x)}Y{_g(v.y)}D03*")
        elif layer in ("F.SilkS", "B.SilkS"):
            use(ap.get("C", 0.12))
            for c in board.components.values():
                if c.layer != ("F.Cu" if layer == "F.SilkS" else "B.Cu"):
                    continue
                info = FOOTPRINTS.get(c.footprint, dict(body=(4, 4)))
                bw, bh = info["body"]
                corners = [(-bw / 2, -bh / 2), (bw / 2, -bh / 2), (bw / 2, bh / 2), (-bw / 2, bh / 2)]
                pts = []
                for (lx, ly) in corners:
                    rx, ry = rotate_pt(lx, ly, c.rotation)
                    pts.append((c.x + rx, c.y + ry))
                pts.append(pts[0])
                body.append(f"X{_g(pts[0][0])}Y{_g(pts[0][1])}D02*")
                for p in pts[1:]:
                    body.append(f"X{_g(p[0])}Y{_g(p[1])}D01*")
        else:  # Edge.Cuts
            use(ap.get("C", 0.1))
            poly = board.outline_polygon()
            pts = poly + poly[:1]
            body.append(f"X{_g(pts[0][0])}Y{_g(pts[0][1])}D02*")
            for p in pts[1:]:
                body.append(f"X{_g(p[0])}Y{_g(p[1])}D01*")

        files[f"{base}-{ext}.gbr"] = "\n".join(header + ap.defs + body + ["M02*"]) + "\n"
    return files


def to_excellon(board: Board) -> str:
    holes: Dict[float, List[Tuple[float, float]]] = {}
    for c in board.components.values():
        for p in c.pads:
            if p.drill:
                holes.setdefault(round(p.drill, 3), []).append((p.x, p.y))
    for v in board.vias:
        holes.setdefault(round(v.drill, 3), []).append((v.x, v.y))
    L = ["M48", ";PCBMakingTool 1.0 - Excellon drill", "METRIC,TZ", "FMAT,2"]
    tools = {}
    for i, d in enumerate(sorted(holes), start=1):
        tools[d] = i
        L.append(f"T{i}C{d:.3f}")
    L.append("%")
    L.append("G90")
    L.append("G05")
    for d in sorted(holes):
        L.append(f"T{tools[d]}")
        for (x, y) in holes[d]:
            L.append(f"X{x:.3f}Y{y:.3f}")
    L.append("T0")
    L.append("M30")
    return "\n".join(L) + "\n"


def to_bom_csv(board: Board) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["位号", "值", "封装", "层", "数量"])
    groups: Dict[Tuple[str, str], List[str]] = {}
    for c in board.components.values():
        groups.setdefault((c.value, c.footprint), []).append(c.ref)
    for (value, fp), refs in sorted(groups.items(), key=lambda kv: kv[1][0]):
        layers = {board.components[r].layer for r in refs}
        w.writerow([",".join(sorted(refs)), value, fp, "/".join(sorted(layers)), len(refs)])
    return buf.getvalue()


def to_netlist(board: Board) -> Dict[str, Any]:
    nets = board.nets()
    return dict(
        board=board.name,
        nets={n: [f"{p.ref}.{p.number}" for p in pads] for n, pads in sorted(nets.items())},
        unconnected=[f"{c.ref}.{p.number}" for c in board.components.values()
                     for p in c.pads if not p.net],
    )


def to_pick_place_csv(board: Board) -> str:
    """SMT 坐标文件（嘉立创贴片格式）：ID,Ref,Val,Package,Pos X,Pos Y,Rot,Side。

    背面元件坐标需要镜像，旋转角换算为 (180 - rot) % 360。
    """
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ID", "Ref", "Val", "Package", "Pos X", "Pos Y", "Rot", "Side"])
    for i, c in enumerate(sorted(board.components.values(), key=lambda x: x.ref), start=1):
        side = "top" if c.layer == "F.Cu" else "bottom"
        rot = c.rotation % 360
        if side == "bottom":
            rot = (180.0 - rot) % 360
        w.writerow([i, c.ref, c.value or c.footprint, c.footprint,
                    f"{c.x:.3f}", f"{c.y:.3f}", f"{rot:.0f}", side])
    return buf.getvalue()


def export_all(board: Board, outdir: str) -> Dict[str, str]:
    """一次性导出全部产物，返回 {逻辑名: 路径}。"""
    os.makedirs(outdir, exist_ok=True)
    written: Dict[str, str] = {}
    p = os.path.join(outdir, f"{board.name}.json")
    board.save(p)
    written["json"] = p
    p = os.path.join(outdir, f"{board.name}.kicad_pcb")
    with open(p, "w", encoding="utf-8") as f:
        f.write(to_kicad_pcb(board))
    written["kicad_pcb"] = p
    for fname, content in to_gerber(board).items():
        p = os.path.join(outdir, fname)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)
        written[f"gerber:{fname}"] = p
    p = os.path.join(outdir, f"{board.name}.drl")
    with open(p, "w", encoding="utf-8") as f:
        f.write(to_excellon(board))
    written["drill"] = p
    p = os.path.join(outdir, f"{board.name}-BOM.csv")
    with open(p, "w", encoding="utf-8-sig") as f:
        f.write(to_bom_csv(board))
    written["bom"] = p
    p = os.path.join(outdir, f"{board.name}-netlist.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(to_netlist(board), f, ensure_ascii=False, indent=2)
    written["netlist"] = p
    p = os.path.join(outdir, f"{board.name}-coords.csv")
    with open(p, "w", encoding="utf-8-sig") as f:
        f.write(to_pick_place_csv(board))
    written["pick_place"] = p
    p = os.path.join(outdir, f"{board.name}.svg")
    with open(p, "w", encoding="utf-8") as f:
        f.write(render_svg(board, 12))
    written["svg"] = p
    p = os.path.join(outdir, f"{board.name}.html")
    with open(p, "w", encoding="utf-8") as f:
        f.write(render_html(board, 12))
    written["html"] = p
    return written


# --------------------------------------------------------------------------
# 制板导出闸门 + 打包（对标 dsh-kicad export_fab / dsh-ecad 交付自检）
# --------------------------------------------------------------------------
def fab_gate(board: Board, parity: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """制板导出闸门：DRC 有错、网络未连通、DFM 超下限、一致性问题时拒绝导出。

    parity 是项目一致性对比（projmod.compare）的结果；有 Blocker 就返回 ok=False。
    「由工具判定，不由模型自判」——闸门结论以几何/连通性计算为准。
    """
    drc = board.drc()
    dfm = board.dfm_report()
    blockers: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    for e in drc["errors"]:
        blockers.append(dict(kind="drc", ref=e.get("ref", ""), message=e["message"]))
    unrouted = [c for c in drc["connectivity"] if not c["connected"]]
    for c in unrouted:
        blockers.append(dict(kind="unrouted", ref=c["net"], message=c["message"]))
    for f in dfm["issues"]:
        blockers.append(dict(kind="dfm", ref=f["item"],
                             message=f"{f['item']} 实际 {f['actual']}mm < 工艺要求 {f['limit']}mm"))
    no_net = [f"{c.ref}.{p.number}" for c in board.components.values() for p in c.pads if not p.net]
    if no_net:
        warnings.append(dict(kind="no_net", message=f"{len(no_net)} 个焊盘没挂网络："
                             + "、".join(no_net[:8]) + ("…" if len(no_net) > 8 else "")))
    if parity is not None and not parity.get("ok", True):
        blockers.append(dict(kind="parity", message="原理图与 PCB 一致性对比未通过（项目模式请先跑 pcb_project_compare）"))
    return dict(ok=not blockers, blockers=blockers, warnings=warnings,
                unrouted=[c["net"] for c in unrouted],
                drc_summary=drc["summary"], dfm_pass=dfm["pass_factory"],
                summary=(f"闸门通过（{len(warnings)} 条提示）" if not blockers
                         else f"闸门拦截：{len(blockers)} 项不合格（DRC {len(drc['errors'])} 错误 / "
                              f"{len(unrouted)} 网络未连通 / DFM {'未过' if not dfm['pass_factory'] else '通过'}）"))


def export_fab(board: Board, outdir: str, force: bool = False,
               preset: Optional[str] = None,
               parity: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """导出可交付的制造包：先过闸门，再导出全套文件，写 manifest（含 sha256），打 zip。

    preset 可选工艺档位（jlc_standard / jlc_tight / jlc_2oz / prototype），导出前自动套用。
    force=True 跳过闸门（结果和 manifest 会注明 forced=True）。
    """
    if preset:
        board.apply_profile(preset)
    gate = fab_gate(board, parity=parity)
    if not gate["ok"] and not force:
        return dict(ok=False, gated=True, gate=gate,
                    error=("制板闸门拦截（不写任何文件）：" + "；".join(
                        b["message"][:60] for b in gate["blockers"][:4])
                        + f" 等 {len(gate['blockers'])} 项。修复后重试，或 force=true 强制导出"))
    files = export_all(board, outdir)
    manifest = dict(
        board=board.name,
        process=board.process,
        size_mm=[board.width, board.height],
        layers=2,
        stats=board.stats(),
        gate=gate,
        forced=bool(force),
        created=datetime.now().isoformat(timespec="seconds"),
        files={},
    )
    for key, path in sorted(files.items()):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        manifest["files"][os.path.basename(path)] = dict(
            role=key, sha256=h.hexdigest(),
            bytes=os.path.getsize(path))
    mpath = os.path.join(outdir, "manifest.json")
    with open(mpath, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    zpath = os.path.join(outdir, f"{board.name}-fab.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for fn in sorted(os.listdir(outdir)):
            if fn.endswith(".zip"):
                continue
            z.write(os.path.join(outdir, fn), arcname=fn)
    return dict(ok=True, gated=False, out_dir=outdir, zip=zpath, manifest=manifest,
                file_count=len(manifest["files"]) + 1,
                message=("已导出制造包：" + zpath + (f"（{len(manifest['files'])} 个文件，manifest 含 sha256）"))
                + ("【注意：闸门未通过，force 导出，不可直接下单】" if force else ""))


