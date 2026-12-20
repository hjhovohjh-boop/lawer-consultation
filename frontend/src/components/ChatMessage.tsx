import type { UiMessage } from '../api/types';
import CitationCard from './CitationCard';

interface ChatMessageProps {
  message: UiMessage;
}

/**
 * 一轮对话：用户发言是右对齐的批注块，律师回复按书面意见排版，
 * 引用法条以摘录卡片挂在回复下方。
 */
export default function ChatMessage({ message }: ChatMessageProps) {
  if (message.role === 'user') {
    return (
      <div className="turn turn-user">
        <div className="user-block">
          <p className="user-text">{message.content}</p>
        </div>
      </div>
    );
  }

  return (
    <article className="turn turn-lawyer">
      <p className="turn-label">律师</p>
      <p className="answer">{message.content}</p>
      {message.citations.length > 0 ? (
        <div className="excerpts">
          <p className="excerpts-label">
            引用法条 <span className="num">{message.citations.length}</span>
          </p>
          {message.citations.map((citation) => (
            <CitationCard key={`${message.id}-${citation.id}`} citation={citation} />
          ))}
        </div>
      ) : null}
    </article>
  );
}
