/**
 * 后端接口封装。
 *
 * 安全约定：`api_key` 只会随 POST /api/chat 的请求体发出，
 * 不写 console、不拼进 URL、不发往其他接口。
 */

import type {
  ChatRequest,
  ChatResponse,
  HealthResponse,
  Lawyer,
  ReviewRequest,
  ReviewResponse,
  SearchResponse,
} from './types';

const API_BASE = '/api';

/** 网络层失败（后端未启动 / 代理断开 / 被拦截）时统一展示的中文文案。 */
const NETWORK_ERROR_MESSAGE = '无法连接后端服务，请确认后端已启动';

/** 从后端错误体里取出中文 detail。 */
function extractDetail(payload: unknown): string | null {
  if (!payload || typeof payload !== 'object') {
    return null;
  }
  const detail = (payload as { detail?: unknown }).detail;
  if (typeof detail === 'string' && detail.trim()) {
    return detail;
  }
  if (Array.isArray(detail)) {
    for (const item of detail) {
      if (item && typeof item === 'object') {
        const msg = (item as { msg?: unknown }).msg;
        if (typeof msg === 'string' && msg.trim()) {
          return msg;
        }
      }
    }
  }
  return null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  let rawText = '';

  // 网络层异常（TypeError: Failed to fetch 等）会被浏览器抛成英文，
  // 在这里统一转成中文提示，避免英文报错直接显示给用户。
  try {
    response = await fetch(`${API_BASE}${path}`, init);
    rawText = await response.text();
  } catch {
    throw new Error(NETWORK_ERROR_MESSAGE);
  }

  let payload: unknown = null;
  if (rawText) {
    try {
      payload = JSON.parse(rawText) as unknown;
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    const detail = extractDetail(payload);
    throw new Error(detail ?? `请求失败（状态码 ${response.status}），请稍后重试`);
  }

  return payload as T;
}

/** 律师人设列表（不含任何密钥字段）。 */
export function getLawyers(): Promise<Lawyer[]> {
  return request<Lawyer[]>('/lawyers');
}

/** 健康检查，用于展示法条库规模。 */
export function getHealth(): Promise<HealthResponse> {
  return request<HealthResponse>('/health');
}

/** 法条 BM25 检索（调试用）。 */
export function searchLaws(query: string, topK = 15): Promise<SearchResponse> {
  const params = new URLSearchParams({ q: query, top_k: String(topK) });
  return request<SearchResponse>(`/laws/search?${params.toString()}`);
}

/** 一轮问答；`api_key` 仅出现在本次请求体内。 */
export function postChat(body: ChatRequest): Promise<ChatResponse> {
  return request<ChatResponse>('/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

/** 审查一份买卖合同；文件内容只随本次请求发出，服务端不保存。 */
export function reviewContract(body: ReviewRequest): Promise<ReviewResponse> {
  return request<ReviewResponse>('/review', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}
