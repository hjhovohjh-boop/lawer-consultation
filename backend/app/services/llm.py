"""统一的模型调用入口（只用 OpenAI 兼容协议 /v1/chat/completions）。

安全约定：
1. `api_key` 只出现在请求头里，**绝不**写入日志、异常信息或字符串表示；
2. 日志只记录模型名、耗时、token 数等元信息，不记录请求体与回复正文；
3. 不使用任何厂商特有参数（不传 response_format、不传 top_p 等）。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

import httpx

from app import PROMPTS_DIR
from app.models import ModelConfig

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 30.0


class LLMError(Exception):
    """模型调用相关错误的基类，`message` 为可直接返回给用户的中文提示。"""

    http_status: int = 502

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:  # pragma: no cover - 仅用于调试输出
        return self.message


class LLMTimeoutError(LLMError):
    """上游响应超时。"""

    http_status = 504

    def __init__(self) -> None:
        super().__init__("模型响应超时，请重试或更换模型")


class LLMAuthError(LLMError):
    """密钥无效或无权限。"""

    http_status = 400

    def __init__(self) -> None:
        super().__init__("模型密钥无效，请检查模型设置")


class LLMUpstreamError(LLMError):
    """上游返回错误或不可达。"""

    http_status = 502


class LLMJSONError(LLMError):
    """模型输出无法解析为 JSON（由调用方决定重试或降级）。"""

    http_status = 502

    def __init__(self, message: str = "模型返回内容不是合法 JSON") -> None:
        super().__init__(message)


def timeout_seconds() -> float:
    """读取 LLM_TIMEOUT_SECONDS，缺省 30 秒。"""
    raw = os.getenv("LLM_TIMEOUT_SECONDS", "")
    if not raw.strip():
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        logger.warning("LLM_TIMEOUT_SECONDS 不是数字，使用默认值 %s 秒", DEFAULT_TIMEOUT_SECONDS)
        return DEFAULT_TIMEOUT_SECONDS
    return value if value > 0 else DEFAULT_TIMEOUT_SECONDS


def build_endpoint(base_url: str) -> str:
    """把用户填写的 base_url 归一为 chat/completions 完整地址。"""
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise LLMUpstreamError("模型 base_url 不能为空，请检查模型设置")
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1"):
        return f"{url}/chat/completions"
    # 兼容版本段不是 /v1 的接口（如智谱 https://open.bigmodel.cn/api/paas/v4）
    if re.search(r"/v\d+(?:\.\d+)?$", url):
        return f"{url}/chat/completions"
    return f"{url}/v1/chat/completions"


async def chat(
    messages: list[dict[str, str]],
    model_config: ModelConfig,
    *,
    json_mode_hint: str | None = None,
) -> str:
    """调用一次 chat/completions，返回助手回复正文。

    `json_mode_hint` 只作为提示词层面的说明使用（不拼进请求参数），
    以保证在所有兼容厂商上都能工作。
    """
    endpoint = build_endpoint(model_config.base_url)
    payload: dict[str, Any] = {
        "model": model_config.model,
        "messages": list(messages),
        "temperature": model_config.temperature,
        "stream": False,
    }
    if json_mode_hint:
        logger.debug("本次调用要求 JSON 输出：%s", json_mode_hint)

    headers = {
        "Authorization": f"Bearer {model_config.api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds()) as client:
            response = await client.post(endpoint, json=payload, headers=headers)
    except httpx.TimeoutException:
        logger.warning("模型调用超时：model=%s", model_config.model)
        raise LLMTimeoutError() from None
    except (httpx.HTTPError, httpx.InvalidURL):
        # 不链式抛出原始异常，避免任何请求细节进入堆栈
        logger.warning("模型服务不可达：model=%s", model_config.model)
        raise LLMUpstreamError("无法连接模型服务，请检查 base_url 是否可访问") from None

    elapsed = time.perf_counter() - started
    status = response.status_code
    if status in (401, 403):
        logger.warning("模型鉴权失败：model=%s status=%s", model_config.model, status)
        raise LLMAuthError()
    if 400 <= status < 500:
        logger.warning("模型服务返回客户端错误：model=%s status=%s", model_config.model, status)
        raise LLMUpstreamError(
            f"模型服务返回错误（状态码 {status}），请检查 base_url 与模型名"
        )
    if status >= 500:
        logger.warning("模型服务返回服务端错误：model=%s status=%s", model_config.model, status)
        raise LLMUpstreamError(
            f"模型服务返回错误（状态码 {status}），请稍后重试或更换模型"
        )

    try:
        data = response.json()
    except ValueError:
        logger.warning("模型返回非 JSON 响应：model=%s", model_config.model)
        raise LLMUpstreamError("模型服务返回了无法解析的响应，请检查 base_url 是否正确") from None

    content = _extract_content(data)
    usage = data.get("usage") if isinstance(data, dict) else None
    prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    completion_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    logger.info(
        "模型调用完成 model=%s elapsed=%.2fs prompt_tokens=%s completion_tokens=%s chars=%d",
        model_config.model,
        elapsed,
        prompt_tokens,
        completion_tokens,
        len(content),
    )
    return content


def _extract_content(data: Any) -> str:
    """从标准响应体中取出 choices[0].message.content。"""
    if not isinstance(data, dict):
        raise LLMUpstreamError("模型服务返回了非预期的响应结构，请检查 base_url 是否正确")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMUpstreamError("模型服务未返回任何回复内容，请检查模型名是否正确")
    first = choices[0]
    if not isinstance(first, dict):
        raise LLMUpstreamError("模型服务返回了非预期的响应结构，请检查 base_url 是否正确")
    message = first.get("message")
    content: Any = None
    if isinstance(message, dict):
        content = message.get("content")
    if content is None:
        content = first.get("text")
    if isinstance(content, list):
        # 少数厂商把 content 拆成多段
        parts: list[str] = []
        for piece in content:
            if isinstance(piece, dict) and isinstance(piece.get("text"), str):
                parts.append(piece["text"])
            elif isinstance(piece, str):
                parts.append(piece)
        content = "".join(parts)
    if not isinstance(content, str) or not content.strip():
        raise LLMUpstreamError("模型返回内容为空，请重试或更换模型")
    return content.strip()


async def chat_json(
    messages: list[dict[str, str]],
    model_config: ModelConfig,
    *,
    json_mode_hint: str | None = None,
) -> dict[str, Any]:
    """调用模型并把结果解析成 dict；解析失败抛 LLMJSONError。"""
    raw = await chat(messages, model_config, json_mode_hint=json_mode_hint)
    return parse_json_loose(raw)


_FENCE_RE = re.compile(r"^\s*```(?:json|JSON)?\s*|\s*```\s*$")


def _strip_fence(text: str) -> str:
    """去掉 Markdown 代码围栏。"""
    return _FENCE_RE.sub("", text).strip()


def _as_dict(value: Any) -> dict[str, Any]:
    """把解析结果统一成 dict，便于调用方取值。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        if all(isinstance(item, str) for item in value):
            return {"ids": value}
        return {"data": value}
    return {"data": value}


def parse_json_loose(raw: str) -> dict[str, Any]:
    """容错解析模型输出：直接解析 → 去围栏 → 正则抓第一个对象/数组。"""
    text = (raw or "").strip()
    if not text:
        raise LLMJSONError("模型返回内容为空")

    for candidate in (text, _strip_fence(text)):
        if not candidate:
            continue
        try:
            return _as_dict(json.loads(candidate))
        except (json.JSONDecodeError, TypeError):
            continue

    for pattern in (r"\{[\s\S]*\}", r"\[[\s\S]*\]"):
        match = re.search(pattern, text)
        if not match:
            continue
        try:
            return _as_dict(json.loads(match.group(0)))
        except (json.JSONDecodeError, TypeError):
            continue

    raise LLMJSONError()


def load_prompt(name: str) -> str:
    """读取 prompts/ 下的模板文件（UTF-8）。"""
    path = PROMPTS_DIR / name
    if not path.exists():
        raise LLMUpstreamError(f"缺少提示词模板：{name}")
    return path.read_text(encoding="utf-8")


def render_prompt(template: str, **values: str) -> str:
    """用 `{{KEY}}` 占位符做简单替换（避免 str.format 与 JSON 花括号冲突）。"""
    text = template
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text
