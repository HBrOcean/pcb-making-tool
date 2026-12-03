# PCB Making Tool · 原理图 + PCB 一体设计

> 一套零依赖（纯 Python 标准库）的 PCB 设计内核，四层壳：**网页编辑器 / MCP / OpenAPI / 命令行**。
> 原理图与 PCB 通过**网表双向联动**（带嘉立创EDA式「变更清单确认」），支持**铺铜 / 泪滴**，
> DRC 按**嘉立创工艺档位**分级判定，几何用**旋转矩形精确求距**，下单前出 **DFM 报告 + SMT 坐标文件**。
>
> v2.2 对标 dsh-kicad / dsh-ecad / dsh-eda-mcp 等 AI-EDA 项目，新增：
> **自动布局**（连接器贴边、去耦贴电源脚）、**布局/布线体检**（重叠/直角/自交/碎片）、
> **EMC 检查**（IPC-2221 载流线宽、串扰、差分对）、**设计断言**（LED 电流/上拉/去耦容量，无法验证≠通过）、
> **制板闸门**（DRC 错误/未布通拒绝导出，manifest 含 sha256 + zip）。

[![npm](https://img.shields.io/badge/npm-pcb--making--tool-cb3837)](https://www.npmjs.com/package/pcb-making-tool)
[![python](https://img.shields.io/badge/python-3.9%2B-3776ab)](https://www.python.org/)
[![license](https://img.shields.io/badge/license-MIT-green)](./LICENSE)

---

## 安装

```bash
npm i -g pcb-making-tool     # 全局安装，命令为 pcbmt
npx pcb-making-tool demo     # 或者不装直接跑
```

```bash
pcbmt web                     # PCB 编辑器
pcbmt sch                     # 原理图编辑器
pcbmt project --out ./out     # 端到端演示：原理图 → 网表 → PCB → 布线 → DRC → 导出
pcbmt serve --port 8848       # OpenAPI 服务（Coze / Dify / DSH）
pcbmt mcp                     # MCP 服务（Trae / Claude / Cursor）
```

源码方式：`git clone https://github.com/HBrOcean/pcb-making-tool.git`，然后 `python3 tests/selftest.py`。

> npm 包是薄包装，真正干活的是 Python 内核，所以本机需要 **Python 3.9+**（无第三方依赖）。

---

## 一、原理图 + 网表联动（v2.0 核心）

这是和「只能画 PCB」的本质区别：**原理图是逻辑真相，PCB 是物理实现，两者通过网表强制同步**。

```
   画原理图  ──►  网表（网络 → 引脚）  ──►  前向标注  ──►  PCB 自动补元件 + 刷网络
      ▲                                                      │
      └──────── 反向标注（位号变更回写） ◄─────────────────────┘
```

### 1. 符号库（43 种）

| 类别 | 符号 |
|---|---|
| 无源 | `R` `C` `CP`(极性) `L` `FUSE` |
| 二极管 | `D` `LED` `D_ZENER` `D_SCHOTTKY` |
| 三极管/MOS | `Q_NPN` `Q_PNP` `Q_NMOS` `Q_PMOS` |
| 模拟 | `OPAMP`（8 引脚带电源） |
| 逻辑 | `AND2` `OR2` `NOT` `NAND2` `XOR2` |
| 电源 | `VCC` `GND`（网络名即电源名，自动全局连接） |
| 连接器 | `CONN_2` … `CONN_10` |
| 通用 IC | `IC_6` `IC_8` `IC_14` `IC_16` `IC_20` `IC_24` `IC_28` |
| 其他 | `XTAL` `XTAL4` `SW_PUSH` `SW_SPDT` `BUZZER` `REG3` `TESTPOINT` `MOUNT_HOLE` |

### 2. 连通性求解（不是"看着连上了"）

- 导线端点重合 / T 型接入 → 连通
- 两线交叉但**没有结点** → 不连通（符合 EDA 惯例，避免误连）
- 标签、电源符号落在导线上 → 归属该网络
- 网络命名优先级：**电源符号名 > 全局标签 > 局部标签 > 自动编号 N$1**
- 电源与全局标签**跨页合并**（多页原理图天然支持）

### 3. ERC 电气规则检查

| 检查 | 级别 |
|---|---|
| 位号重复 | error |
| 电源引脚未接电源 / 单独成网 | error |
| 同一网络接了不同电源（GND 和 VCC 短路） | error |
| 输出引脚冲突（两个 OUT 接同一网） | error |
| 悬空引脚 | warning |
| 单端网络（只有 1 个引脚） | warning |
| 元件缺封装（会导致 PCB 缺件） | warning |
| 近似网络名（`GND` vs `gnd`） | warning |

实测：给一个运放不接电源，ERC 直接报 `电源引脚 U1.8(V+) 单独成网` —— 这是真实项目里最常见的翻车点。

### 4. 双向同步（带「变更清单确认」，对标嘉立创EDA「更新/转换原理图到PCB」）

**前向标注**（原理图 → PCB）：自动补上缺失元件（按封装在板内找空位摆放）、把网络刷到焊盘。

- `dry_run=true`：**只算不改**，返回结构化变更清单（每条带 `id / kind / label`：新增元件、换封装、网络更新）——就像嘉立创EDA里那个「确认导入信息」弹窗
- `apply_ids=["c1","c3"]`：勾选要应用的变更，选择性落地；一次导入多个新元件时自动错开摆放位置
- **反向标注**（PCB → 原理图）：PCB 上改了位号 `R1→R10`，原理图和引脚映射一起改
- **批量重编号** `pcb_sch_annotate`：按位置（先上后下、自左向右）重排位号，同步引脚映射
- **一致性对比**：缺元件 / 多元件 / 网络不符 / 焊盘缺失 / 封装不符，逐项列出

```bash
pcbmt project --out ./out
```

```
1) 原理图
   ERC 通过（0 条提示，3 个网络）
   GND      -> D1.2
   VCC      -> R1.1
   VOUT     -> D1.1, R1.2
2) 前向标注 → PCB
   前向标注完成：新增 2 个元件，更新 0 个元件的网络
   元件：R1(R_0805), D1(LED_0805)
3) 自动布线 + DRC
   已为 1/1 个网络布线：12 段走线
   DRC 通过（0 条提示）· 工艺档位：嘉立创 1oz 双面常规（5/5mil）
4) 一致性对比
   原理图与 PCB 完全一致
5) 导出
   project.json（原理图+PCB 一体）/ schematic.svg / netlist.net / pcb/ 下 12 个制造文件
```

### 5. 导出

- **KiCad 网表 `.net`**（`(export ...)` 格式，KiCad 可直接导入做 PCB）
- **SPICE 网表**（只含基础器件，可做仿真前置）
- **原理图 SVG**（带图框、符号、导线、标签，可直接嵌文档）

---

## 二、PCB 侧：工艺与精度

### 工艺档位（参数取自嘉立创公开工艺能力）

| 档位 | 线宽/线距 | 过孔 | 环宽 |
|---|---|---|---|
| `jlc_standard`（默认） | 0.127mm（5/5mil） | 0.3/0.6 | ≥0.13 |
| `jlc_tight` | 0.1mm（4/4mil） | 0.3/0.5 | ≥0.10 |
| `jlc_2oz` | 0.16mm（6.5mil） | 0.3/0.7 | ≥0.18 |
| `prototype` | 0.2mm | 0.4/0.8 | ≥0.20 |

### DRC（13 类）

线宽 · 间距/短路 · 环宽 · 孔径 · 孔到孔 0.254mm · 阻焊桥 0.1mm · 铜到板边 0.3mm · 丝印字高 · 元件越界 · 网络连通性 · **铺铜短路/间距** · **铺铜到板边**

铺铜是按 clearance 生成后**再进 DRC 复核**的——铺完铜又画了线、挪了元件，都能被抓出来。

### 铺铜与泪滴（v2.1 新增）

| 能力 | 行为 |
|---|---|
| 铺铜 `pcb_add_pour` | 指定层/网络/区域，自动避让不同网络的铜（含未连接的空焊盘）与板框边；与网络不连通的**孤岛自动移除**；区域内没有该网络直接拒绝（防整片孤岛） |
| 泪滴 `pcb_add_teardrops` | 走线与过孔/焊盘交接处生成三角形补铜，端点接孔与**走线中段穿孔**都能识别；重复调用先清空再重建 |
| 铺铜渲染/制造 | SVG / HTML 分层显示；Gerber 以 G36/G37 region 输出，随 5 层 Gerber 一起导出 |

### 自动布局 + 体检 + EMC + 设计断言 + 制板闸门（v2.2 新增）

学习 [dsh-kicad](https://github.com/LuYanFCP/dsh-kicad)、[dsh-ecad](https://github.com/JingYu-er/dsh-ecad)、
[dsh-eda-mcp](https://github.com/MCviseron/dsh-eda-mcp) 的设计思想（由工具判定、体检前置、无法验证≠通过），零依赖落地：

| 能力 | 工具 | 行为 |
|---|---|---|
| 自动布局 | `pcb_auto_place` | 连接器沿板底边贴边、IC 板中央网格、晶振贴最近 IC、**去耦电容贴其 IC 电源焊盘**（同侧多颗自动错开）、其余小件按共用网络邻居就近，螺旋搜索避让重叠；可选按占位收缩板框 |
| 布局体检 | `pcb_layout_audit` | 元件本体重叠（error）、去耦电容离电源焊盘 >5mm（warning）、连接器没贴边、晶振离 IC 太远 |
| 布线体检 | `pcb_route_audit` | **异网走线交叉 = 短路（error）**、同网自交（info）、直角/≥130° 折返（warning）、单网过孔 >3（warning）、连续短段碎片（info）、每网络走线总长 |
| EMC 检查 | `pcb_emc_check` | 按 **IPC-2221** 校核载流线宽（`currents` 声明各网电流，未声明按 0.5A 估算，2oz 档自动翻倍铜厚）、平行走线串扰（敏感网名单加权）、差分对间距提示、回流路径（铺铜）建议 |
| 综合体检 | `pcb_audit` | DRC+DFM+布局+布线+EMC+连通性一次给全，附**下单前 checklist**（对标 eda_design_audit） |
| 按网络加粗 | `pcb_set_net_widths` | 电源/GND 一键改线宽（前缀匹配 GND/DGND/AGND），低于工艺下限拒绝 |
| 设计断言 | `pcb_check_design` | 把需求写成数值断言由网表+元件值判定：`led_current`（LED 电流=(Vrail−Vf)/R）、`resistance`（上拉/串联电阻范围）、`capacitance`（两网间去耦容量合计）、`same_net`（引脚必须共网）。`save_spec` 存进项目可空参重跑。**依据不足返回 cannot_verify，绝不算通过**（与 dsh-kicad 同一哲学） |
| 制板闸门 | `pcb_fab_export` | DRC 有错 / 网络未连通 / DFM 超工艺下限 /（项目模式）一致性未过 → **拒绝导出并列出原因**；`force=true` 逃生（结果注明）。导出全套文件 + `manifest.json`（每个文件含 sha256）+ 整包 zip |

```bash
# 典型收尾流程：布局 → 布线 → 加粗 → 体检 → 交付
pcb_auto_place → pcb_autoroute → pcb_set_net_widths → pcb_add_pour → pcb_audit → pcb_fab_export
```

### 几何精度

焊盘按**旋转矩形**（含元件旋转角）计算，线段-矩形用 Liang-Barsky 裁剪 + 四角求距：

```
两矩形间距 0.5 → 0.5000    一矩形转 45° → 0.2929（1.5 − 0.5 − 0.5√2）
```

升级后立刻抓出两个之前漏掉的真缺陷：两个过孔重叠 0.4mm、网络类间距实际 0.15 而要求 0.2。

### DFM 报告

```
最小线宽 实际 0.25 要求 0.127 OK    最小环宽 实际 0.2 要求 0.13 OK
最小间距 实际 0.25 要求 0.127 OK    铜到板边 实际 6.15 要求 0.3 OK   → 可投产
```

### 其他能力

- 30 种封装（0603~1206 / SOT-23 / SOIC-8 / DIP-8 / QFP-32 / LQFP-48 / QFN / 排针 / TO-220 / 晶振 / 电解电容 / 蜂鸣器 / 安装孔…）
- 双层 **A\* 迷宫布线**（fanout-first、打孔翻层、过孔与走线用不同安全余量）
- 网络类（电源/地 0.5mm 线宽、0.15mm 间距）
- 导出 KiCad `.kicad_pcb` / Gerber 5 层 / Excellon 钻孔 / BOM / **SMT 坐标文件（嘉立创贴片格式 CSV）** / 网表 / SVG

---

## 三、四种形态

| 形态 | 给谁用 | 入口 |
|---|---|---|
| 🖱 PCB 编辑器 | 人拖拽画板 | `web/editor.html` |
| 📐 原理图编辑器 | 人画电路 + ERC + 网表 | `web/sch_editor.html` |
| 🤖 MCP Server | Trae / Claude / Cursor / Cline | `mcp_server.py` |
| 🧩 DSH 原生插件 | DeepSeek Harness Web/Desktop | 仓库根即 bundle：`dsh plugin add https://github.com/HBrOcean/pcb-making-tool` |
| 🌐 OpenAPI | Coze / Dify / DSH | `http_server.py` |
| ⌨️ CLI | 脚本 / CI | `pcbmt`、`cli.py` |

两个编辑器都是**单文件 HTML**，双击即开，不依赖服务器。
原理图编辑器的「同步到 PCB」按钮会把整张原理图推到 `pcbmt serve`，直接触发前向标注。

### MCP 配置

```json
{
  "mcpServers": {
    "pcb-making-tool": {
      "command": "python3",
      "args": ["/绝对路径/pcb-making-tool/mcp_server.py"],
      "env": { "PCBMT_HOME": "/你的数据目录/.pcbmt" }
    }
  }
}
```

### Coze / Dify / DSH

```bash
pcbmt serve --port 8848
cloudflared tunnel --url http://localhost:8848
```

导入 `https://你的地址/openapi.json`（会识别出 50 个工具）。
详细步骤：[`integrations/platforms.md`](./integrations/platforms.md)

---

## 四、50 个工具

| 原理图 / 项目 | |
|---|---|
| `pcb_project_new` | 新建项目（原理图 + PCB） |
| `pcb_project_open` | 打开项目 |
| `pcb_sch_list_symbols` | 43 个符号 |
| `pcb_sch_place` | 放符号（含封装） |
| `pcb_sch_move` / `pcb_sch_delete` | 移动 / 删除 |
| `pcb_sch_wire` | 画导线 |
| `pcb_sch_label` | 网络标签（局部/全局） |
| `pcb_sch_power` | 电源符号 |
| `pcb_sch_annotate` | 批量重编号（按位置重排位号） |
| `pcb_sch_netlist` | 生成网表（+ KiCad .net） |
| `pcb_sch_erc` | 电气规则检查 |
| `pcb_sch_render` | 渲染 SVG |
| `pcb_sch_import` | 整张导入原理图 |
| `pcb_check_design` | 设计断言（LED 电流/电阻/电容/共网，无法验证≠通过，可存项目重跑） |
| `pcb_project_forward` | 前向标注（支持 dry_run 预览变更清单 + apply_ids 选择性应用） |
| `pcb_project_back` | 反向标注 |
| `pcb_project_compare` | 一致性对比 |
| `pcb_project_stats` | 项目总览 |

| PCB | |
|---|---|
| `pcb_create_board` / `pcb_load_demo` | 建板 / 示例 |
| `pcb_list_footprints` | 30 种封装 |
| `pcb_place_component` / `pcb_move_component` / `pcb_delete_component` | 元件操作 |
| `pcb_auto_place` | 自动布局（连接器贴边/IC 居中/去耦贴电源脚/防重叠） |
| `pcb_set_nets` / `pcb_set_netclass` | 网络 / 网络类 |
| `pcb_route_track` / `pcb_add_via` / `pcb_autoroute` | 布线 |
| `pcb_add_pour` / `pcb_add_teardrops` | 铺铜（孤岛自动移除）/ 泪滴 |
| `pcb_set_net_widths` | 按网络批量改线宽（电源/GND 一键加粗） |
| `pcb_export_pick_place` | SMT 坐标文件（嘉立创贴片 CSV） |
| `pcb_run_drc` / `pcb_dfm_report` | 检查 |
| `pcb_layout_audit` / `pcb_route_audit` / `pcb_emc_check` / `pcb_audit` | 布局 / 布线 / EMC 体检 + 综合体检 |
| `pcb_list_process` / `pcb_set_process` | 工艺档位 |
| `pcb_render` / `pcb_export` | 输出 |
| `pcb_fab_export` | 制板交付包（闸门拦截不合格设计，manifest 含 sha256 + zip） |
| `pcb_import_kicad` | 导入 KiCad 板 |
| `pcb_summary` / `pcb_open_board` / `pcb_list_boards` | 查看 |

失败统一返回 `{"ok": false, "error": "可读原因"}`。

---

## 五、坐标系

- 单位 **毫米**，原点左上，**X 向右、Y 向下**（与 KiCad 一致）
- 原理图网格 **1.27mm（50mil）**，PCB 网格 0.25mm
- 板子/项目存在 `$PCBMT_HOME`（默认 `~/.pcbmt`）

---

## 六、发布

```bat
push.bat                          :: Windows：自测守门 → 提交 → 推 main → 打 tag
push.bat "feat: 原理图" --npm      :: 同时 npm publish
push.bat "feat: 原理图" --force    :: 跳过自测守门（测试环境坏了时用）
```

> push.bat 必须放在 **pcb-making-tool 文件夹根目录**（git 要在仓库根运行），放哪都行，脚本会自动 cd 到自己所在目录。自测失败会把日志打到屏幕上，并给出 `--force` 逃生口。

```bash
./push-termux.sh "feat: 原理图" --npm   # Termux / Linux / macOS
```

- 自测不通过会**拒绝推送**（脚本内置 `tests/selftest.py` 守门）
- 远端仓库可用环境变量覆盖：`set PCBMT_REPO=https://github.com/you/your-repo.git`
- 每次 push/PR 由 `.github/workflows/ci.yml` 跑双平台（Ubuntu/Windows）× 双 Python（3.9/3.12）自测 + npm 打包检查
- 推 `v*` 标签时 `.github/workflows/publish.yml` 自动：跑自测 → 发 npm → 建 GitHub Release

---

## 七、已知限制（诚实版）

1. **只有双层板**，四层及以上未做。
2. **原理图没有层次化子图**（跨页靠全局标签/电源合并，够中小项目用）。
3. **KiCad `.kicad_sch` 未直接导出**（导的是 `.net` 网表，KiCad 可导入）。
4. **自动布线是启发式**：0.4mm pitch BGA 这类极密集板会剩几条要手补，会返回未布通清单。
5. **无 3D 预览、无 push&shove 交互布线**。
6. **铺铜区域是矩形**（真实 EDA 支持任意多边形），避让按栅格 0.25mm 计算，边缘略保守；铺铜不参与自动布线避障。
7. 封装/符号库是内置的（30 / 43），加新项各一行代码。
8. 反向标注只同步位号，不同步「PCB 上手工新增的元件」（会提示但不会自动补进原理图）。
9. **自动布局是启发式**：按「连接器贴边 / IC 居中 / 去耦贴脚 / 邻居均值」分层摆放，能保证无重叠、
   连接器贴边、去耦贴脚，但不如人工布局考虑散热/屏蔽/美观；布局后必须重跑布线。
10. **EMC 检查是基础版**：IPC-2221 载流线宽、平行串扰、差分对提示只覆盖常见场景，
    不做 SI/PI 仿真、回流路径是建议不是求解；电流靠 `currents` 声明，未声明的按 0.5A 估算。
11. **设计断言不是 SPICE**：led_current 用闭合公式 (Vrail−Vf)/R，resistance/capacitance 只看两网间
    直连元件（并联取等效）；需要真实仿真请导出 SPICE 网表喂 ngspice（对标 dsh-kicad 的做法）。
12. **制板闸门拦截的是几何/连通性问题**：不能替你判断器件选型对错；`force` 导出的包不可直接下单。

---

## 文件清单

```
.
├── core.py                  PCB 内核（DRC/DFM/布线/铺铜/布局/体检/EMC/制板闸门）
├── schematic.py             原理图内核（符号库/连通性/网表/ERC/渲染/导出/设计断言）
├── project.py               原理图 ↔ PCB 联动（断言随项目保存）
├── toolapi.py               50 个工具
├── mcp_server.py / http_server.py / cli.py
├── bin/pcbmt.js             npm 启动器
├── build_web.py             注入符号库/封装库 → 两个单文件编辑器
├── web/{template,editor}.html         PCB 编辑器
├── web/{sch_template,sch_editor}.html 原理图编辑器
├── integrations/            各平台接入说明
├── tests/selftest.py
├── push.bat / push-termux.sh
└── .github/workflows/publish.yml
```

MIT © Oceaniat
