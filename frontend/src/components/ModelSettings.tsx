import type { ModelConfig } from '../api/types';

interface ModelSettingsProps {
  value: ModelConfig;
  onChange: (next: ModelConfig) => void;
  onClose: () => void;
}

interface Preset {
  label: string;
  baseUrl: string;
  model: string;
}

/** 预设模板只填 base_url 与模型名，绝不包含任何 Key。 */
const PRESETS: Preset[] = [
  { label: 'DeepSeek', baseUrl: 'https://api.deepseek.com', model: 'deepseek-v4-flash' },
  { label: '通义千问', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode', model: 'qwen-plus' },
  { label: '智谱 GLM', baseUrl: 'https://open.bigmodel.cn/api/paas/v4', model: 'glm-4-plus' },
  { label: 'Kimi', baseUrl: 'https://api.moonshot.cn', model: 'moonshot-v1-8k' },
  { label: 'OpenRouter', baseUrl: 'https://openrouter.ai/api', model: 'openai/gpt-4o-mini' },
];

/** 模型设置弹窗：base_url / api_key / model / temperature + 5 个预设。 */
export default function ModelSettings({ value, onChange, onClose }: ModelSettingsProps) {
  const patch = (partial: Partial<ModelConfig>) => {
    onChange({ ...value, ...partial });
  };

  return (
    <div className="modal-mask" role="dialog" aria-modal="true" aria-labelledby="model-settings-title">
      <div className="modal">
        <div className="modal-head">
          <h2 id="model-settings-title">模型设置</h2>
          <button type="button" className="ghost-button small" onClick={onClose}>
            关闭
          </button>
        </div>

        <p className="muted small">
          只需支持 OpenAI 兼容协议 <code>/v1/chat/completions</code>。Key 只保存在本机浏览器
          <code>localStorage</code>，并随每次对话直接发送给你选择的服务商；服务端不保存、不记录。
        </p>

        <div className="preset-row">
          {PRESETS.map((preset) => (
            <button
              key={preset.label}
              type="button"
              className="preset-button"
              onClick={() => patch({ base_url: preset.baseUrl, model: preset.model })}
            >
              {preset.label}
            </button>
          ))}
        </div>

        <label className="field">
          <span className="field-label">base_url</span>
          <input
            type="text"
            value={value.base_url}
            placeholder="例如 https://api.deepseek.com"
            onChange={(event) => patch({ base_url: event.target.value })}
            spellCheck={false}
            autoComplete="off"
          />
        </label>

        <label className="field">
          <span className="field-label">api_key</span>
          <input
            type="password"
            value={value.api_key}
            placeholder="sk-..."
            onChange={(event) => patch({ api_key: event.target.value })}
            spellCheck={false}
            autoComplete="off"
          />
        </label>

        <label className="field">
          <span className="field-label">model</span>
          <input
            type="text"
            value={value.model}
            placeholder="例如 deepseek-v4-flash"
            onChange={(event) => patch({ model: event.target.value })}
            spellCheck={false}
            autoComplete="off"
          />
        </label>

        <label className="field">
          <span className="field-label">temperature（0 ~ 2）</span>
          <input
            type="number"
            min={0}
            max={2}
            step={0.1}
            value={value.temperature}
            onChange={(event) => {
              const raw = event.target.value;
              const parsed = Number(raw);
              patch({ temperature: raw !== '' && Number.isFinite(parsed) ? parsed : 0.3 });
            }}
          />
        </label>

        <p className="muted small">
          未填写 temperature 时后端按 0.3 处理。切换预设只会覆盖 base_url 与 model，不会改动你的 Key。
          模型名会随厂商更新，若提示「模型不存在」，请按服务商文档改成当前可用的模型名。
        </p>
      </div>
    </div>
  );
}
