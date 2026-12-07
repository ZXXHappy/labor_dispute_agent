<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { readSSE } from './sse'

type Article = {
  id: string
  law_name: string
  article_number: string
  article_label: string
  text: string
  source_file: string
  source_type: string
  pages: number[]
  provision_id?: string
  source_url?: string
  province?: string
  city?: string
}

type LookupExecution = {
  name: 'lookup_law_article'; tool_call_id: string; result: {
    status: 'ok' | 'not_found' | 'ambiguous'; law_name?: string; article_number?: string;
    candidates?: { law_name: string; article_number: string; source_file: string }[]
  }
}
type CompensationExecution = {
  name: 'estimate_compensation'; tool_call_id: string; result:
    | { status: 'needs_input'; missing_fields: string[]; basis: string[] }
    | { status: 'ok'; amount: string; compensation_months: string; wage_base: string;
        parameters: { service_years: number; service_months: number; service_days: number;
          average_wage: string; minimum_wage: string; local_average_wage: string };
        steps: string[]; basis: string[]; standard_context: string }
}
type SeveranceExecution = {
  name: 'calculate_severance_pay'; tool_call_id: string; result:
    | { status: 'needs_input'; message: string; missing_fields: string[] }
    | { status: 'unsupported' | 'service_error'; message: string; code?: string }
    | { status: 'ok'; source: string; arguments: Record<string, string | number | null>;
        data: { grossSeverance: number; netSeverance: number; tax: number; taxFreeLimit: number;
          canonicalUrl: string; nMultiplier?: number; severanceBase?: number; applicableMonths?: number;
          nPay?: number; plusMonths?: number; plusPay?: number; isBaseCapped?: boolean; isYearsCapped?: boolean };
        content: string[]; minimum_wage: number; standard_context: string; limitations: string[] }
}

type Result = {
  facts: string[]
  issues: string[]
  articles: Article[]
  analysis: string
  missing_information: string[]
  suggestions: string[]
  tool_results?: (LookupExecution | SeveranceExecution | CompensationExecution)[]
}

type CaseSummary = {
  id: string
  title: string
  created_at: string
  updated_at: string
}

type CaseMessage = {
  id: number
  role: 'user' | 'assistant'
  content: string
  created_at: string
  result: Result | null
}

type CaseDetail = {
  summary: CaseSummary
  messages: CaseMessage[]
  facts: Record<string, string>
  question: string
  result: Result | null
}

type TurnResponse = {
  turn_id: string
  request_id: string
  case_id: string
  messages: CaseMessage[]
  facts: Record<string, string>
  question: string
  result: Result
  suggestions: string[]
}

type TurnStatus = {
  turn_id: string; request_id: string; case_id: string
  status: 'pending' | 'running' | 'succeeded' | 'failed'
  last_stage: string; error_code: string | null; response: TurnResponse | null
}
type Job = {
  requestId: string; originalCaseId: string | null; caseId: string | null; turnId: string | null
  message: string; viewKey: string; status: TurnStatus['status']; disconnected: boolean; error: string
  lastStage: string; response: TurnResponse | null
  previewText: string
  nodes: { node: string; label: string; done: boolean }[]
}

