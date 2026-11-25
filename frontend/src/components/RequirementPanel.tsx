import type { ChatState } from '../api/types';

interface RequirementPanelProps {
  state: ChatState;
}

/**
 * 右栏要件面板：阶段一仅占位，不展示任何假数据。
 * 阶段二接入要件清单与状态机后，这里改为逐要件一行 + 覆盖率进度条。
 */
export default function RequirementPanel({ state }: RequirementPanelProps) {
  const registered = Object.keys(state.req_status).length;

  return (
    <aside className="panel requirement-panel">
      <h2>要件进度</h2>
      <p className="placeholder">要件清单将在阶段二上线</p>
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
          <dt>已登记要件</dt>
          <dd>{registered}</dd>
        </div>
      </dl>
      <p className="muted small">
        阶段一不含事实抽取与要件状态机，以上数值为客户端原样回传的透传值，不代表法律判断。
      </p>
    </aside>
  );
}
