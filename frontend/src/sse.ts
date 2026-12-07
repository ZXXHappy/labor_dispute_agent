export type SSEEvent = { event: string; id: string; data: unknown }

/** Decode bytes incrementally; line endings and event boundaries may span reads. */
export async function readSSE(body: ReadableStream<Uint8Array>, receive: (event: SSEEvent) => void | Promise<void>) {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let buffer = ''
  let name = 'message'
  let id = ''
  let data: string[] = []

  async function line(value: string) {
    if (value === '') {
      if (data.length) await receive({ event: name, id, data: JSON.parse(data.join('\n')) })
      name = 'message'
      data = []
      return
    }
    if (value.startsWith(':')) return
    const colon = value.indexOf(':')
    const field = colon < 0 ? value : value.slice(0, colon)
    const content = colon < 0 ? '' : value.slice(colon + 1).replace(/^ /, '')
    if (field === 'event') name = content
    if (field === 'data') data.push(content)
    if (field === 'id' && !content.includes('\0')) id = content
  }

  async function consume(final = false) {
    while (true) {
      const match = /[\r\n]/.exec(buffer)
      if (!match) return
      const at = match.index
      if (!final && buffer[at] === '\r' && at === buffer.length - 1) return
      const width = buffer[at] === '\r' && buffer[at + 1] === '\n' ? 2 : 1
      const value = buffer.slice(0, at)
      buffer = buffer.slice(at + width)
      await line(value)
    }
  }

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      await consume()
    }
    buffer += decoder.decode()
    await consume(true)
    if (buffer || data.length) throw new Error('事件流在完整事件结束前断开')
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}
