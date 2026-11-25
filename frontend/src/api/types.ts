/**
 * 前后端共用的数据结构定义。
 * 字段名必须与 backend/app/models.py 保持一致，修改时两边同步。
 */

export type Role = 'user' | 'assistant';

export interface HistoryMessage {
  role: Role;
  content: string;
}

export interface ChatState {
  case_type: string | null;
  round: number;
  facts: Record<string, unknown>;
  req_status: Record<string, string>;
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
  retrieved: string[];
  reranked: string[];
  extraction: { updates: unknown[] };
  coverage: number | null;
  mode: string;
  rerank_fallback: boolean;
  hallucinated: string[];
}

export interface ChatResponse {
  reply: string;
  citations: Citation[];
  state: ChatState;
  route_hint: RouteHint | null;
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
