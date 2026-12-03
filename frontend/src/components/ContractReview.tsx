import { useCallback, useRef, useState } from 'react';
import type { ChangeEvent } from 'react';

import { reviewContract } from '../api/client';
import type { ModelConfig, ReviewResponse } from '../api/types';

const RISK_LABEL: Record<string, string> = {
  high: '高风险',
  medium: '中风险',
  low: '低风险',
};

const ACCEPTED_SUFFIXES = ['.txt', '.md', '.docx'];
const MAX_FILE_BYTES = 5 * 1024 * 1024;

interface Props {
  lawyerId: string | null;
  model: ModelConfig;
}

/** 把文件读成 base64（去掉 data URL 前缀），只在前端内存中处理。 */
function readAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === 'string' ? reader.result : '';
      const comma = result.indexOf(',');
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.onerror = () => reject(new Error('文件读取失败，请重试'));
    reader.readAsDataURL(file);
  });
}

function suffixOf(name: string): string {
  const index = name.lastIndexOf('.');
  return index >= 0 ? name.slice(index).toLowerCase() : '';
}

export default function ContractReview({ lawyerId, model }: Props) {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<ReviewResponse | null>(null);
  const [error, setError] = useState('');
  const [sending, setSending] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  const handlePick = useCallback((event: ChangeEvent<HTMLInputElement>) => {
    const picked = event.target.files?.[0] ?? null;
    setResult(null);
    setError('');
    if (!picked) {
      setFile(null);
      return;
    }
    if (!ACCEPTED_SUFFIXES.includes(suffixOf(picked.name))) {
      setFile(null);
      setError('只支持 .txt 与 .docx 格式，扫描件请先转成文字版');
      return;
    }
    if (picked.size > MAX_FILE_BYTES) {
      setFile(null);
      setError('文件不能超过 5MB');
      return;
    }
    setFile(picked);
  }, []);

  const handleSubmit = useCallback(async () => {
    if (!file || !lawyerId || sending) {
      return;
    }
    setSending(true);
    setError('');
    try {
      const content = await readAsBase64(file);
      const response = await reviewContract({
        lawyer_id: lawyerId,
        filename: file.name,
        content_b64: content,
        model,
      });
      setResult(response);
    } catch (caught) {
      setResult(null);
      setError(caught instanceof Error ? caught.message : '审查失败，请稍后重试');
    } finally {
      setSending(false);
    }
  }, [file, lawyerId, model, sending]);

  return (
    <div className="review-panel">
      <div className="review-intro">
        <h3>买卖合同审查</h3>
        <p className="muted small">
          上传一份买卖合同（.txt / .docx，正文不超过 2 万字），系统按要件清单逐条核查，
          指出缺失条款、权责失衡与表述风险，每条问题都标注法律依据。
        </p>
        <p className="muted small">
          你上传的合同不会保存在服务器上，只在本轮处理中读取。
        </p>
      </div>

      <div className="review-actions">
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPTED_SUFFIXES.join(',')}
          onChange={handlePick}
          className="file-input"
        />
        <button
          type="button"
          className="primary-button"
          onClick={handleSubmit}
          disabled={!file || sending || !lawyerId}
        >
          {sending ? '审查中…' : '开始审查'}
        </button>
        {file ? <span className="muted small">已选择：{file.name}</span> : null}
      </div>

      {error ? <div className="alert">{error}</div> : null}
      {sending ? <p className="typing">正在逐条核对条款与法条…</p> : null}

      {result ? (
        <div className="review-result">
          <div className="review-summary">
            <strong>{result.contract_type}</strong>
            <span className="muted small">
              共 {result.debug.clauses} 条条款 · {result.debug.chars} 字
            </span>
          </div>
          {result.debug.truncated ? (
            <div className="hint-banner">
              合同超过 2 万字，已按条款边界截断，仅审查了前面部分。
            </div>
          ) : null}
          <p className="review-overview">{result.summary}</p>

          {result.findings.length > 0 ? (
            <section>
              <h4>条款问题（{result.findings.length}）</h4>
              <ul className="review-list">
                {result.findings.map((item, index) => (
                  <li key={`${item.clause}-${index}`} className={`review-item risk-${item.risk}`}>
                    <div className="review-item-head">
                      <span className="review-clause">{item.clause}</span>
                      <span className={`risk-badge risk-${item.risk}`}>
                        {RISK_LABEL[item.risk] ?? item.risk}
                      </span>
                    </div>
                    <p className="review-issue">{item.issue}</p>
                    {item.suggestion ? (
                      <p className="review-suggestion">建议：{item.suggestion}</p>
                    ) : null}
                    <p className="review-basis muted small">
                      依据：{item.legal_basis.join('、')}
                    </p>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          {result.missing.length > 0 ? (
            <section>
              <h4>缺失的必备条款（{result.missing.length}）</h4>
              <ul className="review-list">
                {result.missing.map((item) => (
                  <li key={item.req_id} className="review-item risk-medium">
                    <p className="review-issue">{item.item}</p>
                    {item.impact ? (
                      <p className="review-suggestion">影响：{item.impact}</p>
                    ) : null}
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          {result.findings.length === 0 && result.missing.length === 0 ? (
            <p className="muted small">未发现有明确法律依据的问题。</p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
