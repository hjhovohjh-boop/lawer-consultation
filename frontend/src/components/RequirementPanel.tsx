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
 * 右栏要件面板：显示本案由的要件清单与确认进度。
 * 数据来自后端 `progress` 字段，前端不做任何法律判断。
 */
export default function RequirementPanel({ state, progress }: RequirementPanelProps) {
  const known = Object.values(state.req_status).filter((value) => value === 'known').length;
  const percent = progress ? Math.round(progress.coverage * 100) : 0;

  return (
    <aside className="panel requirement-panel">
      <h2>要件进度</h2>

      {progress ? (
        <>
          <div className="progress-head">
            <span>{progress.display_name}</span>
            <span className="muted small">{percent}%</span>
          </div>
          <div
            className="progress-track"
            role="progressbar"
            aria-valuenow={percent}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div className="progress-fill" style={{ width: `${percent}%` }} />
          </div>
          <ul className="req-list">
            {progress.items.map((item) => (
              <li key={item.id} className={`req-item req-${item.status}`}>
                <div className="req-line">
                  <span className="req-name">{item.name}</span>
                  <span className="req-status">{STATUS_LABEL[item.status] ?? item.status}</span>
                </div>
                {item.value ? <p className="req-value">{item.value}</p> : null}
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="placeholder">说清案情后，这里会显示该案由的要件清单</p>
      )}

      <dl className="meta-list">
        <div>
          <dt>当前案由</dt>
          <dd>{state.case_type ?? '未识别'}</dd>
        </div>
        <div>
          <dt>已完成轮数</dt>
          <dd>{state.round}</dd>
        </div>
        <div>
          <dt>已确认要件</dt>
          <dd>{known}</dd>
        </div>
      </dl>

      <p className="muted small">
        要件状态只表示信息是否已确认，不代表法律判断；结论以律师回复与法条原文为准。
      </p>
    </aside>
  );
}
