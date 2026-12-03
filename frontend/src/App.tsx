import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, KeyboardEvent as ReactKeyboardEvent } from 'react';

import { getHealth, getLawyers, postChat } from './api/client';
import type {
  ChatState,
  Lawyer,
  ModelConfig,
  RequirementProgress,
  UiMessage,
} from './api/types';
import ChatMessage from './components/ChatMessage';
import ContractReview from './components/ContractReview';
import DisclosureFooter from './components/DisclosureFooter';
import LawyerCard from './components/LawyerCard';
import ModelSettings from './components/ModelSettings';
import RequirementPanel from './components/RequirementPanel';

const MODEL_CONFIG_KEY = 'lca_model_config';
const STATE_KEY_PREFIX = 'lca_state_';

interface StoredConversation {
  state: ChatState;
  messages: UiMessage[];
  progress?: RequirementProgress | null;
}

function createEmptyState(): ChatState {
  return {
    case_type: null,
    round: 0,
    facts: {},
    req_status: {},
    last_asked: null,
    conflicts: [],
    history: [],
  };
}

function createDefaultModelConfig(): ModelConfig {
  return {
    base_url: 'https://api.deepseek.com',
    api_key: '',
    model: 'deepseek-v4-flash',
    temperature: 0.3,
  };
}

function stateStorageKey(lawyerId: string): string {
  return `${STATE_KEY_PREFIX}${lawyerId}`;
}

const CONNECT_ERROR_MESSAGE = '无法连接后端服务，请确认后端已启动';
const REQUEST_ERROR_MESSAGE = '请求失败，请稍后重试';

/**
 * 把任意异常转成面向用户的简体中文提示。
 * 浏览器/网络层的英文报错（如 Failed to fetch）一律回落为给定的中文兜底文案。
 */
function toUserMessage(error: unknown, fallback: string): string {
  const message = error instanceof Error ? error.message.trim() : '';
  if (!message) {
    return fallback;
  }
  // 只接受含中文字符的文案，避免把英文异常直接展示给用户
  return /[\u4e00-\u9fff]/.test(message) ? message : fallback;
}

function readModelConfig(): ModelConfig {
  const fallback = createDefaultModelConfig();
  try {
    const raw = window.localStorage.getItem(MODEL_CONFIG_KEY);
    if (!raw) {
      return fallback;
    }
    const parsed = JSON.parse(raw) as Partial<ModelConfig> | null;
    if (!parsed || typeof parsed !== 'object') {
      return fallback;
    }
    return {
      base_url: typeof parsed.base_url === 'string' ? parsed.base_url : fallback.base_url,
      api_key: typeof parsed.api_key === 'string' ? parsed.api_key : fallback.api_key,
      model: typeof parsed.model === 'string' ? parsed.model : fallback.model,
      temperature: typeof parsed.temperature === 'number' ? parsed.temperature : fallback.temperature,
    };
  } catch {
    return fallback;
  }
}

function readStoredConversation(lawyerId: string): StoredConversation | null {
  try {
    const raw = window.localStorage.getItem(stateStorageKey(lawyerId));
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw) as Partial<StoredConversation> | null;
    if (!parsed || typeof parsed !== 'object') {
      return null;
    }
    const state: ChatState =
      parsed.state && typeof parsed.state === 'object'
        ? { ...createEmptyState(), ...parsed.state }
        : createEmptyState();
    const messages: UiMessage[] = Array.isArray(parsed.messages)
      ? parsed.messages.filter(
          (item): item is UiMessage =>
            Boolean(item) && typeof item === 'object' && typeof (item as UiMessage).role === 'string',
        )
      : [];
    const progress =
      parsed.progress && typeof parsed.progress === 'object'
        ? (parsed.progress as RequirementProgress)
        : null;
    return { state, messages, progress };
  } catch {
    return null;
  }
}

function writeStoredConversation(lawyerId: string, conversation: StoredConversation): void {
  try {
    window.localStorage.setItem(stateStorageKey(lawyerId), JSON.stringify(conversation));
  } catch {
    // 浏览器禁用存储时降级为仅内存，不影响本次会话
  }
}

