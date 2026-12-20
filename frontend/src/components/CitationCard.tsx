import { useState } from 'react';

import type { Citation } from '../api/types';

interface CitationCardProps {
  citation: Citation;
}

/**
 * 法条摘录：条号 + 法律名 + 条文原文，默认显示两行，可展开全文。
 * 条号用衬线体、法条库编号用等宽体，便于和原文对照。
 */
export default function CitationCard({ citation }: CitationCardProps) {
  const [open, setOpen] = useState(false);

  return (
    <div className="excerpt">
      <button
        type="button"
        className="excerpt-head"
        onClick={() => setOpen((previous) => !previous)}
        aria-expanded={open}
      >
        <span className="excerpt-cite">
          <span className="excerpt-article">{citation.article}</span>
          <span className="excerpt-law">{citation.law}</span>
        </span>
        <span className="excerpt-toggle">{open ? '收起原文' : '展开原文'}</span>
      </button>
      <p className={open ? 'excerpt-text open' : 'excerpt-text'}>{citation.text}</p>
      <span className="excerpt-id">{citation.id}</span>
    </div>
  );
}
