"""`/api/chat` 全链路测试：用假模型替换真实调用，不产生网络请求。"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import HTTPException

from app.models import ChatRequest, ChatState, ModelConfig
from app.routers import chat as chat_router
from app.services import llm, retrieval
from app.services.retrieval import LawIndexService

ROWS = [
    {
        "id": "民法典-667",
        "law": "中华人民共和国民法典",
        "article": "第六百六十七条",
        "text": "借款合同是借款人向贷款人借款，到期返还借款并支付利息的合同。",
    },
    {
        "id": "民法典-675",
        "law": "中华人民共和国民法典",
        "article": "第六百七十五条",
        "text": "借款人应当按照约定的期限返还借款。",
    },
]


@pytest.fixture()
def law_service(tmp_path, monkeypatch):
    (tmp_path / "民法典.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in ROWS),
        encoding="utf-8",
    )
    index = LawIndexService(directory=tmp_path)
    index.reload()
    monkeypatch.setattr(retrieval, "service", index)
    return index


def _request(message: str = "朋友借我5万，快两年不还") -> ChatRequest:
    return ChatRequest(
        lawyer_id="chuck",
        message=message,
        state=ChatState(),
        model=ModelConfig(
            base_url="https://api.deepseek.com",
            api_key="sk-test-should-not-leak",
            model="deepseek-v4-flash",
        ),
    )


def test_chat_returns_reply_citations_and_state(law_service, monkeypatch) -> None:
    async def fake_chat(messages, config, json_mode_hint=None):
        return "按约定期限返还即可[[民法典-675]]，虚构条文[[假法条-1]]。"

    async def fake_chat_json(messages, config, json_mode_hint=None):
        return {"ids": ["民法典-675"]}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "chat_json", fake_chat_json)

    response = asyncio.run(chat_router.chat_endpoint(_request()))

    assert response.reply == "按约定期限返还即可，虚构条文。"
    assert [item.id for item in response.citations] == ["民法典-675"]
    assert response.debug.hallucinated == ["假法条-1"]
    assert "民法典-675" in response.debug.reranked
    assert response.state.round == 1
    assert len(response.state.history) == 2
    assert response.state.history[0].content == "朋友借我5万，快两年不还"


def test_chat_maps_auth_error_to_400(law_service, monkeypatch) -> None:
    async def failing_chat(messages, config, json_mode_hint=None):
        raise llm.LLMAuthError()

    async def fake_chat_json(messages, config, json_mode_hint=None):
        return {"ids": ["民法典-675"]}

    monkeypatch.setattr(llm, "chat", failing_chat)
    monkeypatch.setattr(llm, "chat_json", fake_chat_json)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(chat_router.chat_endpoint(_request()))
    assert exc_info.value.status_code == 400
    assert "密钥" in exc_info.value.detail


def test_chat_rejects_unknown_lawyer(law_service) -> None:
    request = _request()
    request.lawyer_id = "nobody"
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(chat_router.chat_endpoint(request))
    assert exc_info.value.status_code == 400


def test_chat_rejects_empty_library(tmp_path, monkeypatch) -> None:
    index = LawIndexService(directory=tmp_path)
    index.reload()
    monkeypatch.setattr(retrieval, "service", index)
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(chat_router.chat_endpoint(_request()))
    assert exc_info.value.status_code == 503
