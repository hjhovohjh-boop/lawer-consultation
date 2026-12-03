/**
 * 前后端共用的数据结构定义。
 * 字段名必须与 backend/app/models.py 保持一致，修改时两边同步。
 */

export type Role = 'user' | 'assistant';

export interface HistoryMessage {
  role: Role;
  content: string;
}

export interface ConflictItem {
  req_id: string;
  previous: string;
  current: string;
}

export interface ChatState {
  case_type: string | null;
  round: number;
  facts: Record<string, unknown>;
  req_status: Record<string, string>;
  last_asked: string | null;
  /** 要件 id → 已追问次数（后端维护，前端只存不改） */
  ask_counts?: Record<string, number>;
  conflicts: ConflictItem[];
  history: HistoryMessage[];
}

export interface ModelConfig {
  base_url: string;
  api_key: string;
  model: string;
  temperature: number;
}

export interface ChatRequest {
  lawyer_id: string;
  message: string;
  state: ChatState;
  model: ModelConfig;
}

export interface Citation {
  id: string;
  law: string;
  article: string;
  text: string;
}

export interface RouteHint {
  domain: string;
  suggested_lawyer_id: string;
  suggested_lawyer_name: string;
  message: string;
}

export interface DebugInfo {
  domain: string | null;
  retrieved: string[];
  reranked: string[];
  extraction: { updates: unknown[]; conflicts?: unknown[] };
  coverage: number | null;
  mode: string;
  rerank_fallback: boolean;
  hallucinated: string[];
}

export interface ProgressItem {
  id: string;
  name: string;
  status: 'unknown' | 'known' | 'conflicting' | 'skipped' | string;
  value: string;
}

export interface RequirementProgress {
  case_type: string;
  display_name: string;
  coverage: number;
  items: ProgressItem[];
}

export interface ChatResponse {
  reply: string;
  citations: Citation[];
  state: ChatState;
  route_hint: RouteHint | null;
  progress: RequirementProgress | null;
  debug: DebugInfo;
}

export interface Lawyer {
  id: string;
  name: string;
  domain: string[];
  tagline: string;
  style_samples: string[];
  card_image: string | null;
}

export interface RetrievedArticle {
  id: string;
  law: string;
  article: string;
  text: string;
  score: number;
}

export interface SearchResponse {
  query: string;
  count: number;
  results: RetrievedArticle[];
}

export interface HealthResponse {
  status: string;
  articles: number;
  laws: number;
  version: string;
}

/** 前端渲染用的消息（比后端 history 多了引用与本地 id）。 */
export interface UiMessage {
  id: string;
  role: Role;
  content: string;
  citations: Citation[];
}

/** 合同审查请求：文件内容以 base64 传输，服务端只在内存中解析。 */
export interface ReviewRequest {
  lawyer_id: string;
  filename: string;
  content_b64: string;
  model: ModelConfig;
}

export interface ReviewFinding {
  clause: string;
  req_id: string;
  issue: string;
  risk: 'high' | 'medium' | 'low';
  legal_basis: string[];
  suggestion: string;
}

export interface ReviewMissing {
  req_id: string;
  item: string;
  impact: string;
}

export interface ReviewDebug {
  chars: number;
  clauses: number;
  articles: number;
  truncated: boolean;
  hallucinated: string[];
}

export interface ReviewResponse {
  contract_type: string;
  findings: ReviewFinding[];
  missing: ReviewMissing[];
  summary: string;
  debug: ReviewDebug;
}
