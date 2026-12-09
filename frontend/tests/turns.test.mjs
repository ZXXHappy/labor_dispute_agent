import assert from 'node:assert/strict'
import test from 'node:test'
import { mergeCaseTurn, isLegacySeverance, isWorkerCalculation } from '../src/turns.ts'
import { readSSE } from '../src/sse.ts'

const result = { facts: [], issues: [], articles: [], analysis: '已发布分析', missing_information: [], suggestions: ['可选后续问题'] }

test('附件来源及选择快照在追问和 SSE 重放期间保留，消息关联不丢失', () => {
  const existing = { ...detail, attachments: [{ attachment_id: 'file-1', filename: '合同.pdf', status: 'ready' }],
    attachment_ids: ['file-1'], fact_sources: { 入职日期: [{ attachment_id: 'file-1', location: '第1页', quote: '入职日期' }] } }
  const reply = { ...waiting, messages: [{ id: 7, role: 'user', content: '见合同', attachment_ids: ['file-1'], result: null }] }
  const next = mergeCaseTurn(existing, reply)
  assert.deepEqual(next.attachments, existing.attachments)
  assert.deepEqual(next.fact_sources, existing.fact_sources)
  assert.deepEqual(next.attachment_ids, ['file-1'])
  assert.deepEqual(next.messages.at(-1).attachment_ids, ['file-1'])
  assert.deepEqual(mergeCaseTurn(next, reply), next)
})
const detail = { summary: { id: 'case-1' }, facts: { 工龄: '三年' }, question: '原目标', result,
  messages: [{ id: 1, role: 'assistant', content: result.analysis, result }] }
const waiting = { status: 'waiting_input', case_id: 'case-1', turn_id: 'turn-2', request_id: 'request-2',
  facts: { 工龄: '两年' }, question: '新目标', result: null,
  pending_clarification: { clarification_id: 'question-2', questions: [{ question: '解除理由？', reason: '影响判断', fact_key: '解除理由', issue_indexes: [0] }] },
  messages: [{ id: 2, role: 'user', content: '更正工龄', result: null }, { id: 3, role: 'assistant', content: '解除理由？', result: null }] }

test('Worker Rights CN 与历史补偿卡片分别识别，所有新能力及错误仍可展示', () => {
  const old = { name: 'calculate_severance_pay', result: { status: 'ok', source: 'china-shebao-mcp' } }
  assert.equal(isLegacySeverance(old), true)
  assert.equal(isWorkerCalculation(old), false)
  for (const name of ['calculate_severance_pay', 'calculate_unpaid_wages', 'calculate_unsigned_contract_wages', 'calculate_annual_leave', 'calculate_overtime_pay']) {
    const worker = { name, result: { status: 'ok', source: 'worker-rights-cn' } }
    assert.equal(isWorkerCalculation(worker), true)
    assert.equal(isLegacySeverance(worker), false)
    assert.equal(isWorkerCalculation({ name, result: { status: 'service_error' } }), true)
  }
  assert.equal(isWorkerCalculation({ name: 'lookup_law_article', result: { status: 'ok' } }), false)
})

test('必要追问保留已发布结果，重复回放不重复消息', () => {
  const next = mergeCaseTurn(detail, waiting)
  assert.equal(next.result, result)
  assert.equal(next.pending_clarification.clarification_id, 'question-2')
  assert.equal(next.facts.工龄, '两年')
  assert.equal(next.messages.at(-1).result, null)
  assert.deepEqual(mergeCaseTurn(next, waiting), next)
})

test('恢复完成清除必要追问并保留可选建议，同案后续问题仍可提交', () => {
  const next = mergeCaseTurn(mergeCaseTurn(detail, waiting), { ...waiting, status: 'succeeded',
    result, messages: [{ id: 4, role: 'user', content: '不胜任', result: null }, { id: 5, role: 'assistant', content: result.analysis, result }] })
  assert.equal(next.pending_clarification, null)
  assert.deepEqual(next.result.suggestions, ['可选后续问题'])
  assert.equal(next.messages.length, 5)
  assert.throws(() => mergeCaseTurn(detail, { ...waiting, case_id: 'other-case' }), /案件不匹配/)
})

test('逐字节澄清 SSE 无需最终 result 事件即可恢复案件视图', async () => {
  const raw = `event: clarification\ndata: ${JSON.stringify(waiting)}\n\nevent: done\ndata: {"status":"waiting_input"}\n\n`
  const bytes = new TextEncoder().encode(raw)
  const body = new ReadableStream({ start(controller) {
    bytes.forEach(byte => controller.enqueue(Uint8Array.of(byte)))
    controller.close()
  } })
  let state = detail
  let terminal = null
  await readSSE(body, event => {
    if (event.event === 'clarification') state = mergeCaseTurn(state, event.data)
    if (event.event === 'done') terminal = event.data.status
  })
  assert.equal(terminal, 'waiting_input')
  assert.equal(state.pending_clarification.clarification_id, 'question-2')
  assert.equal(state.result.analysis, '已发布分析')
})

test('工具任务受阻保留已发布意见和成功任务，重复 SSE 回放幂等', async () => {
  const blocked = { ...waiting, status: 'blocked', tasks: { calc: { status: 'succeeded' }, lookup: { status: 'failed' } }, reasons: ['前置检索失败'] }
  const raw = `event: blocked\ndata: ${JSON.stringify(blocked)}\n\nevent: done\ndata: {"status":"blocked"}\n\n`
  const body = new ReadableStream({ start(controller) { controller.enqueue(new TextEncoder().encode(raw)); controller.close() } })
  let state = mergeCaseTurn(detail, waiting)
  await readSSE(body, event => { if (event.event === 'blocked') state = mergeCaseTurn(state, event.data) })
  assert.equal(state.result, result)
  assert.equal(state.pending_clarification, null)
  assert.equal(state.tasks.calc.status, 'succeeded')
  assert.equal(state.execution_outcome, 'blocked')
  assert.equal(state.execution_turn_id, 'turn-2')
  assert.deepEqual(mergeCaseTurn(state, blocked), state)
  const recovered = mergeCaseTurn(state, { ...blocked, status: 'succeeded', result })
  assert.equal(recovered.execution_outcome, 'complete')
  assert.deepEqual(recovered.result.suggestions, ['可选后续问题'])
})
