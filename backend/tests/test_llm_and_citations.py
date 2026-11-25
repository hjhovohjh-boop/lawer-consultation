"""模型地址归一、JSON 容错解析与引用校验的单元测试。"""

from __future__ import annotations

import pytest

from app.models import ModelConfig, RetrievedArticle
from app.routers.chat import _resolve_citations
from app.services.llm import LLMJSONError, build_endpoint, parse_json_loose


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://api.deepseek.com", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com/v1", "https://api.deepseek.com/v1/chat/completions"),
        (
            "https://api.deepseek.com/v1/chat/completions",
            "https://api.deepseek.com/v1/chat/completions",
        ),
        (
            "https://dashscope.aliyuncs.com/compatible-mode",
            "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        ),
        (
            "https://open.bigmodel.cn/api/paas/v4",
            "https://open.bigmodel.cn/api/paas/v4/chat/completions",
        ),
        ("https://api.moonshot.cn", "https://api.moonshot.cn/v1/chat/completions"),
        ("https://openrouter.ai/api", "https://openrouter.ai/api/v1/chat/completions"),
        ("http://localhost:8000/v1", "http://localhost:8000/v1/chat/completions"),
    ],
)
def test_build_endpoint_supports_common_base_urls(base_url: str, expected: str) -> None:
    assert build_endpoint(base_url) == expected


def test_parse_json_loose_handles_fences_and_noise() -> None:
    assert parse_json_loose('{"ids": ["民法典-667"]}') == {"ids": ["民法典-667"]}
    assert parse_json_loose('```json\n{"ids": ["民法典-675"]}\n```') == {
        "ids": ["民法典-675"]
    }
    assert parse_json_loose('结果是：{"ids": ["民法典-667"]} 完毕') == {"ids": ["民法典-667"]}
    assert parse_json_loose('["民法典-667"]') == {"ids": ["民法典-667"]}
    with pytest.raises(LLMJSONError):
        parse_json_loose("完全不是 JSON")


def test_model_config_repr_hides_api_key() -> None:
    config = ModelConfig(
        base_url="https://api.deepseek.com",
        api_key="sk-secret-value",
        model="deepseek-v4-flash",
    )
    assert "sk-secret-value" not in repr(config)
    assert "***" in repr(config)


CANDIDATES = [
    RetrievedArticle(
        id="民法典-667",
        law="中华人民共和国民法典",
        article="第六百六十七条",
        text="借款合同是借款人向贷款人借款，到期返还借款并支付利息的合同。",
    ),
    RetrievedArticle(
        id="民法典-675",
        law="中华人民共和国民法典",
        article="第六百七十五条",
        text="借款人应当按照约定的期限返还借款。",
    ),
]


def test_resolve_citations_keeps_valid_and_drops_hallucinated() -> None:
    reply = "依据[[民法典-667]]，另外[[民法典-9999]]并不存在。"
    cleaned, citations, hallucinated = _resolve_citations(reply, CANDIDATES)
    assert [item.id for item in citations] == ["民法典-667"]
    assert hallucinated == ["民法典-9999"]
    assert "[[民法典-667]]" not in cleaned
    assert "[[民法典-9999]]" not in cleaned
    assert "依据，另外并不存在。" == cleaned


def test_resolve_citations_deduplicates_and_backfills_text() -> None:
    reply = "见[[民法典-667]]与[[民法典-667]]。"
    _, citations, hallucinated = _resolve_citations(reply, CANDIDATES)
    assert len(citations) == 1
    assert citations[0].text == CANDIDATES[0].text
    assert hallucinated == []
