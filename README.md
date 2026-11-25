# 法律要件式咨询系统（阶段一 · 最小链路）

多律师人设的中文法律咨询系统：用户自带 OpenAI 兼容模型（base_url / api_key / model），后端用 BM25 检索法条、逐条校验引用，服务端**无状态、不存 Key、不写对话日志**。当前为阶段一（法条库 → BM25 检索 → 无状态模型转发 → 端到端问答），要件清单与追问状态机在阶段二实现。

## 快速开始（三步）

后端需要 Python 3.11+（推荐 3.12），前端需要 Node 18+。

1. 安装后端依赖：

   ```bash
   python -m pip install -r backend/requirements.txt
   ```

   > 只有需要解析 PDF 法条文件时，才装可选依赖：`python -m pip install -r backend/requirements-optional.txt`

2. 导入法条（仓库自带 20 条民法典示例，可直接演示）：

   ```bash
   python backend/scripts/build_laws.py --raw data/sample --out data/laws
   ```

   使用自己的法条时，把原文放进 `data/raw/`，执行 `python backend/scripts/build_laws.py`（去掉 `--raw data/sample`）。

3. 启动后端与前端（两个终端）：

   ```bash
   cd backend && python -m uvicorn app.main:app --port 8000
   ```

   ```bash
   cd frontend && npm install && npm run dev
   ```

   打开 <http://localhost:5173>。

在页面右上角「模型设置」里填 `base_url`、`api_key`、`model`（也可点 5 个预设模板自动填写地址与模型名），然后即可对话。模型名会随厂商更新，若提示「模型不存在」，请按服务商文档改成当前可用的模型名。

## 运行测试

```bash
python -m pip install -r backend/requirements-dev.txt
cd backend && python -m pytest tests -q
```

覆盖：法条解析与中文条号、BM25 检索与失效过滤、引用校验（含幻觉剔除）、`/api/chat` 全链路（假模型，不产生网络请求）。

## 配置

复制 `.env.example` 为仓库根目录的 `.env`，后端启动时自动加载（python-dotenv）：

- `LAW_DIR`：法条库目录，默认 `data/laws`
- `CORS_ORIGINS`：允许跨域的前端地址
- `LLM_TIMEOUT_SECONDS`：单次模型调用超时，默认 30 秒
- `LOG_LEVEL`：日志级别

## 数据来源

- 法条原文来自**国家法律法规数据库**（<https://flk.npc.gov.cn/>），由使用者人工下载 Word / PDF / TXT 后放入 `data/raw/`，再用 `backend/scripts/build_laws.py` 离线解析为 `data/laws/*.jsonl`。
- 仓库内 `data/sample/` 附有 20 条《民法典》示例条文，仅用于开箱演示，**不是完整法条库**。
- 仓库**不附带**任何法条数据文件：`data/laws/*.jsonl` 已在 `.gitignore` 中忽略，请自行导入。原始文件的「法律全称 / 简称」映射优先读取可选的 `data/raw/manifest.yaml`，缺省用文件名 + 内置映射表推断。
- 条文仅供学习研究，以官方现行有效文本为准。

## 已知限制（阶段一）

- 未实现 `/api/classify`、`route_hint`（选错律师提示）与要件状态机：`state.req_status` 原样透传，`debug.mode` 固定为 `answer`，`coverage` 为 `null`。
- 右栏要件面板仅为占位，无假数据。
- 会话与模型配置只存在浏览器 `localStorage`（`lca_state_<lawyer_id>`、`lca_model_config`，含 Key 明文），清除对话即彻底删除。
- 引用校验以喂给模型的 Top 5 候选为白名单，不在候选集的 `[[id]]` 标记会被剔除并记入 `debug.hallucinated`。
- 调试接口 `GET /api/laws/search?q=` 的查询串会进入 uvicorn access log；公网部署前请加 `--no-access-log` 或改用 POST。
- 未做鉴权与限流，请勿直接暴露到公网。

## 声明

**隐私说明：** 对话记录只保存在你的浏览器本地，可随时一键清除；服务端不存储你的任何内容。你的问题会发送给你自行配置的模型服务商处理，适用其隐私政策。

**免责声明：** 本系统输出仅供学习与研究，不构成法律意见；涉及具体纠纷请咨询执业律师。

角色命名致敬《风骚律师》（Better Call Saul），非官方授权，与剧集及其权利人无关。

## License

[MIT](LICENSE)
