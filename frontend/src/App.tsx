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

  const messagesRef = useRef<HTMLDivElement | null>(null);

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

  // 新消息或发送状态变化时只滚对话区，避免整页跟着跳
  useEffect(() => {
    const container = messagesRef.current;
    if (container) {
      container.scrollTop = container.scrollHeight;
    }
  }, [messages.length, sending, activeLawyerId, mode]);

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

  const corpusOff = articleCount === 0;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-seal" aria-hidden="true">
            法
          </span>
          <span className="brand-name">要件法律咨询</span>
        </div>
        <div className="topbar-right">
          <span className={corpusOff || articleCount === null ? 'corpus is-off' : 'corpus'}>
            <span className="dot" aria-hidden="true" />
            {articleCount === null ? (
              '法条库未连接'
            ) : (
              <>
                法条库 <span className="num">{articleCount.toLocaleString('zh-CN')}</span> 条
              </>
            )}
          </span>
          <button type="button" className="btn-ghost" onClick={() => setShowSettings(true)}>
            模型设置
          </button>
        </div>
      </header>

      <div className="stage">
        <div className="workspace">
          <aside className="col col-roster">
            <h2 className="label">选择律师</h2>
            <div className="roster">
              {lawyers.map((lawyer) => (
                <LawyerCard
                  key={lawyer.id}
                  lawyer={lawyer}
                  active={lawyer.id === activeLawyerId}
                  onSelect={handleSelectLawyer}
                />
              ))}
              {lawyers.length === 0 && !booting ? (
                <p className="req-empty">未读取到律师配置，请检查 config/lawyers.yaml</p>
              ) : null}
            </div>
            <p className="col-note">
              人设只影响措辞，不改变法律结论；所有引用均来自法条库原文。
            </p>
          </aside>

          <main className="col col-chat">
            <div className="chat-head">
              <div className="chat-who">
                <h2>{activeLawyer ? activeLawyer.name : '未选择律师'}</h2>
                <p className="chat-tagline">
                  {activeLawyer ? activeLawyer.tagline : '请先在左栏选择一位律师'}
                </p>
              </div>
              <div className="chat-tools">
                <div className="segmented" role="tablist" aria-label="工作模式">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={mode === 'chat'}
                    className={mode === 'chat' ? 'active' : undefined}
                    onClick={() => setMode('chat')}
                  >
                    咨询
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={mode === 'review'}
                    className={mode === 'review' ? 'active' : undefined}
                    onClick={() => setMode('review')}
                  >
                    合同审查
                  </button>
                </div>
                {mode === 'chat' ? (
                  <button type="button" className="btn-text" onClick={handleClear}>
                    清除对话
                  </button>
                ) : null}
              </div>
            </div>

            {mode === 'review' ? (
              <ContractReview lawyerId={activeLawyerId || null} model={modelConfig} />
            ) : (
              <>
                <div
                  ref={messagesRef}
                  className={messages.length === 0 ? 'messages messages-empty' : 'messages'}
                >
                  {booting ? <p className="typing">正在连接后端…</p> : null}
                  {messages.length === 0 && !booting ? (
                    <div className="chat-empty">
                      <p className="chat-empty-lead">先说你遇到的麻烦，一句话就够</p>
                      <p className="chat-empty-eg">朋友借了我 5 万，快两年了不还</p>
                      <ol className="steps">
                        <li>
                          <span className="step-n">01</span>
                          <span className="step-t">补齐要件</span>
                          <span className="step-d">缺哪一项，律师逐项追问</span>
                        </li>
                        <li>
                          <span className="step-n">02</span>
                          <span className="step-t">对照法条</span>
                          <span className="step-d">每条结论都引法条原文，可展开核对</span>
                        </li>
                        <li>
                          <span className="step-n">03</span>
                          <span className="step-t">给出意见</span>
                          <span className="step-d">要件齐了给正式意见，不齐给条件式意见</span>
                        </li>
                      </ol>
                    </div>
                  ) : null}
                  {messages.map((message) => (
                    <ChatMessage key={message.id} message={message} />
                  ))}
                  {sending ? <p className="typing">律师正在查阅法条…</p> : null}
                </div>

                {corpusOff ? (
                  <div className="hint-banner">
                    法条库为空，先在项目根目录运行 python backend/scripts/build_laws.py 导入法条
                  </div>
                ) : null}
                {error ? <div className="alert">{error}</div> : null}
                {notice ? <div className="notice">{notice}</div> : null}

                <form className="composer" onSubmit={handleSubmit}>
                  <div className="composer-box">
                    <textarea
                      value={input}
                      onChange={(event) => setInput(event.target.value)}
                      onKeyDown={handleKeyDown}
                      placeholder="描述你的情况"
                      rows={2}
                      disabled={sending}
                      aria-label="输入你的问题"
                    />
                    <div className="composer-foot">
                      <span className="hint">Enter 发送 · Shift + Enter 换行</span>
                      <button
                        type="submit"
                        className="btn-primary"
                        disabled={sending || input.trim().length === 0 || !activeLawyerId}
                      >
                        {sending ? '发送中' : '发送'}
                      </button>
                    </div>
                  </div>
                </form>
              </>
            )}
          </main>

          <RequirementPanel state={activeState} progress={progresses[activeLawyerId] ?? null} />
        </div>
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
