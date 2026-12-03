/**
 * pcb-making-tool · DeepSeek Harness (dsh) 插件入口
 *
 * 把 Python 内核的 50 个 pcb_* 工具注册进 dsh：
 *   - 工具清单在 dsh-tools.json（由 build_dsh.py 从 toolapi.py 生成，随仓库提交）
 *   - 每次 execute 起一个 Python 子进程跑 dsh_bridge.py（stdin 传 JSON args，stdout 回 JSON）
 *   - 结果是 JSON dict，render 成模型可读文本
 *
 * dsh 会把 @deepseek-ai/* 的导入映射到运行中的安装，无需依赖项。
 */
import { execFile } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineTool } from '@deepseek-ai/dsh-tools'

const HERE = dirname(fileURLToPath(import.meta.url))
const SPECS = JSON.parse(readFileSync(join(HERE, 'dsh-tools.json'), 'utf8'))
const PY = process.env.PCBMT_PYTHON || 'python3'

function runTool(name, args, signal) {
  return new Promise((resolve, reject) => {
    const child = execFile(
      PY,
      [join(HERE, 'dsh_bridge.py'), name],
      { maxBuffer: 64 * 1024 * 1024, windowsHide: true, timeout: 180000 },
      (err, stdout) => {
        let parsed = null
        try {
          parsed = JSON.parse(stdout.toString())
        } catch {
          if (err) return reject(new Error(`bridge 进程失败：${err.message}`))
          return reject(new Error(`bridge 输出不是 JSON：${stdout.toString().slice(0, 300)}`))
        }
        if (parsed && typeof parsed === 'object' && parsed.__error) {
          return reject(new Error(String(parsed.__error)))
        }
        resolve(parsed)
      },
    )
    child.stdin?.on('error', () => {})
    child.stdin?.end(JSON.stringify(args ?? {}))
    if (signal) {
      if (signal.aborted) child.kill()
      else signal.addEventListener('abort', () => child.kill(), { once: true })
    }
  })
}

// JSON Schema 属性 → dsh 参数 DSL（宽松校验：类型/必填/描述/枚举，嵌套全放开）
function paramSpec(s, required) {
  const spec = { type: s.type === 'integer' ? 'number' : s.type || 'string' }
  if (required) spec.required = true
  if (s.description) spec.description = s.description
  if (s.enum) spec.enum = s.enum
  if (s.type === 'array') {
    const it = s.items || {}
    spec.items = it.type === 'object'
      ? { type: 'object', additionalProperties: true }
      : { type: it.type === 'integer' ? 'number' : it.type || 'string' }
  }
  if (s.type === 'object') spec.additionalProperties = true
  return spec
}

export const name = 'pcb-making-tool'
export const inject = ['tools']

export function apply(ctx) {
  for (const spec of SPECS) {
    const required = new Set(spec.required || [])
    const parameters = {}
    for (const [key, s] of Object.entries(spec.properties || {})) {
      parameters[key] = paramSpec(s, required.has(key))
    }
    ctx.tools.register(defineTool({
      name: spec.name,
      description: spec.description,
      parameters,
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
      },
      async execute(args, exec) {
        return await runTool(spec.name, args, exec?.signal)
      },
    }))
  }
}
