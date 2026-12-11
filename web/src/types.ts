export type ChatRole = 'default' | 'engineer' | 'auditor' | 'concise'

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface Citation {
  doc_name: string
  item_no?: string
  section_path?: string
  text?: string
}

export interface ConflictValue {
  value: string
  doc_name: string
  item_no?: string
}

export interface ConflictItem {
  metric: string
  values?: ConflictValue[]
}

export interface SseEvent {
  type: string
  text?: string
  tool?: string
  args?: Record<string, unknown>
  summary?: string
  items?: unknown
  question?: string
  message?: string
  status?: string
  [key: string]: unknown
}

export interface VerifyIssue {
  number: string
  context?: string
}

export interface VerifyState {
  status?: string
  checked?: number
  issues?: VerifyIssue[]
}

export interface ApprovalState {
  round?: number
  draft?: string
  [key: string]: unknown
}

export interface ReportState {
  thread_id: string
  status: string
  draft?: string
  approval?: ApprovalState
  conflicts?: ConflictItem[]
  citations?: Citation[]
  facts_count?: number
  tool_calls?: string[]
  verify?: VerifyState
  approval_comment?: string
}

export interface StageStat {
  stage: string
  calls: number
  cost_yuan: number
}

export interface ToolStat {
  tool: string
  calls: number
}

export interface StatsPayload {
  knowledge: {
    documents: number
    chunks: number
    scopes?: unknown[]
  }
  usage: {
    by_stage: StageStat[]
    last_24h: {
      calls: number
      cost_yuan: number
    }
  }
  quality: {
    history: {
      verify_pass_rate: number
    }
  }
  cache?: {
    hit_rate: number
  }
  tools: {
    by_tool: ToolStat[]
  }
}
