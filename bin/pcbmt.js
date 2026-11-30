#!/usr/bin/env node
/**
 * PCBMakingTool CLI 包装器
 * npm 全局安装后可直接用 `pcbmt` 命令；内部转发给 Python 内核。
 * 需要本机有 Python 3.9+。
 */
'use strict';

const { spawnSync } = require('child_process');
const path = require('path');
const fs = require('fs');

const ROOT = path.resolve(__dirname, '..');

function findPython() {
  const cands = process.platform === 'win32'
    ? ['python', 'python3', 'py']
    : ['python3', 'python'];
  for (const c of cands) {
    try {
      const r = spawnSync(c, ['-c', 'import sys;print(sys.version_info[0])'], { encoding: 'utf8' });
      if (r.status === 0 && String(r.stdout || '').trim() === '3') return c;
    } catch (e) { /* try next */ }
  }
  return null;
}

const argv = process.argv.slice(2);
const cmd = (argv[0] || 'help').toLowerCase();
const rest = argv.slice(1);

const HELP = `
PCBMakingTool ${require(path.join(ROOT, 'package.json')).version} — 可编辑 PCB 设计插件

用法:
  pcbmt web                    打开 PCB 编辑器（浏览器）
  pcbmt sch                    打开原理图编辑器
  pcbmt project --out ./out    端到端演示：原理图 → 网表 → PCB → 布线 → 导出
  pcbmt demo   --out ./out     生成示例板：自动布线 + DRC + 导出全部文件
  pcbmt serve  --port 8848     启动 OpenAPI 服务（Coze / Dify / DSH 导入）
  pcbmt mcp                    启动 MCP 服务（Trae / Claude / Cursor 配置用）
  pcbmt drc    board.json      设计规则 + 连通性检查
  pcbmt export board.json      导出 KiCad / Gerber / 钻孔 / BOM / 网表 / SMT 坐标
  pcbmt render board.json      渲染 SVG + HTML 预览
  pcbmt auto   board.json      自动布线（双层 A*）
  pcbmt pour   board.json --net GND --rect 1,1,58,38   铺铜（孤岛自动移除）
  pcbmt teardrops board.json   加泪滴
  pcbmt annotate project.json  原理图批量重编号
  pcbmt list                   列出内置封装库（30 种）
  pcbmt kicad  x.kicad_pcb     把 KiCad 板转成可编辑 JSON

42 个 MCP/OpenAPI 工具（铺铜/泪滴/变更清单/重编号等）见 README。

文档: https://github.com/HBrOcean/pcb-making-tool
`;

if (cmd === 'help' || cmd === '--help' || cmd === '-h' || argv.length === 0) {
  console.log(HELP);
  process.exit(0);
}

if (cmd === 'version' || cmd === '--version' || cmd === '-v') {
  console.log(require(path.join(ROOT, 'package.json')).version);
  process.exit(0);
}

if (cmd === 'sch' || cmd === 'schematic') {
  const p = path.join(ROOT, 'web', 'sch_editor.html');
  if (!fs.existsSync(p)) {
    console.error('找不到 web/sch_editor.html，请先运行: python3 build_web.py');
    process.exit(1);
  }
  console.log(p);
  try {
    if (process.platform === 'darwin') spawnSync('open', [p]);
    else if (process.platform === 'win32') spawnSync('cmd', ['/c', 'start', '', p]);
    else spawnSync('xdg-open', [p]);
  } catch (e) { /* ignore */ }
  process.exit(0);
}

if (cmd === 'web' || cmd === 'editor') {
  const p = path.join(ROOT, 'web', 'editor.html');
  if (!fs.existsSync(p)) {
    console.error('找不到 web/editor.html，请先运行: python3 build_web.py');
    process.exit(1);
  }
  console.log(p);
  try {
    if (process.platform === 'darwin') spawnSync('open', [p]);
    else if (process.platform === 'win32') spawnSync('cmd', ['/c', 'start', '', p]);
    else spawnSync('xdg-open', [p]);
  } catch (e) { /* 打不开就算了，路径已经打出来了 */ }
  process.exit(0);
}

const py = findPython();
if (!py) {
  console.error('PCBMakingTool 需要 Python 3.9+（未找到可用的 python3 / python）。');
  console.error('  macOS:  brew install python3');
  console.error('  Ubuntu: sudo apt install python3');
  console.error('  Windows: https://www.python.org/downloads/  (安装时勾选 Add to PATH)');
  process.exit(1);
}

function run(script, extra) {
  const file = path.join(ROOT, script);
  if (!fs.existsSync(file)) {
    console.error(`找不到 ${script}`);
    process.exit(1);
  }
  const r = spawnSync(py, [file].concat(extra || []), { stdio: 'inherit' });
  process.exit(r.status === null ? 1 : r.status);
}

switch (cmd) {
  case 'serve':
  case 'http':
  case 'api':
    run('http_server.py', rest);
    break;
  case 'mcp':
    run('mcp_server.py', rest);
    break;
  case 'project':
  case 'demo':
  case 'drc':
  case 'export':
  case 'render':
  case 'auto':
  case 'pour':
  case 'teardrops':
  case 'annotate':
  case 'list':
  case 'kicad':
    run('cli.py', [cmd].concat(rest));
    break;
  default:
    console.error(`未知命令: ${cmd}`);
    console.log(HELP);
    process.exit(1);
}