const cases = ref<CaseSummary[]>([])
const activeCase = ref<CaseDetail | null>(null)
const selectedMessageId = ref<number | null>(null)
const caseText = ref('')
const viewVersion = ref(0)
const viewCaseId = ref<string | null>(null)
const draftKey = ref<string>(crypto.randomUUID())
let detailVersion = 0
const opening = ref(false)
const jobs = ref<Record<string, Job>>({})
const pendingJobs = computed(() => Object.values(jobs.value).filter(isPending))
const currentJob = computed(() => Object.values(jobs.value).reverse().find(isViewing))
const displayMessages = computed(() => {
  const job = currentJob.value
  const saved = [...(activeCase.value?.messages ?? [])]
  if (job?.response) {
    for (const message of job.response.messages) {
      if (!saved.some(item => item.id === message.id)) saved.push(message)
    }
  }
  const assistantId = job?.response?.messages.find(message => message.role === 'assistant')?.id
  const userId = job?.response?.messages.find(message => message.role === 'user')?.id
  const messages = saved.map(message => ({ ...message, preview: false,
    key: message.id === assistantId ? `turn:${job!.requestId}` : message.id === userId ? `user:${job!.requestId}` : `message:${message.id}` }))
  const last = saved.at(-1)
  if (job && isPending(job) && !(last?.role === 'user' && last.content === job.message)) {
    messages.push({ key: `user:${job.requestId}`, id: -2, role: 'user', content: job.message,
      created_at: '', result: null, preview: false })
  }
  if (job && isPending(job) && job.previewText) {
    messages.push({ key: `turn:${job.requestId}`, id: -1, role: 'assistant', content: job.previewText,
      created_at: '', result: null, preview: true })
  }
  return messages
})
const loading = computed(() => opening.value || !!(currentJob.value && isPending(currentJob.value)))
const controllers = new Set<AbortController>()
const observing = new Set<string>()
let stopped = false
const error = ref('')
const suggestionHint = ref('')
const caseInput = ref<HTMLTextAreaElement | null>(null)
const suggestions = computed(() => activeCase.value?.result?.suggestions.slice(0, 2) ?? [])
const selectedResult = computed(
  () => activeCase.value?.messages.find((message) => message.id === selectedMessageId.value)?.result ?? currentJob.value?.response?.result ?? null,
)
const lookupResults = computed(() => (selectedResult.value?.tool_results ?? []).filter((tool): tool is LookupExecution => tool.name === 'lookup_law_article'))
const compensationResults = computed(() => (selectedResult.value?.tool_results ?? []).filter((tool): tool is CompensationExecution => tool.name === 'estimate_compensation'))
const severanceResults = computed(() => (selectedResult.value?.tool_results ?? []).filter((tool): tool is SeveranceExecution => tool.name === 'calculate_severance_pay'))
const argumentLabels: Record<string, string> = {
  type: '试算方案', monthlySalary: '平均应得月工资（元）', workMonths: '计入工龄（总月数）',
  avgWage: '当地补偿社平月工资（元）', taxFreeLimit: '公告免税额度（元）', city: '城市', noticeSalary: '上月工资（元）',
}
const stageLabels: Record<string, string> = {
  waiting_for_case: '等待处理', prepare: '准备案件', understand: '整理案情', retrieve: '检索与重排',
  choose_tools: '选择工具', tools: '执行工具', collect_tools: '整理工具结果', analyze: '生成分析',
  record: '保存对话', validate_response: '校验结果', commit_result: '提交结果', committed: '已保存',
}

function isPending(job: Job) { return job.status === 'pending' || job.status === 'running' }
function isViewing(job: Job) {
  return viewCaseId.value !== null ? job.caseId === viewCaseId.value : job.viewKey === draftKey.value
}
function rememberJobs() {
  localStorage.setItem('labor-pending-turns', JSON.stringify(pendingJobs.value.map(job => ({
    requestId: job.requestId, originalCaseId: job.originalCaseId, caseId: job.caseId,
    turnId: job.turnId, message: job.message, viewKey: job.viewKey,
  }))))
}
const pause = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))

async function syncJobCase(job: Job) {
  await refreshCases()
  if (!job.caseId || !isViewing(job)) return
  const version = ++detailVersion
  const detail = await requestJson<CaseDetail>(`/api/cases/${encodeURIComponent(job.caseId)}`)
  if (isViewing(job) && version === detailVersion) useCase(detail)
}

function identify(job: Job, value: Record<string, unknown>) {
  if (value.request_id !== job.requestId || typeof value.turn_id !== 'string' || typeof value.case_id !== 'string') {
    throw new Error('轮次标识不匹配')
  }
  if ((job.caseId && job.caseId !== value.case_id) || (job.turnId && job.turnId !== value.turn_id)) {
    throw new Error('轮次所属案件不匹配')
  }
  const watching = isViewing(job)
  job.turnId = value.turn_id
  job.caseId = value.case_id
  if (watching && viewCaseId.value === null) {
    viewCaseId.value = job.caseId
    localStorage.setItem('labor-active-case', job.caseId)
  }
  rememberJobs()
}

