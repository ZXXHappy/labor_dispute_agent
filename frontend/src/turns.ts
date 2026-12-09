export type Article = {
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

export type LookupExecution = {
  name: 'lookup_law_article'; tool_call_id: string; result: {
    status: 'ok' | 'not_found' | 'ambiguous'; law_name?: string; article_number?: string;
    candidates?: { law_name: string; article_number: string; source_file: string }[]
  }
}
export type CompensationExecution = {
  name: 'estimate_compensation'; tool_call_id: string; result:
    | { status: 'needs_input'; missing_fields: string[]; basis: string[] }
    | { status: 'ok'; amount: string; compensation_months: string; wage_base: string;
        parameters: { service_years: number; service_months: number; service_days: number;
          average_wage: string; minimum_wage: string; local_average_wage: string };
        steps: string[]; basis: string[]; standard_context: string }
}
export type SeveranceExecution = {
  name: 'calculate_severance_pay'; tool_call_id: string; result:
    | { status: 'needs_input'; message: string; missing_fields: string[] }
    | { status: 'unsupported' | 'service_error'; message: string; code?: string }
    | { status: 'ok'; source: 'china-shebao-mcp'; arguments: Record<string, string | number | null>;
        data: { grossSeverance: number; netSeverance: number; tax: number; taxFreeLimit: number;
          canonicalUrl: string; nMultiplier?: number; severanceBase?: number; applicableMonths?: number;
          nPay?: number; plusMonths?: number; plusPay?: number; isBaseCapped?: boolean; isYearsCapped?: boolean };
        content: string[]; minimum_wage: number; standard_context: string; limitations: string[] }
}

export type WorkerCalculationExecution = {
  name: 'calculate_severance_pay' | 'calculate_unpaid_wages' | 'calculate_unsigned_contract_wages' | 'calculate_annual_leave' | 'calculate_overtime_pay'
  tool_call_id: string; issue_id?: string; task_id?: string; facts_version?: string
  result:
    | { status: 'needs_input'; message: string; missing_fields: string[] }
    | { status: 'unsupported' | 'service_error'; message: string; code?: string }
    | { status: 'ok'; source: 'worker-rights-cn'; arguments: Record<string, unknown>;
        data: { capability: string; amount: number; currency: 'CNY'; inputs: Record<string, unknown>;
          details: Record<string, unknown>; upstream_source_anchors: string[]; warnings: string[]; upstream_revision: string };
        content: string[]; limitations: string[] }
}

export function isLegacySeverance(tool: NonNullable<Result['tool_results']>[number]): tool is SeveranceExecution {
  return tool.name === 'calculate_severance_pay' && tool.result.status === 'ok' && tool.result.source === 'china-shebao-mcp'
}

export function isWorkerCalculation(tool: NonNullable<Result['tool_results']>[number]): tool is WorkerCalculationExecution {
  return tool.name.startsWith('calculate_') && !isLegacySeverance(tool)
}

export type Result = {
  facts: string[]
  issues: string[]
  articles: Article[]
  analysis: string
  missing_information: string[]
  suggestions: string[]
  tool_results?: (LookupExecution | SeveranceExecution | WorkerCalculationExecution | CompensationExecution)[]
}

export type CaseSummary = {
  id: string
  title: string
  created_at: string
  updated_at: string
}

export type CaseMessage = {
  id: number
  role: 'user' | 'assistant'
  content: string
  created_at: string
  result: Result | null
  attachment_ids?: string[]
}

export type CaseAttachment = {
  attachment_id: string; case_id: string; filename: string; size: number; source_sha256: string
  kind: 'document' | 'payroll' | 'attendance'; status: 'ready' | 'failed'; error: string | null
  created_at: string; deleted_at: string | null; summary: Record<string, unknown>; locations: string[]
}

export type CaseDetail = {
  summary: CaseSummary
  messages: CaseMessage[]
  facts: Record<string, string>
  question: string
  result: Result | null
  pending_clarification?: Clarification | null
  tasks?: Record<string, unknown>
  execution_outcome?: string | null
  execution_turn_id?: string | null
  attachments?: CaseAttachment[]
  attachment_ids?: string[]
  fact_sources?: Record<string, { attachment_id: string; source_sha256: string; location: string; quote: string; status: string }[]>
}

export type Clarification = {
  clarification_id: string
  questions: { question: string; reason: string; fact_key: string; issue_indexes: number[] }[]
}

export type TurnResponse = {
  status: 'succeeded'
  turn_id: string
  request_id: string
  case_id: string
  messages: CaseMessage[]
  facts: Record<string, string>
  question: string
  result: Result
  suggestions: string[]
}

export type ClarificationResponse = Omit<TurnResponse, 'status' | 'result' | 'suggestions'> & {
  status: 'waiting_input'; result: null; pending_clarification: Clarification
}
export type BlockedResponse = Omit<ClarificationResponse, 'status' | 'pending_clarification'> & {
  status: 'blocked'; tasks: Record<string, unknown>; reasons: string[]
}
export type TurnReply = TurnResponse | ClarificationResponse | BlockedResponse

export type TurnStatus = {
  turn_id: string; request_id: string; case_id: string
  status: 'pending' | 'running' | 'succeeded' | 'waiting_input' | 'blocked' | 'failed'
  last_stage: string; error_code: string | null; response: TurnReply | null
}
/** 保留上一份已发布分析；必要追问只更新工作事实和待答问题。 */
export function mergeCaseTurn(detail: CaseDetail, response: TurnReply): CaseDetail {
  if (detail.summary.id !== response.case_id) throw new Error('轮次所属案件不匹配')
  const ids = new Set(response.messages.map(message => message.id))
  return { ...detail, facts: response.facts, question: response.question,
    result: response.status !== 'succeeded' ? detail.result : response.result,
    pending_clarification: response.status === 'waiting_input' ? response.pending_clarification : null,
    tasks: response.status === 'blocked' ? response.tasks : detail.tasks,
    execution_outcome: response.status === 'blocked' ? 'blocked' : response.status === 'succeeded' ? 'complete' : 'waiting_input',
    execution_turn_id: response.turn_id,
    messages: [...detail.messages.filter(message => !ids.has(message.id)), ...response.messages] }
}
