import type { UiMessage } from '../api/types';
import CitationCard from './CitationCard';

interface ChatMessageProps {
  message: UiMessage;
}

/** 一条对话气泡；助手消息下方按需挂引用卡片。 */
export default function ChatMessage({ message }: ChatMessageProps) {
  const isUser = message.role === 'user';

  return (
    <div className={isUser ? 'message user' : 'message assistant'}>
      <span className="message-role">{isUser ? '你' : '律师'}</span>
      <div className="bubble">
        <p className="bubble-text">{message.content}</p>
        {!isUser && message.citations.length > 0 ? (
          <div className="citations">
            <p className="citations-label">引用法条（{message.citations.length}）</p>
            {message.citations.map((citation) => (
              <CitationCard key={`${message.id}-${citation.id}`} citation={citation} />
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}
