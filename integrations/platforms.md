# 各平台接入指北

三种接入方式，按你手上的工具选一种即可。

## 推荐工作流：先原理图，再 PCB

```
pcb_project_new           建项目（原理图 + PCB）
  → pcb_sch_list_symbols  查符号
  → pcb_sch_place         放元件（带封装）
  → pcb_sch_wire / pcb_sch_power / pcb_sch_label   连线
  → pcb_sch_erc           电气规则检查（必须 0 错误）
  → pcb_project_forward   前向标注：原理图 → PCB（自动补元件、刷网络）
  → pcb_autoroute         自动布线
  → pcb_run_drc           工艺规则检查
  → pcb_project_compare   原理图与 PCB 一致性（必须一致）
  → pcb_export            导出 Gerber / 钻孔 / BOM / KiCad
```

这条链路的意义：**网络由原理图定义，PCB 不允许自己"发明"连接**。改完原理图重新 `pcb_project_forward` 即可同步。

---

## 一、MCP（Trae / Claude / Cursor / Cline / Continue）

MCP = Model Context Protocol，AI IDE 通过它直接调用本地工具。**这是体验最好的一种**，因为不需要公网、不需要端口、不需要鉴权。

### 1. 找到配置文件

| 客户端 | 配置文件位置 |
|---|---|
| **Trae** | 设置 → MCP → 添加 → 手动配置（或 `~/.trae/mcp.json`） |
| **Claude Desktop** | macOS `~/Library/Application Support/Claude/claude_desktop_config.json`<br>Windows `%APPDATA%\Claude\claude_desktop_config.json` |
| **Claude Code** | 项目根目录 `.mcp.json` |
| **Cursor** | `~/.cursor/mcp.json` |
| **Cline / Continue** | 各自的 MCP Servers 设置里粘贴同一段 JSON |

### 2. 粘贴配置

```json
{
  "mcpServers": {
    "pcbmt": {
      "command": "python3",
      "args": ["/绝对路径/pcb-making-tool/mcp_server.py"],
      "env": { "PCBMT_HOME": "/你想存板子的目录/.pcbmt" }
    }
  }
}
```

Windows 注意：
- `command` 写 `python`（或 `python.exe` 的完整路径）
- `args` 里的路径分隔符要用双反斜杠：`"C:\\tools\\pcb-making-tool\\mcp_server.py"`

### 3. 验证

重启客户端后，工具列表里应出现 50 个以 `pcb_` 开头的工具。也可以手动验证服务本身：

```bash
printf '%s\n' \
'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"0"}}}' \
'{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
| python3 mcp_server.py | head -c 400
```

### 4. 建议在客户端「自定义指令」里加一段

```
你是 PCB 设计助手 PCBMakingTool。收到硬件需求后按顺序调用：
pcb_create_board → pcb_list_footprints → pcb_place_component → pcb_autoroute
→ pcb_run_drc → pcb_render → pcb_export。
坐标单位毫米、原点左上、Y 向下。DRC 有错误时先调整元件位置再重试，不要直接交付。
```

---

## 二、OpenAPI（Coze / Dify / DSH / 其他 Agent 平台）

适用于「云端 Bot 平台」，它们通过 HTTP 调你的服务。

### 第 1 步：起服务

```bash
python3 http_server.py --port 8848
```

### 第 2 步：自检

```bash
curl -s http://127.0.0.1:8848/health
# {"ok": true, "service": "pcbmt", "version": "1.0.0", "tools": 38, ...}

curl -s http://127.0.0.1:8848/openapi.json | python3 -m json.tool | head -20
```

### 第 3 步：暴露到公网

云端平台**必须**能访问到你的服务。三选一：

```bash
# Cloudflare Tunnel（免费、HTTPS、无需注册）
cloudflared tunnel --url http://localhost:8848
# 输出形如 https://random-words.trycloudflare.com

# ngrok
ngrok http 8848

# cpolar（国内速度较好）
cpolar http 8848
```

自建服务器的话，直接用 `http://你的公网IP:8848` 也行（记得开防火墙/安全组）。

### 第 4 步：导入插件

**Coze（扣子）**
1. 工作空间 → 资源库 → 插件 → **创建插件**
2. 插件工具创建方式选 **基于已有服务创建**
3. URL 填 `https://你的地址/openapi.json`
4. 确认后会列出 50 个工具，全选导入
5. 在 Bot 里「添加插件」→ 选刚建的插件

**Dify**
1. 工具 → 自定义 → **创建自定义工具**
2. Schema 来源选 **导入 URL**，填 `https://你的地址/openapi.json`
3. 保存后即可在 Agent / Workflow 里以「工具节点」调用

**DSH（DeepSeek Harness）原生插件（推荐）**

v2.3 起本仓库根就是一个 dsh bundle（`dsh.bundle` + `cordis.patch.yml` + `index.mjs`），三种装法任选：

