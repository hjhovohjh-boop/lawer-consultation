"""API 数据模型（pydantic v2），前后端字段以此为准。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class HistoryMessage(BaseModel):
    """一条历史对话消息。"""

    model_config = ConfigDict(extra="ignore")

    role: Literal["user", "assistant"] = Field(..., description="消息角色")
    content: str = Field(default="", description="消息正文")


class ConflictItem(BaseModel):
    """用户前后说法矛盾的一条记录。"""

    model_config = ConfigDict(extra="ignore")

    req_id: str = Field(..., description="要件 id")
    previous: str = Field(default="", description="此前登记的说法")
    current: str = Field(default="", description="本轮的说法")


class ChatState(BaseModel):
    """客户端持有并每轮回传的会话状态（服务端不落库）。"""

    model_config = ConfigDict(extra="ignore")

    case_type: str | None = Field(default=None, description="案由，由案由初判写入")
    round: int = Field(default=0, ge=0, description="已完成的对话轮数")
    facts: dict[str, Any] = Field(default_factory=dict, description="要件 id → 用户陈述")
    req_status: dict[str, str] = Field(default_factory=dict, description="要件状态：unknown/known/conflicting/skipped")
    last_asked: str | None = Field(default=None, description="上一轮追问的要件 id")
    ask_counts: dict[str, int] = Field(
        default_factory=dict, description="要件 id → 已追问次数，问满上限即标为说不清"
    )
    conflicts: list[ConflictItem] = Field(default_factory=list, description="待澄清的矛盾")
    history: list[HistoryMessage] = Field(default_factory=list, description="最近若干轮对话")


class ModelConfig(BaseModel):
    """用户自带的 OpenAI 兼容模型配置。

    `api_key` 只在单次请求的内存中使用，禁止写入文件、日志或异常信息。
    """

    model_config = ConfigDict(extra="ignore")

    base_url: str = Field(..., min_length=1, description="模型服务基地址，如 https://api.deepseek.com")
    api_key: str = Field(..., min_length=1, repr=False, description="模型密钥，仅在内存中使用")
    model: str = Field(..., min_length=1, description="模型名，如 deepseek-v4-flash")
    temperature: float = Field(default=0.3, ge=0.0, le=2.0, description="采样温度")

    @field_validator("base_url", "api_key", "model")
    @classmethod
    def _strip(cls, value: str) -> str:
        """去掉首尾空白，避免用户复制粘贴带入空格。"""
        return value.strip()

    def __repr__(self) -> str:
        """安全 repr：绝不输出密钥。"""
        return (
            "ModelConfig("
            f"base_url={self.base_url!r}, api_key='***', "
            f"model={self.model!r}, temperature={self.temperature})"
        )

    __str__ = __repr__


class ChatRequest(BaseModel):
    """POST /api/chat 请求体。"""

    model_config = ConfigDict(extra="ignore")

    lawyer_id: str = Field(..., min_length=1, description="律师 id：saul / chuck / kim")
    message: str = Field(..., description="用户最新一句话")
    state: ChatState = Field(default_factory=ChatState, description="客户端状态")
    model: ModelConfig = Field(..., description="模型配置")


class Citation(BaseModel):
    """已通过后端校验的法条引用。"""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="法条 id，如 民法典-667")
    law: str = Field(..., description="法律全称")
    article: str = Field(..., description="中文条号，如 第六百六十七条")
    text: str = Field(..., description="条文原文")


class RouteHint(BaseModel):
    """选错律师时的提示，阶段一恒为 None。"""

    model_config = ConfigDict(extra="ignore")

    domain: str = Field(..., description="检测到的领域")
    suggested_lawyer_id: str = Field(..., description="建议的律师 id")
    suggested_lawyer_name: str = Field(..., description="建议的律师名")
    message: str = Field(..., description="由当前律师第一人称说出的提示")


class DebugInfo(BaseModel):
    """调试信息，只含 id 与计数，不含用户正文。"""

    model_config = ConfigDict(extra="ignore")

    domain: str | None = Field(default=None, description="案由初判结果，未识别为 None")
    retrieved: list[str] = Field(default_factory=list, description="BM25 召回的 id（最多 15 条）")
    reranked: list[str] = Field(default_factory=list, description="重排后交给模型的 id（最多 10 条）")
    extraction: dict[str, Any] = Field(
        default_factory=lambda: {"updates": []}, description="事实抽取结果，阶段一固定空"
    )
    coverage: float | None = Field(default=None, description="要件覆盖率，阶段一为 None")
    mode: str = Field(default="answer", description="回答模式，阶段一固定 answer")
    rerank_fallback: bool = Field(default=False, description="重排是否降级为 BM25 前 5")
    hallucinated: list[str] = Field(default_factory=list, description="未通过校验、被判为幻觉的引用标记")


class ProgressItem(BaseModel):
    """要件面板的一行。"""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="要件 id")
    name: str = Field(..., description="要件中文名")
    status: str = Field(..., description="unknown / known / conflicting / skipped")
    value: str = Field(default="", description="已登记的用户陈述")


class RequirementProgress(BaseModel):
    """右栏要件进度（前端直接渲染，不参与法律判断）。"""

    model_config = ConfigDict(extra="ignore")

    case_type: str = Field(..., description="案由")
    display_name: str = Field(..., description="案由展示名")
    coverage: float = Field(..., description="已知要件占比，0～1")
    items: list[ProgressItem] = Field(default_factory=list, description="逐要件状态")


class ChatResponse(BaseModel):
    """POST /api/chat 响应体。"""

    model_config = ConfigDict(extra="ignore")

    reply: str = Field(..., description="律师回复正文（已剔除非法引用标记）")
    citations: list[Citation] = Field(default_factory=list, description="通过校验的引用")
    state: ChatState = Field(..., description="更新后的状态，客户端需完整回传")
    route_hint: RouteHint | None = Field(default=None, description="选错律师提示，阶段四接入")
    progress: RequirementProgress | None = Field(default=None, description="要件进度，无清单时为 None")
    debug: DebugInfo = Field(default_factory=DebugInfo, description="调试信息")


class RetrievedArticle(BaseModel):
    """一条检索命中结果。"""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="法条 id")
    law: str = Field(..., description="法律全称")
    article: str = Field(..., description="中文条号")
    text: str = Field(..., description="条文原文")
    score: float = Field(default=0.0, description="相关性得分，跨查询不可比较")


class SearchResponse(BaseModel):
    """GET /api/laws/search 响应体。"""

    model_config = ConfigDict(extra="ignore")

    query: str = Field(..., description="原始查询串")
    count: int = Field(default=0, description="命中条数")
    results: list[RetrievedArticle] = Field(default_factory=list, description="命中法条")


class HealthResponse(BaseModel):
    """GET /api/health 响应体。"""

    model_config = ConfigDict(extra="ignore")

    status: str = Field(default="ok", description="服务状态")
    articles: int = Field(default=0, description="法条总数")
    laws: int = Field(default=0, description="法律部数")
    version: str = Field(default="", description="版本号")


class Lawyer(BaseModel):
    """律师人设配置，不含任何密钥字段。"""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="律师 id")
    name: str = Field(..., description="角色名")
    domain: list[str] = Field(default_factory=list, description="领域（案由）")
    tagline: str = Field(default="", description="一句话介绍")
    style_samples: list[str] = Field(default_factory=list, description="风格样例（few-shot）")
    card_image: str | None = Field(default=None, description="名片图片地址，可为空")


class ReviewRequest(BaseModel):
    """POST /api/review 请求体：合同内容以 base64 传输，服务端只在内存中解析。"""

    model_config = ConfigDict(extra="ignore")

    lawyer_id: str = Field(..., description="使用哪位律师的人设")
    filename: str = Field(..., min_length=1, max_length=200, description="原始文件名，用于判断格式")
    content_b64: str = Field(..., min_length=1, description="文件内容的 base64（不含 data URL 前缀）")
    model: ModelConfig = Field(..., description="用户自带的模型配置")


class ReviewFinding(BaseModel):
    """一条合同问题。`legal_basis` 已过白名单校验，一定是真实条文。"""

    model_config = ConfigDict(extra="ignore")

    clause: str = Field(..., description="条款号，如 第三条")
    req_id: str = Field(default="", description="关联的要件 id，可为空")
    issue: str = Field(..., description="问题描述")
    risk: Literal["high", "medium", "low"] = Field(default="medium", description="风险等级")
    legal_basis: list[str] = Field(default_factory=list, description="法条 id 列表")
    suggestion: str = Field(default="", description="修改建议")


class ReviewMissing(BaseModel):
    """合同完全缺失的必备条款。"""

    model_config = ConfigDict(extra="ignore")

    req_id: str = Field(..., description="要件 id")
    item: str = Field(..., description="要件名称，由后端按清单补全")
    impact: str = Field(default="", description="缺失的影响")


class ReviewDebug(BaseModel):
    """审查过程的调试信息，便于定位是解析问题还是模型问题。"""

    model_config = ConfigDict(extra="ignore")

    chars: int = Field(default=0, description="实际审查的正文字数")
    clauses: int = Field(default=0, description="切分出的条款数")
    articles: int = Field(default=0, description="候选法条数")
    truncated: bool = Field(default=False, description="正文是否因超长被截断")
    hallucinated: list[str] = Field(default_factory=list, description="被剔除的编造法条 id")


class ReviewResponse(BaseModel):
    """POST /api/review 响应体。"""

    model_config = ConfigDict(extra="ignore")

    contract_type: str = Field(..., description="识别出的合同类型")
    findings: list[ReviewFinding] = Field(default_factory=list, description="条款问题清单")
    missing: list[ReviewMissing] = Field(default_factory=list, description="缺失的必备条款")
    summary: str = Field(default="", description="总体风险提示")
    debug: ReviewDebug = Field(default_factory=ReviewDebug, description="调试信息")
