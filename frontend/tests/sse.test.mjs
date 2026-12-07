import assert from 'node:assert/strict'
import test from 'node:test'
import { readSSE } from '../src/sse.ts'

function bytes(chunks) {
  return new ReadableStream({ start(controller) {
    chunks.forEach(chunk => controller.enqueue(chunk))
    controller.close()
  } })
}

test('UTF-8, CRLF, fields and complete events survive every possible split', async () => {
  const source = ': ping\r\nid: 7\r\nevent: node_start\r\ndata: {"label":"检索与重排🧭",\r\ndata: "case_id":"甲"}\r\n\r\nevent: done\ndata: {"status":"succeeded"}\n\n'
  const encoded = new TextEncoder().encode(source)
  for (let i = 1; i < encoded.length; i++) {
    const events = []
    await readSSE(bytes([encoded.slice(0, i), encoded.slice(i)]), event => events.push(event))
    assert.deepEqual(events.map(event => event.event), ['node_start', 'done'])
    assert.deepEqual(events[0].data, { label: '检索与重排🧭', case_id: '甲' })
    assert.equal(events[0].id, '7')
  }
})

test('one byte at a time and multiple events in one chunk', async () => {
  const encoded = new TextEncoder().encode('event: result\ndata: {"analysis":"中文结果"}\n\nevent: done\ndata: {}\n\n')
  for (const chunks of [[encoded], Array.from(encoded, value => Uint8Array.of(value))]) {
    const events = []
    await readSSE(bytes(chunks), event => events.push(event))
    assert.equal(events[0].data.analysis, '中文结果')
    assert.equal(events.length, 2)
  }
})

test('truncated data is never published as a result', async () => {
  const events = []
  await assert.rejects(readSSE(bytes([new TextEncoder().encode('event: result\ndata: {"analysis":"未完')]), event => events.push(event)))
  assert.equal(events.length, 0)
})

test('text deltas keep escaped quotes and newlines across UTF-8 byte boundaries', async () => {
  const deltas = ['先核对“理由”与"通知"。\n', '再核对程序🧭。']
  const source = deltas.map((text, i) => `id: text:turn:${i}\nevent: text_delta\ndata: ${JSON.stringify({ turn_id: '轮次甲', case_id: '案件甲', text })}\n\n`).join('')
    + 'event: result\ndata: {"analysis":"最终正文"}\n\n'
  const events = []
  await readSSE(bytes(Array.from(new TextEncoder().encode(source), value => Uint8Array.of(value))), event => events.push(event))
  assert.equal(events.filter(event => event.event === 'text_delta').map(event => event.data.text).join(''), deltas.join(''))
  assert.equal(events.at(-1).data.analysis, '最终正文')
})