async function applyResult(job: Job, result: TurnResponse) {
  identify(job, result as unknown as Record<string, unknown>)
  job.status = 'succeeded'
  job.response = result
  job.previewText = ''
  job.nodes.forEach(node => { node.done = true })
  job.disconnected = false
  rememberJobs()
  if (isViewing(job) && activeCase.value?.summary.id === result.case_id) {
    const ids = new Set(result.messages.map(message => message.id))
    useCase({ ...activeCase.value, facts: result.facts, question: result.question, result: result.result,
      messages: [...activeCase.value.messages.filter(message => !ids.has(message.id)), ...result.messages] })
  }
  await syncJobCase(job).catch(() => undefined)
}

async function pollTurn(job: Job) {
  while (!stopped && isPending(job) && job.turnId) {
    try {
      const status = await requestJson<TurnStatus>(`/api/turns/${encodeURIComponent(job.turnId)}`)
      identify(job, status as unknown as Record<string, unknown>)
      job.lastStage = status.last_stage
      if (status.status === 'succeeded' && status.response) {
        await applyResult(job, status.response)
        return
      }
      if (status.status === 'failed') {
        job.status = 'failed'
        job.previewText = ''
        job.error = '本轮分析未完成，已提交的历史结果仍可查看。'
        rememberJobs()
        await syncJobCase(job).catch(() => undefined)
        return
      }
      job.status = status.status
    } catch {
      job.disconnected = true
    }
    await pause(1000)
  }
}

class RejectedRequest extends Error {}

async function connectStream(job: Job) {
  const controller = new AbortController()
  controllers.add(controller)
  try {
    const response = await fetch('/api/case-turns/stream', {
      method: 'POST', signal: controller.signal, headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: job.message, case_id: job.originalCaseId, request_id: job.requestId }),
    })
    if (!response.ok) {
      const body = await response.json()
      throw new RejectedRequest(String(body.detail || '请求失败'))
    }
    // Save the ID before reading frames, so a cut between headers/start can be polled.
    job.turnId = response.headers.get('X-Turn-ID') || job.turnId
    rememberJobs()
    if (!response.body) throw new Error('无法读取进度流')
    await readSSE(response.body, async event => {
      const data = event.data as Record<string, unknown>
      identify(job, data)
      job.disconnected = false
      if (event.event === 'start') {
        void syncJobCase(job).catch(() => undefined)
      } else if (event.event === 'node_start') {
        job.status = 'running'
        job.lastStage = String(data.node)
        if (!job.nodes.some(item => item.node === data.node)) {
          job.nodes.push({ node: String(data.node), label: String(data.label), done: false })
        }
      } else if (event.event === 'node_end') {
        const node = job.nodes.find(item => item.node === data.node)
        if (node) node.done = true
      } else if (event.event === 'text_delta') {
        if (isPending(job) && typeof data.text === 'string') job.previewText += data.text
      } else if (event.event === 'result') {
        await applyResult(job, data as unknown as TurnResponse)
      } else if (event.event === 'error') {
        job.status = 'failed'
        job.previewText = ''
        job.error = String(data.message)
        rememberJobs()
        await syncJobCase(job).catch(() => undefined)
      }
    })
  } finally {
    controllers.delete(controller)
  }
}

async function observeJob(job: Job) {
  if (observing.has(job.requestId)) return
  observing.add(job.requestId)
  try {
    while (!stopped && isPending(job)) {
      try {
        if (job.turnId) await pollTurn(job)
        else await connectStream(job)
      } catch (cause) {
        job.previewText = ''
        if (cause instanceof RejectedRequest) {
          job.status = 'failed'
          job.error = cause.message
          rememberJobs()
          return
        }
      }
      if (!stopped && isPending(job)) {
        job.disconnected = true
        await pause(600)
      }
    }
  } finally {
    observing.delete(job.requestId)
  }
}

function showJob(job: Job) {
  if (job.caseId) void openCase(job.caseId)
  else {
    startNewCase()
    draftKey.value = job.viewKey
  }
}

