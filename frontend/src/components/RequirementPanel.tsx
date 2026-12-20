import type { ChatState, RequirementProgress } from '../api/types';

interface RequirementPanelProps {
  state: ChatState;
  progress: RequirementProgress | null;
}

const STATUS_LABEL: Record<string, string> = {
  known: '已确认',
  conflicting: '待澄清',
  skipped: '未提供',
  unknown: '待补充',
};

/**
 * 右栏要件核对：本案由的要件清单与确认进度。
 * 数据来自后端 `progress` 字段，前端不做任何法律判断。
 */
export default function RequirementPanel({ state, progress }: RequirementPanelProps) {
  const known = progress
    ? progress.items.filter((item) => item.status === 'known').length
    : Object.values(state.req_status).filter((value) => value === 'known').length;
  const total = progress ? progress.items.length : 0;
  const percent = progress ? Math.round(progress.coverage * 100) : 0;
  const caseName = progress?.display_name ?? state.case_type ?? '未识别';

  return (
    <aside className="col col-req">
      <h2 className="label">要件进度</h2>

      <div className="req-head">
        <span className="req-case">{caseName}</span>
      </div>
      <p className="req-meta">
        {!progress && state.round === 0 ? (
          '尚未开始'
        ) : (
          <>
            第 <span className="num">{state.round}</span> 轮 ·{' '}
            {total > 0 ? (
              <>
                已确认 <span className="num">{known}</span> / <span className="num">{total}</span> 项
              </>
            ) : (
              <>
                已确认 <span className="num">{known}</span> 项
              </>
            )}
          </>
        )}
      </p>

      <div
        className="meter"
        role="progressbar"
        aria-valuenow={percent}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-label="要件确认进度"
      >
        <span style={{ transform: `scaleX(${percent / 100})` }} />
      </div>

      {progress ? (
        <ul className="checklist">
          {progress.items.map((item) => (
            <li key={item.id} className={`check-row is-${item.status}`}>
              <span className="check-dot" aria-hidden="true" />
              <span className="check-body">
                <span className="check-line">
                  <span className="check-name">{item.name}</span>
                  <span className="check-status">{STATUS_LABEL[item.status] ?? item.status}</span>
                </span>
                {item.value ? <span className="check-value">{item.value}</span> : null}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="req-empty">说清案情后，这里会列出该案由的要件清单</p>
      )}

      <p className="col-note">
        要件状态只表示信息是否已确认，不代表法律判断；结论以律师回复与法条原文为准。
      </p>
    </aside>
  );
}
