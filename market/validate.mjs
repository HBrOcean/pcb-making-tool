#!/usr/bin/env node
/**
 * 校验 market/index.json（用官方 @deepseek-ai/dsh-plugin-market-index 的规则集）。
 *
 * 用法（先在任意目录装好官方校验包）：
 *   npm i @deepseek-ai/dsh-plugin-market-index
 *   node market/validate.mjs /path/to/node_modules/@deepseek-ai/dsh-plugin-market-index
 *
 * 不带参数时，若本目录有 node_modules 则自动探测。
 */
import { existsSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'

const HERE = dirname(fileURLToPath(import.meta.url))
const INDEX_URL = 'https://raw.githubusercontent.com/HBrOcean/pcb-making-tool/main/market/index.json'

const argPath = process.argv[2]
const candidates = [
  argPath,
  join(HERE, 'node_modules', '@deepseek-ai', 'dsh-plugin-market-index'),
].filter(Boolean)

let pkgDir = candidates.find((p) => existsSync(p))
if (!pkgDir) {
  console.error('找不到 @deepseek-ai/dsh-plugin-market-index。先执行：\n'
    + '  npm i @deepseek-ai/dsh-plugin-market-index\n'
    + '  node market/validate.mjs <该包路径>')
  process.exit(2)
}

const require = createRequire(import.meta.url)
const { parseMarketIndex, marketInstallTarget, MarketIndexError } = require(
  existsSync(join(pkgDir, 'package.json')) ? pkgDir : join(pkgDir, '..'))

const idx = JSON.parse(readFileSync(join(HERE, 'index.json'), 'utf8'))
try {
  const parsed = parseMarketIndex(idx, INDEX_URL)
  console.log(`索引合法 ✓  插件 ${parsed.plugins.length} 个：`
    + parsed.plugins.map((p) => `${p.name} v${p.versions[0].version}`).join('、'))
  for (const p of parsed.plugins) {
    const latest = p.versions[0]
    const { spec } = marketInstallTarget(p.name, latest)
    console.log(`  安装命令：dsh plugin --profile web add "${spec}"`)
    console.log(`  图标：${p.icon}`)
  }
} catch (e) {
  if (e instanceof MarketIndexError) {
    console.error(`索引不合法 ✗  ${e.path}：${e.reason}`)
    process.exit(1)
  }
  throw e
}