```bash
# ① GitHub 仓库地址（最简单；插件管理器的输入框里填完整 URL，不是 github: 前缀）
dsh plugin --profile web add https://github.com/HBrOcean/pcb-making-tool

# ② 本地目录（git clone 后）
git clone https://github.com/HBrOcean/pcb-making-tool && cd pcb-making-tool
dsh plugin --profile web add "$PWD"

# ③ 指定版本（#tag 或 #commit）
dsh plugin --profile web add https://github.com/HBrOcean/pcb-making-tool#v2.3.0
```

也可以在 Web UI 里：**Plugins → Add plugin**，输入同样的仓库地址或本地绝对路径。

**从插件市场安装（可搜索）**

本仓库自带一个 dsh 插件索引（`market/index.json`），加一次索引源就能在市场里搜索安装：

1. Web UI：**Plugins → Experimental plugins → More → Custom plugin markets**（自定义插件索引）打开
2. **Discover（发现）→ Add index source（添加索引源）**，填：
   `https://raw.githubusercontent.com/HBrOcean/pcb-making-tool/main/market/index.json`
3. 搜索 `pcb`、`PCB`、`电路板`、`schematic`、`电子设计`，**Install → Enable** 即可

索引的发布由仓库维护：每次发新版后更新 `market/index.json` 里的 `versions`（钉住该版本 commit），
并用官方校验器自查（需要 Node 22+）：

```bash
npm i @deepseek-ai/dsh-plugin-market-index
node market/validate.mjs node_modules/@deepseek-ai/dsh-plugin-market-index
```

市场条目安装的就是 bundle 本体（`git+https://github.com/HBrOcean/pcb-making-tool.git#<commit>`），
与上面①的 URL 安装等价。

注意：
- 输入 `github:用户/仓库` 会报「not a package name the registry accepts」——要用完整的 https URL
- 插件起 Python 子进程跑工具，机器上要有 Python 3.9+（`PCBMT_PYTHON` 环境变量可指定解释器）
- 数据落在 `~/.pcbmt`，跨会话持久（pcb_open_board / pcb_list_boards 可找回）

**DSH OpenAPI 方式（备选）**
- 若不想装插件：跑 `python3 http_server.py --port 8848` 后按下面的 OpenAPI 导入方式接入
- 其他平台：若支持「导入 OpenAPI」：填同一个 URL
- 若只支持「自定义 HTTP 工具」：按单接口方式配置，例如
  - 方法 `POST`，URL `https://你的地址/api/pcb_create_board`
  - Body（JSON）：`{"board_id":"main","width_mm":50,"height_mm":40}`
  - 返回值就是工具结果 JSON

### 第 5 步：单接口调试

```bash
# 建板
curl -s -X POST http://127.0.0.1:8848/api/pcb_create_board \
  -H 'Content-Type: application/json' \
  -d '{"board_id":"demo1","name":"blink","width_mm":30,"height_mm":20}'

# 放元件
curl -s -X POST http://127.0.0.1:8848/api/pcb_place_component \
  -H 'Content-Type: application/json' \
  -d '{"board_id":"demo1","footprint":"SOT-23-5","ref":"U1","x_mm":15,"y_mm":10,
       "nets":{"1":"GND","3":"OUT","5":"VCC"}}'

# 自动布线 + DRC
curl -s -X POST http://127.0.0.1:8848/api/pcb_autoroute \
  -H 'Content-Type: application/json' -d '{"board_id":"demo1"}'

# 看板子概况（GET 也行，方便浏览器直接点）
curl -s "http://127.0.0.1:8848/api/pcb_summary?board_id=demo1"

# 直接看预览图
open "http://127.0.0.1:8848/render?board_id=demo1&scale=14"
```

> 通用调用口：`POST /api/invoke`，body `{"name":"pcb_run_drc","arguments":{"board_id":"demo1"}}`
> 适合不方便为每个工具单独建节点的平台。

---

## 三、网页编辑器（零依赖）

直接用浏览器打开 `web/editor.html`。也可以放到任何静态托管（GitHub Pages / Vercel / 对象存储），因为它是单文件、无外部请求。

快捷键：

| 键 | 作用 |
|---|---|
| `R` | 旋转选中元件 / 旋转放置预览 |
| `Delete` | 删除选中元件 |
| `Esc` | 取消走线 / 退出放置模式 |
| 滚轮 | 缩放 |
| 中键拖动 | 平移 |

---

## 常见问题

**Q：Coze 导入报「无法解析 OpenAPI」？**
A：确认 `openapi.json` 里的 `servers[0].url` 是平台能访问的公网地址。服务端会自动用请求里的 `Host` 头生成，但通过内网穿透时应带 `X-Forwarded-Proto`；如果地址不对，手动改 `build_openapi()` 里的 `servers` 再重启。

**Q：MCP 连上了但工具调用报错？**
A：先单独跑 `python3 mcp_server.py`，把 `{"jsonrpc":"2.0","id":2,"method":"tools/list"}` 喂进去看是否有输出；错误信息都在 stderr，不会污染协议。常见原因是 `PCBMT_HOME` 目录不可写。

**Q：能不能多人/多板并行？**
A：可以。每个 `board_id` 独立成一个 JSON 文件，HTTP 服务是 `ThreadingHTTPServer`，注意同一块板同时被两边改会互相覆盖（没有加锁，按 board_id 分工即可）。
