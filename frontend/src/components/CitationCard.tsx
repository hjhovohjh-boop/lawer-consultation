import { useState } from 'react';

import type { Citation } from '../api/types';

interface CitationCardProps {
  citation: Citation;
}

/** 引用卡片：显示「条号 · 法律名」，点击展开/收起条文原文。 */
export default function CitationCard({ citation }: CitationCardProps) {
  const [open, setOpen] = useState(false);

  return (
    <div className={open ? 'citation-card open' : 'citation-card'}>
      <button
        type="button"
        className="citation-head"
        onClick={() => setOpen((previous) => !previous)}
        aria-expanded={open}
      >
        <span className="citation-title">
          {citation.article} · {citation.law}
        </span>
        <span className="citation-toggle">{open ? '收起原文' : '展开原文'}</span>
      </button>
      <span className="citation-id">{citation.id}</span>
      {open ? <p className="citation-text">{citation.text}</p> : null}
    </div>
  );
}