async function requestJson<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options)
  const data: unknown = await response.json()
  if (!response.ok) {
    const detail = typeof data === 'object' && data !== null && 'detail' in data ? String(data.detail) : '请求失败'
    throw new Error(detail)
  }
  return data as T
}

async function refreshCases() {
  cases.value = await requestJson<CaseSummary[]>('/api/cases')
}

function useCase(detail: CaseDetail) {
  activeCase.value = detail
  viewCaseId.value = detail.summary.id
  selectedMessageId.value = [...detail.messages].reverse().find((message) => message.role === 'assistant')?.id ?? null
  localStorage.setItem('labor-active-case', detail.summary.id)
}

async function openCase(id: string) {
  const version = ++viewVersion.value
  const readVersion = ++detailVersion
  viewCaseId.value = id
  opening.value = true
  activeCase.value = null
  selectedMessageId.value = null
  error.value = ''
  suggestionHint.value = ''
  try {
    const detail = await requestJson<CaseDetail>(`/api/cases/${encodeURIComponent(id)}`)
    if (version === viewVersion.value && readVersion === detailVersion) {
      useCase(detail)
      caseText.value = ''
    }
  } catch (cause) {
    if (version === viewVersion.value) error.value = cause instanceof Error ? cause.message : '无法加载案件'
  } finally {
    if (version === viewVersion.value) opening.value = false
  }
}

function startNewCase() {
  viewVersion.value++
  detailVersion++
  viewCaseId.value = null
  draftKey.value = crypto.randomUUID()
  opening.value = false
  activeCase.value = null
  selectedMessageId.value = null
  caseText.value = ''
  error.value = ''
  suggestionHint.value = ''
  localStorage.removeItem('labor-active-case')
}

async function chooseSuggestion(suggestion: string) {
  suggestionHint.value = `请补充：${suggestion}。输入你的实际情况后再发送；也可以跳过。`
  await nextTick()
  caseInput.value?.focus()
}

async function submit() {
  const message = caseText.value.trim()
  if (!message) {
    error.value = '请输入案情、补充事实或问题。'
    return
  }
  if (loading.value) return
  const targetCaseId = viewCaseId.value
  error.value = ''
  const requestId = crypto.randomUUID()
  jobs.value[requestId] = {
    requestId, originalCaseId: targetCaseId, caseId: targetCaseId, turnId: null,
    message, viewKey: draftKey.value, status: 'pending', disconnected: false, error: '', nodes: [], lastStage: 'waiting_for_case', response: null, previewText: '',
  }
  caseText.value = ''
  suggestionHint.value = ''
  rememberJobs()
  void observeJob(jobs.value[requestId])
}

function officialUrl(article: Article) {
  return article.source_url?.startsWith('https://') || article.source_url?.startsWith('http://') ? article.source_url : undefined
}

function provisionUrl(article: Article) {
  const params = new URLSearchParams()
  if (article.province) params.set('province', article.province)
  if (article.city) params.set('city', article.city)
  return `/api/law-provisions/${encodeURIComponent(article.provision_id ?? '')}?${params}`
}

function formatTime(value: string) {
  return new Date(value).toLocaleString('zh-CN', { dateStyle: 'short', timeStyle: 'short' })
}

