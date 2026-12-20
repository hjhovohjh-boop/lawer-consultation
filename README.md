# 法律要件式咨询系统（阶段三 · 要件式咨询 + 合同审查）

多律师人设的中文法律咨询系统：用户自带 OpenAI 兼容模型（base_url / api_key / model），后端用 BM25 检索法条、逐条校验引用，服务端**无状态、不存 Key、不写对话日志**。

与普通法律问答机器人的区别在于**要件式咨询**：系统按案由加载人工编写的要件清单（`config/requirements/*.yaml`），逐项核对事实，缺什么问什么；要件齐全后给正式意见，用户拒绝补充或追问轮数达到上限（至少 6 轮，且不少于要件数 + 1）则给条件式意见。事实抽取交给模型，问什么、什么时候停由代码决定。

命中顺序是**专项清单 → 部门通用模板 → 通用问答**：

- 专项清单：民间借贷纠纷、买卖合同纠纷、违法解除劳动合同、诈骗罪、盗窃罪、加班费、工伤已完整实现；
- 部门通用模板：刑事、劳动、商事、民事各一份，覆盖没有专项清单的常见咨询；
- 都判不出来时退回单轮通用问答。

阶段三新增**合同审查**：上传一份买卖合同（`.txt` / `.docx`，正文 ≤ 2 万字），系统复用同一份买卖合同要件清单逐条核查，输出「条款问题 + 缺失条款 + 总体提示」，每条问题都必须挂在真实法条上。接口为 `POST /api/review`，文件只在内存中解析，不落盘、不入历史。

## 界面截图

咨询对话：律师回复按书面意见排版，结论下方挂法条摘录，可展开原文；右栏是本案的要件核对清单。

![咨询对话与法条引用](docs/screenshots/02-chat-citations.png)

| 首页空态 | 展开法条原文 |
| --- | --- |
| ![首页空态](docs/screenshots/01-home-empty.png) | ![展开法条原文](docs/screenshots/03-citation-expanded.png) |

| 合同审查 | 模型设置 |
| --- | --- |
| ![合同审查](docs/screenshots/04-contract-review.png) | ![模型设置](docs/screenshots/05-model-settings.png) |

移动端（390px 宽）：律师名册横向滚动，对话头与操作区上下堆叠。

<p>
  <img src="docs/screenshots/06-mobile.png" width="300" alt="移动端视图">
</p>

> 截图中的对话为演示数据，法条摘录来自本地法条库；实际效果取决于你导入的法条与模型。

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

覆盖：法条解析与中文条号、BM25 检索与失效过滤、口语查询扩展与案由加权、要件状态流转（known / conflicting / skipped）、抽取原话证据校验、回答模式判定、引用校验（含幻觉剔除）、`/api/chat` 全链路（假模型，不产生网络请求）。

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

## 已知限制（阶段二）

- 专项清单共七份：民间借贷纠纷、买卖合同纠纷、违法解除劳动合同、诈骗罪、盗窃罪、加班费、工伤；其他问题由刑事 / 劳动 / 商事 / 民事四份通用模板兜底，比专项清单粗，只覆盖构成要件层面。
- 买卖合同清单按合同生命周期（成立 → 质量 → 交付 → 付款 → 违约 → 责任 → 时效）排列，合同审查按同一顺序逐项检查条款。
- 合同审查目前只支持买卖合同，其他类型会被明确拒绝；扫描件（图片 / PDF）需先转成文字版。
- 四份通用模板按关键词判定部门，关键词之外的问法可能判不出部门，此时退回单轮通用问答。
- 追问时系统仍由代码决定问哪个要件，但问句交给律师人设改写（`prompts/phrasing.md`）；改写失败、超长或夹带引用标记时自动退回模板原句。每轮追问因此多一次模型调用（约 500-800 token），正式意见轮不受影响。
- 未实现 `/api/classify` 与 `route_hint`（选错律师提示），属阶段四。
- 会话与模型配置只存在浏览器 `localStorage`（`lca_state_<lawyer_id>`、`lca_model_config`，含 Key 明文），清除对话即彻底删除。
- 引用校验以本轮交给模型的候选法条为白名单（含要件清单里的必选条文），不在候选集的 `[[id]]` 标记会被剔除并记入 `debug.hallucinated`。
- 调试接口 `GET /api/laws/search?q=` 的查询串会进入 uvicorn access log；公网部署前请加 `--no-access-log` 或改用 POST。
- 未做鉴权与限流，请勿直接暴露到公网。

## 声明

**隐私说明：** 对话记录只保存在你的浏览器本地，可随时一键清除；服务端不存储你的任何内容。你的问题会发送给你自行配置的模型服务商处理，适用其隐私政策。

**免责声明：** 本系统输出仅供学习与研究，不构成法律意见；涉及具体纠纷请咨询执业律师。

角色命名致敬《风骚律师》（Better Call Saul），非官方授权，与剧集及其权利人无关。

## License

[MIT](LICENSE)
