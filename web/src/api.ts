import type { SseEvent } from './types'

const API = ''

/** 把模型偶发输出的 Markdown 记号降级成纯文本，避免原始 ** 和 # 出现在页面上。 */
export function plainText(text: string): string {
  return text
    .replace(/\*\*(.*?)\*\*/g, '$1')
    .replace(/__(.*?)__/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/^[ \t]*#{1,6}[ \t]+/gm, '')
    .replace(/^[ \t]*[-*+][ \t]+/gm, '· ')
    .replace(/^[ \t]*>[ \t]?/gm, '')
}

async function readError(resp: Response): Promise<string> {
  try {
    const data = (await resp.json()) as { message?: string }
    return data.message || `HTTP ${resp.status}`
  } catch {
    return `HTTP ${resp.status}`
  }
}

export async function streamSSE(
  url: string,
  body: unknown,
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch(`${API}${url}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  })
  if (!resp.ok || !resp.body) throw new Error(await readError(resp))

  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const chunks = buffer.split('\n\n')
    buffer = chunks.pop() || ''
    for (const chunk of chunks) {
      const line = chunk.split('\n').find((item) => item.startsWith('data:'))
      if (!line) continue
      try {
        onEvent(JSON.parse(line.slice(5).trim()) as SseEvent)
      } catch {
        // 坏包跳过，不影响后续事件
      }
    }
  }
}

export async function postJson<T>(url: string, body: unknown): Promise<T> {
  const resp = await fetch(`${API}${url}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!resp.ok) throw new Error(await readError(resp))
  return (await resp.json()) as T
}

/** 从 Content-Disposition 里取文件名：优先 RFC 5987 的 filename*=UTF-8''，退回 filename="..."。 */
export function filenameFromDisposition(disposition: string, fallback: string): string {
  const encoded = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(disposition || '')
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1].trim())
    } catch {
      // 编码坏了就走下面的普通 filename
    }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(disposition || '')
  return plain ? plain[1].trim() : fallback
}

export async function exportReport(threadId: string): Promise<void> {
  const resp = await fetch(`${API}/api/report/export`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ thread_id: threadId, format: 'docx' }),
  })
  if (!resp.ok) throw new Error(await readError(resp))
  const blob = await resp.blob()
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  // 浏览器对 blob 下载只认 download 属性，不看 Content-Disposition——
  // 服务端已经按「坝段-期间-文档类型」起好名，这里要把它读出来用上
  link.download = filenameFromDisposition(
    resp.headers.get('content-disposition') || '', '混凝土质量月报.docx')
  link.click()
  URL.revokeObjectURL(url)
}

export function errorMessage(err: unknown, fallback = '请求失败'): string {
  return err instanceof Error ? err.message || fallback : fallback
}