onMounted(async () => {
  try {
    const savedJobs = JSON.parse(localStorage.getItem('labor-pending-turns') || '[]') as Partial<Job>[]
    for (const saved of savedJobs) {
      if (typeof saved.requestId === 'string' && typeof saved.message === 'string') {
        jobs.value[saved.requestId] = {
          requestId: saved.requestId, message: saved.message, originalCaseId: saved.originalCaseId ?? null,
          caseId: saved.caseId ?? null, turnId: saved.turnId ?? null, viewKey: saved.viewKey || crypto.randomUUID(),
          status: 'pending', disconnected: true, error: '', nodes: [], lastStage: 'waiting_for_case', response: null, previewText: '',
        }
      }
    }
    await refreshCases()
    const savedId = localStorage.getItem('labor-active-case')
    if (savedId && cases.value.some((item) => item.id === savedId)) await openCase(savedId)
    else if (pendingJobs.value.length) {
      const latest = pendingJobs.value[pendingJobs.value.length - 1]
      draftKey.value = latest.viewKey
      if (latest.caseId) await openCase(latest.caseId)
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '无法加载历史案件'
  } finally {
    for (const job of pendingJobs.value) void observeJob(job)
  }
})

onBeforeUnmount(() => {
  stopped = true
  controllers.forEach(controller => controller.abort())
})
</script>

<template>
  <div class="layout">
    <aside class="sidebar" aria-label="历史案件">
      <div class="sidebar-heading">
        <span class="brand-mark">衡</span>
        <div><strong>争议助手</strong><small>劳动合同争议</small></div>
      </div>
      <button class="new-case" @click="startNewCase">＋ 开始新案件</button>
      <div class="sidebar-label">历史案件 <span>{{ cases.length }}</span></div>
      <p v-if="!cases.length" class="sidebar-empty">分析过的案件会显示在这里。</p>
      <nav v-else class="case-list" aria-label="案件列表">
        <button
          v-for="item in cases"
          :key="item.id"
          class="case-item"
          :class="{ active: activeCase?.summary.id === item.id }"
          :aria-pressed="activeCase?.summary.id === item.id"
          @click="openCase(item.id)"
        >
          <span class="case-title">{{ item.title }}</span>
          <span class="case-date">{{ formatTime(item.updated_at) }}</span>
        </button>
      </nav>
      <nav v-if="pendingJobs.length" class="pending-jobs" aria-label="后台分析">
        <div class="sidebar-label">后台分析 <span>{{ pendingJobs.length }}</span></div>
        <button v-for="job in pendingJobs" :key="job.requestId" class="case-item" @click="showJob(job)">
          <span class="case-title">分析中 · {{ job.message }}</span>
        </button>
      </nav>
    </aside>

    <main class="shell">
      <header class="header">
        <div class="eyebrow">劳动争议 · 初步梳理</div>
        <h1>{{ activeCase ? activeCase.summary.title : '劳动合同争议助手' }}</h1>
        <p>{{ activeCase ? '继续补充事实，查看每一轮的分析。' : '可咨询解除与终止、未签书面合同、试用期、工资拖欠、加班工资、调岗降薪。工伤、社会保险待遇及劳务派遣等复杂争议暂不覆盖。' }}</p>
      </header>

      <section v-if="displayMessages.length" class="conversation" aria-label="案件对话">
        <div v-for="message in displayMessages" :key="message.key" class="turn" :class="message.role" :data-preview="message.preview" :data-message-key="message.key">
          <div class="turn-label">{{ message.role === 'user' ? '你的陈述' : '助手分析' }}<template v-if="message.created_at"> · {{ formatTime(message.created_at) }}</template><template v-if="message.preview"> · 正在生成</template></div>
          <p>{{ message.content }}</p>
          <button
            v-if="message.role === 'assistant' && message.result"
            class="text-button"
            :class="{ chosen: selectedMessageId === message.id }"
            @click="selectedMessageId = message.id"
          >{{ selectedMessageId === message.id ? '正在查看本轮分析' : '查看本轮完整分析' }}</button>
        </div>
      </section>

      <section v-if="activeCase && Object.keys(activeCase.facts).length" class="card facts-card">
        <h2>当前案情摘要</h2>
        <ul><li v-for="(value, key) in activeCase.facts" :key="key">{{ key }}：{{ value }}</li></ul>
      </section>

      <section class="card input-card">
        <label for="case">{{ activeCase ? '补充案情或提问' : '案情描述' }}</label>
        <textarea
          id="case"
          ref="caseInput"
          v-model="caseText"
          :rows="activeCase ? 4 : 8"
          :placeholder="activeCase ? '继续补充相关日期、合同约定、工资支付、工作安排或通知记录……' : '例如：我已入职三个月，一直没有签书面合同；或公司拖欠两个月工资，我可以怎么办？'"
          :disabled="loading"
        />
        <div v-if="suggestions.length" class="suggestions" aria-label="可选补充建议">
          <span>可以补充（可跳过）：</span>
          <button v-for="suggestion in suggestions" :key="suggestion" type="button" :disabled="loading" @click="chooseSuggestion(suggestion)">{{ suggestion }}</button>
        </div>
        <p v-if="suggestionHint" class="suggestion-hint" role="status">{{ suggestionHint }}</p>
        <div class="actions">
          <span>请勿输入身份证号、住址等敏感信息</span>
          <button :disabled="loading" @click="submit">{{ loading ? '分析中…' : activeCase ? '发送补充信息' : '开始分析' }}</button>
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </section>

      <section v-if="currentJob" class="card progress-card" aria-label="本案分析进度" aria-live="polite" :data-turn-id="currentJob.turnId" :data-case-id="currentJob.caseId">
        <p role="status">{{ currentJob.status === 'succeeded' ? '分析已保存' : currentJob.status === 'failed' ? '本轮未完成' : currentJob.disconnected ? '连接中断，后台继续执行；正在恢复轮次状态。' : `${stageLabels[currentJob.lastStage] || '处理中'}…` }}</p>
        <p v-if="currentJob.error" class="error" role="alert">{{ currentJob.error }}</p>
      </section>

      <section v-if="selectedResult" class="results" aria-live="polite">
        <div class="section-heading"><span>本轮分析</span><span>可在对话中切换查看历史轮次</span></div>
        <section class="card">
          <h2>争议焦点</h2>
          <ul><li v-for="issue in selectedResult.issues" :key="issue">{{ issue }}</li></ul>
        </section>
        <section class="card">
          <h2>相关法条</h2>
          <template v-for="tool in lookupResults" :key="tool.tool_call_id">
            <p v-if="tool.result.status === 'not_found'" role="status">
              未找到 {{ tool.result.law_name }} 第{{ tool.result.article_number }}条，请核对法规名、条号和来源文件。
            </p>
            <div v-if="tool.result.status === 'ambiguous'" role="status">
              <p>有多个来源，请指定来源文件后再查询：</p>
              <ul><li v-for="candidate in tool.result.candidates" :key="candidate.source_file">{{ candidate.source_file }}</li></ul>
            </div>
          </template>
          <p v-if="!selectedResult.articles.length" class="muted">暂无已入库的相关法条。</p>
          <article v-for="article in selectedResult.articles" :key="article.id" class="article">
            <h3>{{ article.law_name }} {{ article.article_label || `第${article.article_number}条` }}</h3>
            <p class="article-text">{{ article.text }}</p>
            <div class="source">
              <template v-if="article.source_type === 'legal' && article.provision_id">
                {{ article.city || article.province || '全国' }} · {{ article.article_label }}
                <a v-if="officialUrl(article)" :href="officialUrl(article)" target="_blank" rel="noopener noreferrer">官方来源</a>
                <a :href="provisionUrl(article)" target="_blank" rel="noopener">完整有效原文</a>
              </template>
              <span v-else>历史来源：{{ article.source_file }}。旧版来源已退役，历史记录保留，不能自动映射为新版法规。</span>
            </div>
          </article>
        </section>
        <section v-for="tool in compensationResults" :key="tool.tool_call_id" class="card compensation" aria-label="经济补偿试算">
          <h2>历史本地试算（旧版）</h2>
          <p class="muted">本卡片保留当时的历史结果；重新试算将调用远程计算服务。</p>
          <template v-if="tool.result.status === 'needs_input'">
            <p role="status">请补充或确认以下信息后再试算：</p>
            <ul><li v-for="field in tool.result.missing_fields" :key="field">{{ field }}</li></ul>
          </template>
          <template v-else>
            <p class="compensation-amount">{{ tool.result.amount }} 元</p>
            <p>{{ tool.result.compensation_months }} 个月 × {{ tool.result.wage_base }} 元/月</p>
            <h3>本轮采用的参数</h3>
            <ul>
              <li>计入工龄：{{ tool.result.parameters.service_years }}年{{ tool.result.parameters.service_months }}个月{{ tool.result.parameters.service_days }}天</li>
              <li>月平均应得工资：{{ tool.result.parameters.average_wage }} 元</li>
              <li>当地最低月工资：{{ tool.result.parameters.minimum_wage }} 元</li>
              <li>当地上年度职工月平均工资：{{ tool.result.parameters.local_average_wage }} 元</li>
            </ul>
            <p class="muted">{{ tool.result.standard_context }}</p>
            <h3>计算过程</h3>
            <ol><li v-for="step in tool.result.steps" :key="step">{{ step }}</li></ol>
          </template>
          <p class="muted">依据：{{ tool.result.basis.join('；') }}。适用于已选择的经济补偿 N 情形。</p>
        </section>
        <section v-for="tool in severanceResults" :key="tool.tool_call_id" class="card compensation" aria-label="远程补偿试算">
          <h2>补偿试算 · china-shebao-mcp</h2>
          <template v-if="tool.result.status === 'ok'">
            <p>方案：{{ tool.result.arguments.type }}（试算方案，不代表法律性质认定）</p>
            <p class="compensation-amount">应发 {{ tool.result.data.grossSeverance }} 元</p>
            <p>税额 {{ tool.result.data.tax }} 元 · 预估到手 {{ tool.result.data.netSeverance }} 元</p>
            <h3>远程服务返回的明细</h3>
            <ul>
              <li v-if="tool.result.data.nMultiplier != null">工龄折算 N：{{ tool.result.data.nMultiplier }} 个月</li>
              <li v-if="tool.result.data.applicableMonths != null">服务采用的 N 月数（封顶后）：{{ tool.result.data.applicableMonths }}</li>
              <li v-if="tool.result.data.severanceBase != null">补偿工资基数：{{ tool.result.data.severanceBase }} 元</li>
              <li v-if="tool.result.data.nPay != null">方案基础部分：{{ tool.result.data.nPay }} 元</li>
              <li v-if="tool.result.data.plusPay != null">额外月份部分：{{ tool.result.data.plusPay }} 元（{{ tool.result.data.plusMonths }}个月）</li>
              <li>免税额度：{{ tool.result.data.taxFreeLimit }} 元</li>
              <li v-if="tool.result.data.isBaseCapped != null">工资基数封顶：{{ tool.result.data.isBaseCapped ? '是' : '否' }}</li>
              <li v-if="tool.result.data.isYearsCapped != null">补偿年限封顶：{{ tool.result.data.isYearsCapped ? '是' : '否' }}</li>
            </ul>
            <h3>本次传入的计算参数</h3>
            <ul><template v-for="(value, key) in tool.result.arguments" :key="key"><li v-if="value != null">{{ argumentLabels[key] ?? key }}：{{ value }}</li></template></ul>
            <p class="muted">{{ tool.result.standard_context }}；本地范围核对：最低月工资 {{ tool.result.minimum_wage }} 元。</p>
            <details><summary>查看服务返回的过程与说明原文</summary><p v-for="(content, index) in tool.result.content" :key="index" class="article-text">{{ content }}</p></details>
            <p><a :href="tool.result.data.canonicalUrl" target="_blank" rel="noopener noreferrer">来源：shebao.org · 查看本次试算</a></p>
            <ul class="muted"><li v-for="item in tool.result.limitations" :key="item">{{ item }}</li></ul>
          </template>
          <template v-else>
            <p role="status">{{ tool.result.message }}</p>
            <ul v-if="tool.result.status === 'needs_input'"><li v-for="field in tool.result.missing_fields" :key="field">{{ field }}</li></ul>
          </template>
        </section>
        <section class="card">
          <h2>初步分析</h2>
          <p>{{ selectedResult.analysis }}</p>
        </section>
        <section class="card">
          <h2>待补充信息</h2>
          <p v-if="!selectedResult.missing_information.length" class="muted">当前没有明确识别出的缺失信息。</p>
          <ul><li v-for="item in selectedResult.missing_information" :key="item">{{ item }}</li></ul>
        </section>
      </section>
    </main>
  </div>
</template>