export default function App() {
  const [lawyers, setLawyers] = useState<Lawyer[]>([]);
  const [activeLawyerId, setActiveLawyerId] = useState<string>('');
  const [conversations, setConversations] = useState<Record<string, UiMessage[]>>({});
  const [states, setStates] = useState<Record<string, ChatState>>({});
  const [progresses, setProgresses] = useState<Record<string, RequirementProgress | null>>({});
  const [modelConfig, setModelConfig] = useState<ModelConfig>(createDefaultModelConfig);
  const [showSettings, setShowSettings] = useState(false);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [booting, setBooting] = useState(true);
  const [articleCount, setArticleCount] = useState<number | null>(null);
  const [mode, setMode] = useState<'chat' | 'review'>('chat');

  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  const activeLawyer = useMemo(
    () => lawyers.find((item) => item.id === activeLawyerId) ?? null,
    [lawyers, activeLawyerId],
  );
  const messages = conversations[activeLawyerId] ?? [];
  const activeState = states[activeLawyerId] ?? createEmptyState();

  // 初始化：读本地模型配置，并拉取律师列表与健康状态
  useEffect(() => {
    setModelConfig(readModelConfig());
    let cancelled = false;
    void (async () => {
      try {
        const [lawyerList, health] = await Promise.all([getLawyers(), getHealth()]);
        if (cancelled) {
          return;
        }
        setLawyers(lawyerList);
        setArticleCount(health.articles);
        if (lawyerList.length > 0) {
          setActiveLawyerId((previous) => previous || lawyerList[0].id);
        }
      } catch (fetchError) {
        if (!cancelled) {
          setError(toUserMessage(fetchError, CONNECT_ERROR_MESSAGE));
        }
      } finally {
        if (!cancelled) {
          setBooting(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // 切换律师时加载该律师在 localStorage 中的历史
  useEffect(() => {
    if (!activeLawyerId) {
      return;
    }
    const stored = readStoredConversation(activeLawyerId);
    setConversations((previous) =>
      previous[activeLawyerId]
        ? previous
        : { ...previous, [activeLawyerId]: stored ? stored.messages : [] },
    );
    setStates((previous) =>
      previous[activeLawyerId]
        ? previous
        : { ...previous, [activeLawyerId]: stored ? stored.state : createEmptyState() },
    );
    setProgresses((previous) =>
      activeLawyerId in previous
        ? previous
        : { ...previous, [activeLawyerId]: stored?.progress ?? null },
    );
  }, [activeLawyerId]);

  // 新消息或发送状态变化时滚到底部
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ block: 'end' });
  }, [messages.length, sending, activeLawyerId]);

  const handleModelConfigChange = useCallback((next: ModelConfig) => {
    setModelConfig(next);
    try {
      window.localStorage.setItem(MODEL_CONFIG_KEY, JSON.stringify(next));
    } catch {
      setNotice('浏览器存储不可用，模型设置仅在本次页面会话内有效');
    }
  }, []);

  const handleSelectLawyer = useCallback((lawyerId: string) => {
    setActiveLawyerId(lawyerId);
    setError('');
    setNotice('');
  }, []);

  const handleClear = useCallback(() => {
    if (!activeLawyerId) {
      return;
    }
    if (!window.confirm('清除后无法恢复，确定清除当前律师的对话吗？')) {
      return;
    }
    try {
      window.localStorage.removeItem(stateStorageKey(activeLawyerId));
    } catch {
      // 忽略存储异常
    }
    setConversations((previous) => ({ ...previous, [activeLawyerId]: [] }));
    setStates((previous) => ({ ...previous, [activeLawyerId]: createEmptyState() }));
    setProgresses((previous) => ({ ...previous, [activeLawyerId]: null }));
    setError('');
    setNotice('已清除，无法恢复');
  }, [activeLawyerId]);

  const handleSend = useCallback(async () => {
    const text = input.trim();
    if (!text || sending || !activeLawyerId) {
      return;
    }
    if (!modelConfig.base_url.trim() || !modelConfig.api_key.trim() || !modelConfig.model.trim()) {
      setError('请先在「模型设置」中填写 base_url、api_key 与 model');
      setShowSettings(true);
      return;
    }

    const previousState = states[activeLawyerId] ?? createEmptyState();
    const previousMessages = conversations[activeLawyerId] ?? [];
    const userMessage: UiMessage = {
      id: `u-${Date.now()}`,
      role: 'user',
      content: text,
      citations: [],
    };

    setError('');
    setNotice('');
    setInput('');
    setSending(true);
    setConversations((previous) => ({
      ...previous,
      [activeLawyerId]: [...previousMessages, userMessage],
    }));

    try {
      const response = await postChat({
        lawyer_id: activeLawyerId,
        message: text,
        state: previousState,
        model: modelConfig,
      });
      const assistantMessage: UiMessage = {
        id: `a-${Date.now()}`,
        role: 'assistant',
        content: response.reply,
        citations: response.citations,
      };
      const nextMessages = [...previousMessages, userMessage, assistantMessage];
      setConversations((previous) => ({ ...previous, [activeLawyerId]: nextMessages }));
      setStates((previous) => ({ ...previous, [activeLawyerId]: response.state }));
      setProgresses((previous) => ({ ...previous, [activeLawyerId]: response.progress }));
      writeStoredConversation(activeLawyerId, {
        state: response.state,
        messages: nextMessages,
        progress: response.progress,
      });
    } catch (sendError) {
      setError(toUserMessage(sendError, REQUEST_ERROR_MESSAGE));
    } finally {
      setSending(false);
    }
  }, [activeLawyerId, conversations, input, modelConfig, sending, states]);

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void handleSend();
  };

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void handleSend();
    }
  };

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">法</span>
          <div className="brand-text">
            <h1>要件法律咨询</h1>
            <p className="brand-sub">多律师人设 · 法条可溯源 · 服务端无状态</p>
          </div>
        </div>
        <div className="topbar-actions">
          <span className="pill">
            {articleCount === null ? '法条库：未连接' : `法条库：${articleCount} 条`}
          </span>
          <button type="button" className="ghost-button" onClick={() => setShowSettings(true)}>
            模型设置
          </button>
        </div>
      </header>

      <div className="workspace">
        <aside className="panel lawyer-panel">
          <h2>选择律师</h2>
          <div className="lawyer-list">
            {lawyers.map((lawyer) => (
              <LawyerCard
                key={lawyer.id}
                lawyer={lawyer}
                active={lawyer.id === activeLawyerId}
                onSelect={handleSelectLawyer}
              />
            ))}
            {lawyers.length === 0 && !booting ? (
              <p className="muted small">未获取到律师配置，请检查 config/lawyers.yaml</p>
            ) : null}
          </div>
          <p className="muted small">
            人设只影响措辞，不改变法律结论；所有引用均来自法条库原文。
          </p>
        </aside>

        <main className="panel chat-panel">
          <div className="chat-head">
            <div>
              <h2>{activeLawyer ? activeLawyer.name : '未选择律师'}</h2>
              <p className="muted small">
                {activeLawyer ? activeLawyer.tagline : '请先在左栏选择一位律师'}
              </p>
            </div>
            <div className="chat-head-actions">
              <div className="mode-tabs">
                <button
                  type="button"
                  className={mode === 'chat' ? 'mode-tab active' : 'mode-tab'}
                  onClick={() => setMode('chat')}
                >
                  咨询
                </button>
                <button
                  type="button"
                  className={mode === 'review' ? 'mode-tab active' : 'mode-tab'}
                  onClick={() => setMode('review')}
                >
                  合同审查
                </button>
              </div>
              <button type="button" className="ghost-button small" onClick={handleClear}>
                清除对话
              </button>
            </div>
          </div>

          {mode === 'review' ? (
            <ContractReview lawyerId={activeLawyerId || null} model={modelConfig} />
          ) : (
            <>
          <div className="messages">
            {booting ? <p className="muted small">正在连接后端…</p> : null}
            {!booting && articleCount === 0 ? (
              <div className="hint-banner">
                法条库为空，请先在项目根目录运行 python backend/scripts/build_laws.py 导入法条。
              </div>
            ) : null}
            {messages.length === 0 && !booting ? (
              <div className="empty-hint">
                <p>
                  用一句话描述你的情况，例如：<strong>朋友借了我 5 万，快两年了不还</strong>
                </p>
                <p className="muted small">
                  阶段一为最小链路：BM25 检索 + 逐条引用法条原文；要件追问与覆盖面板将在阶段二上线。
                </p>
              </div>
            ) : null}
            {messages.map((message) => (
              <ChatMessage key={message.id} message={message} />
            ))}
            {sending ? <p className="typing">律师正在查阅法条…</p> : null}
            <div ref={messagesEndRef} />
          </div>

          {error ? <div className="alert">{error}</div> : null}
          {notice ? <div className="notice">{notice}</div> : null}

          <form className="composer" onSubmit={handleSubmit}>
            <textarea
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={handleKeyDown}
              placeholder="描述你的问题…（Enter 发送，Shift + Enter 换行）"
              rows={3}
              disabled={sending}
            />
            <button
              type="submit"
              className="primary-button"
              disabled={sending || input.trim().length === 0 || !activeLawyerId}
            >
              {sending ? '思考中…' : '发送'}
            </button>
          </form>
            </>
          )}
        </main>

        <RequirementPanel
          state={activeState}
          progress={progresses[activeLawyerId] ?? null}
        />
      </div>

      <DisclosureFooter />

      {showSettings ? (
        <ModelSettings
          value={modelConfig}
          onChange={handleModelConfigChange}
          onClose={() => setShowSettings(false)}
        />
      ) : null}
    </div>
  );
}
