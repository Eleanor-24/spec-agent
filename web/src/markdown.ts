/**
 * 月报草稿的轻量 Markdown 解析：只处理实际会用到的四种块。
 *
 * 为什么不用 marked 之类的库：报告卡片里是模型输出，直接 v-html 有注入风险；
 * 这里解析成结构化块，由模板逐块渲染，文本走插值，天然转义。
 * 也不做行内语法（加粗/代码）——只把记号去掉，和原来 plainText 的观感一致。
 */

export type MdBlock =
  | { kind: 'heading'; level: number; text: string }
  | { kind: 'list'; items: string[] }
  | { kind: 'table'; header: string[]; rows: string[][] }
  | { kind: 'paragraph'; text: string }

function stripInline(text: string): string {
  return text
    .replace(/\*\*(.+?)\*\*/g, '$1')
    .replace(/__(.+?)__/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .trim()
}

/** |a|b| → ['a','b']；容忍首尾没有竖线的写法 */
function splitRow(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((cell) => stripInline(cell))
}

/** 表格分隔行：|---|:---:|---| */
function isSeparator(line: string): boolean {
  const text = line.trim()
  if (!text.includes('-')) return false
  return /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$/.test(text)
}

function isListLine(line: string): boolean {
  return /^\s*([-*+]|\d+[.、])\s+/.test(line)
}

export function parseMarkdown(source: string): MdBlock[] {
  const lines = (source || '').split(/\r?\n/)
  const blocks: MdBlock[] = []
  let index = 0

  while (index < lines.length) {
    const line = lines[index]
    const trimmed = line.trim()

    if (!trimmed) {
      index += 1
      continue
    }

    // 表格：当前行以 | 开头，下一行是分隔行
    if (trimmed.startsWith('|') && index + 1 < lines.length
        && isSeparator(lines[index + 1])) {
      const header = splitRow(trimmed)
      const rows: string[][] = []
      index += 2
      while (index < lines.length && lines[index].trim().startsWith('|')) {
        rows.push(splitRow(lines[index]))
        index += 1
      }
      blocks.push({ kind: 'table', header, rows })
      continue
    }

    // 标题：## 或 ###（模型偶尔会写到 ####）
    if (/^#{1,6}\s+/.test(trimmed)) {
      const level = (trimmed.match(/^#+/) || ['#'])[0].length
      blocks.push({ kind: 'heading', level, text: stripInline(trimmed.replace(/^#+\s*/, '')) })
      index += 1
      continue
    }

    // 列表：连续的 -/*/数字. 行合成一块
    if (isListLine(line)) {
      const items: string[] = []
      while (index < lines.length && isListLine(lines[index])) {
        items.push(stripInline(lines[index].replace(/^\s*([-*+]|\d+[.、])\s+/, '')))
        index += 1
      }
      blocks.push({ kind: 'list', items })
      continue
    }

    // 其余按段落：一行一段（草稿本来就是一行为一个自然段）
    blocks.push({ kind: 'paragraph', text: stripInline(trimmed) })
    index += 1
  }

  return blocks
}
