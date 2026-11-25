"""API 数据模型（pydantic v2），前后端字段以此为准。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class HistoryMessage(BaseModel):
    """一条历史对话消息。"""

    model_config = ConfigDict(extra="ignore")

    role: Literal["user", "assistant"] = Field(..., description="消息角色")
    content: str = Field(default="", description="消息正文")


class ChatState(BaseModel):
    """客户端持有并每轮回传的会话状态（服务端不落库）。"""

    model_config = ConfigDict(extra="ignore")

    case_type: str | None = Field(default=None, description="案由，阶段一由客户端透传")
    round: int = Field(default=0, ge=0, description="已完成的对话轮数")
    facts: dict[str, Any] = Field(default_factory=dict, description="已抽取事实，阶段一透传")
    req_status: dict[str, str] = Field(default_factory=dict, description="要件状态，阶段一透传")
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

    retrieved: list[str] = Field(default_factory=list, description="BM25 召回的 id（最多 15 条）")
    reranked: list[str] = Field(default_factory=list, description="重排后交给模型的 id（最多 5 条）")
    extraction: dict[str, Any] = Field(
        default_factory=lambda: {"updates": []}, description="事实抽取结果，阶段一固定空"
    )
    coverage: float | None = Field(default=None, description="要件覆盖率，阶段一为 None")
    mode: str = Field(default="answer", description="回答模式，阶段一固定 answer")
    rerank_fallback: bool = Field(default=False, description="重排是否降级为 BM25 前 5")
    hallucinated: list[str] = Field(default_factory=list, description="未通过校验、被判为幻觉的引用标记")


class ChatResponse(BaseModel):
    """POST /api/chat 响应体。"""

    model_config = ConfigDict(extra="ignore")

    reply: str = Field(..., description="律师回复正文（已剔除非法引用标记）")
    citations: list[Citation] = Field(default_factory=list, description="通过校验的引用")
    state: ChatState = Field(..., description="更新后的状态，客户端需完整回传")
    route_hint: RouteHint | None = Field(default=None, description="选错律师提示，阶段一为 None")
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
