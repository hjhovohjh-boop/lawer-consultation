"""`/api/chat` 全链路测试：用假模型替换真实调用，不产生网络请求。"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import HTTPException

from app import DEFAULT_LAW_DIR
from app.models import ChatRequest, ChatState, ModelConfig
from app.routers import chat as chat_router
from app.services import llm, requirements, retrieval
from app.services.requirements import Requirement, RequirementSet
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


REQ_SET = RequirementSet(
    case_type="测试案由",
    display_name="测试案由",
    lawyer_id="chuck",
    disclaimer="",
    requirements=(
        Requirement(
            id="delivery",
            name="款项交付",
            legal_basis=(),
            article_ids=("民法典-675",),
            facts_to_collect=("交付方式",),
            questions=("这笔钱是怎么给的？",),
            complete_when="用户说明交付方式",
            conflict_rules="",
            missing_impact="影响举证",
        ),
    ),
)


@pytest.fixture(autouse=True)
def patched_requirements(monkeypatch):
    """用测试专用清单替换真实 YAML，避免测试依赖配置文件内容。"""
    monkeypatch.setattr(requirements, "get", lambda case_type: REQ_SET)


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


def _request(message: str = "朋友借我5万，快两年不还", state: ChatState | None = None) -> ChatRequest:
    return ChatRequest(
        lawyer_id="chuck",
        message=message,
        state=state or ChatState(),
        model=ModelConfig(
            base_url="https://api.deepseek.com",
            api_key="sk-test-should-not-leak",
            model="deepseek-v4-flash",
        ),
    )


def _known_state() -> ChatState:
    """所有要件都已确认，用于走「正式意见」链路。"""
    return ChatState(
        case_type="测试案由",
        req_status={"delivery": "known"},
        facts={"delivery": "现金交付"},
    )


def test_chat_returns_reply_citations_and_state(law_service, monkeypatch) -> None:
    async def fake_chat(messages, config, json_mode_hint=None):
        return "按约定期限返还即可[[民法典-675]]，虚构条文[[假法条-1]]。"

    async def fake_chat_json(messages, config, json_mode_hint=None):
        return {"ids": ["民法典-675"]}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "chat_json", fake_chat_json)

    response = asyncio.run(chat_router.chat_endpoint(_request(state=_known_state())))

    assert response.reply == "按约定期限返还即可，虚构条文。"
    assert [item.id for item in response.citations] == ["民法典-675"]
    assert response.debug.hallucinated == ["假法条-1"]
    assert "民法典-675" in response.debug.reranked
    assert response.state.round == 1
    assert len(response.state.history) == 2
    assert response.state.history[0].content == "朋友借我5万，快两年不还"
    assert response.debug.mode == "formal"
    assert response.debug.coverage == 1.0


def test_chat_asks_next_requirement_without_calling_generator(law_service, monkeypatch) -> None:
    """要件未齐时不生成意见，只让律师人设把模板问句改写成一句追问。"""
    prompts: list[str] = []

    async def fake_phrase(messages, config, json_mode_hint=None):
        prompts.extend(item["content"] for item in messages)
        return "这笔钱当时是怎么给他的？转账还是现金？"

    async def fake_extract(messages, config, json_mode_hint=None):
        return {"updates": [], "conflicts": []}

    monkeypatch.setattr(llm, "chat", fake_phrase)
    monkeypatch.setattr(llm, "chat_json", fake_extract)

    response = asyncio.run(chat_router.chat_endpoint(_request()))

    assert response.reply == "这笔钱当时是怎么给他的？转账还是现金？"
    assert any("这笔钱是怎么给的？" in text for text in prompts), "改写应基于模板问句"
    assert response.citations == []
    assert response.debug.mode == "ask"
    assert response.state.last_asked == "delivery"
    assert response.state.req_status["delivery"] == "unknown"


def test_phrasing_falls_back_to_template_when_model_fails(law_service, monkeypatch) -> None:
    """改写失败不能让对话卡住，必须原样退回模板问句。"""

    async def broken_chat(messages, config, json_mode_hint=None):
        raise llm.LLMTimeoutError()

    async def fake_extract(messages, config, json_mode_hint=None):
        return {"updates": [], "conflicts": []}

    monkeypatch.setattr(llm, "chat", broken_chat)
    monkeypatch.setattr(llm, "chat_json", fake_extract)

    response = asyncio.run(chat_router.chat_endpoint(_request()))

    assert response.reply == "这笔钱是怎么给的？"
    assert response.debug.mode == "ask"


def test_phrasing_rejects_runaway_output(law_service, monkeypatch) -> None:
    """改写跑偏（太长、带引用标记）时也退回模板。"""

    async def verbose_chat(messages, config, json_mode_hint=None):
        return "好的，我完全理解你的处境，那么接下来我们需要进一步确认一下[[民法典-667]]" + "，".join(["还有很多细节"] * 20)

    async def fake_extract(messages, config, json_mode_hint=None):
        return {"updates": [], "conflicts": []}

    monkeypatch.setattr(llm, "chat", verbose_chat)
    monkeypatch.setattr(llm, "chat_json", fake_extract)

    response = asyncio.run(chat_router.chat_endpoint(_request()))

    assert response.reply == "这笔钱是怎么给的？"


def test_chat_asks_clarification_when_facts_conflict(law_service, monkeypatch) -> None:
    """用户改口时，先澄清矛盾，不继续追问新问题。"""

    prompts: list[str] = []

    async def fake_phrase(messages, config, json_mode_hint=None):
        prompts.extend(item["content"] for item in messages)
        return "你前面说是现金交付，刚才又说是投资款，到底以哪个为准？"

    async def fake_extract(messages, config, json_mode_hint=None):
        return {
            "updates": [
                {
                    "req_id": "delivery",
                    "value": "其实是投资款",
                    "evidence": "其实是投资款",
                    "status": "known",
                }
            ],
            "conflicts": [
                {"req_id": "delivery", "value": "其实是投资款", "evidence": "其实是投资款"}
            ],
        }

    monkeypatch.setattr(llm, "chat", fake_phrase)
    monkeypatch.setattr(llm, "chat_json", fake_extract)

    response = asyncio.run(
        chat_router.chat_endpoint(
            _request(message="其实是投资款，之前说错了", state=_known_state())
        )
    )

    assert response.debug.mode == "clarify"
    assert any("以哪个为准" in text for text in prompts), "改写应基于矛盾澄清模板"
    assert "以哪个为准" in response.reply
    assert "现金交付" in response.reply
    assert response.state.req_status["delivery"] == "conflicting"
    assert response.state.conflicts[0].current == "其实是投资款"


def test_chat_maps_auth_error_to_400(law_service, monkeypatch) -> None:
    async def failing_chat(messages, config, json_mode_hint=None):
        raise llm.LLMAuthError()

    async def fake_chat_json(messages, config, json_mode_hint=None):
        return {"ids": ["民法典-675"]}

    monkeypatch.setattr(llm, "chat", failing_chat)
    monkeypatch.setattr(llm, "chat_json", fake_chat_json)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(chat_router.chat_endpoint(_request(state=_known_state())))
    assert exc_info.value.status_code == 400
    assert "密钥" in exc_info.value.detail


def test_conditional_mode_keeps_requirement_articles(law_service, monkeypatch) -> None:
    """条件式意见里引用「已确认要件」的法条，也必须能通过校验。"""
    cond_set = RequirementSet(
        case_type="测试案由",
        display_name="测试案由",
        lawyer_id="chuck",
        disclaimer="",
        requirements=(
            Requirement(
                id="delivery", name="款项交付", legal_basis=(), article_ids=("民法典-675",),
                facts_to_collect=(), questions=("怎么给的？",), complete_when="", conflict_rules="",
                missing_impact="影响举证",
            ),
            Requirement(
                id="limitation", name="诉讼时效", legal_basis=(), article_ids=("民法典-667",),
                facts_to_collect=(), questions=("催过吗？",), complete_when="", conflict_rules="",
                missing_impact="影响胜诉权",
            ),
        ),
    )
    monkeypatch.setattr(requirements, "get", lambda case_type: cond_set)

    async def fake_chat(messages, config, json_mode_hint=None):
        return "可以主张返还[[民法典-667]]，也可参照[[民法典-675]]。"

    async def fake_chat_json(messages, config, json_mode_hint=None):
        return {"updates": [], "conflicts": [], "ids": []}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "chat_json", fake_chat_json)

    state = ChatState(
        case_type="测试案由",
        req_status={"delivery": "known", "limitation": "unknown"},
        facts={"delivery": "银行转账"},
    )
    response = asyncio.run(
        chat_router.chat_endpoint(_request(message="别问了，直接给结论", state=state))
    )

    assert response.debug.mode == "conditional"
    assert response.debug.hallucinated == []
    assert {item.id for item in response.citations} == {"民法典-667", "民法典-675"}


def test_extraction_without_evidence_is_dropped(law_service, monkeypatch) -> None:
    """模型没给原话证据（或证据对不上），这条抽取必须被丢弃。"""

    async def fake_phrase(messages, config, json_mode_hint=None):
        return "这笔钱当时是怎么给他的？"

    async def fake_extract(messages, config, json_mode_hint=None):
        return {
            "updates": [{"req_id": "delivery", "value": "银行转账", "status": "known"}],
            "conflicts": [],
        }

    monkeypatch.setattr(llm, "chat", fake_phrase)
    monkeypatch.setattr(llm, "chat_json", fake_extract)

    response = asyncio.run(
        chat_router.chat_endpoint(_request(message="朋友借我5万，两年不还"))
    )

    assert response.state.req_status["delivery"] == "unknown"
    assert "delivery" not in response.state.facts
    assert response.debug.mode == "ask"


def test_placeholder_value_does_not_mark_requirement_known(law_service, monkeypatch) -> None:
    """「均未说明」这类占位描述必须丢掉，否则覆盖率虚高、追问提前收场。"""

    async def fake_phrase(messages, config, json_mode_hint=None):
        return "这笔钱当时是怎么给他的？"

    async def fake_extract(messages, config, json_mode_hint=None):
        return {
            "updates": [
                {
                    "req_id": "delivery",
                    "value": "现金交付金额未说明，是否有凭证均未提及",
                    "evidence": "不知道",
                    "status": "known",
                }
            ],
            "conflicts": [],
        }

    monkeypatch.setattr(llm, "chat", fake_phrase)
    monkeypatch.setattr(llm, "chat_json", fake_extract)

    response = asyncio.run(
        chat_router.chat_endpoint(
            _request(message="不知道", state=ChatState(case_type="测试案由", last_asked="delivery"))
        )
    )

    assert response.state.req_status["delivery"] != "known"
    assert "delivery" not in response.state.facts
    assert response.debug.coverage == 0.0
    # 用户说了「不知道」，跳过逻辑要能正常生效
    assert response.state.req_status["delivery"] == "skipped"


def test_saying_unknown_skips_instead_of_filling(law_service, monkeypatch) -> None:
    """用户对追问答「不知道」，该要件要标成说不清，不能被写成一条事实。"""

    async def fake_phrase(messages, config, json_mode_hint=None):
        return "这笔钱当时是怎么给他的？"

    async def fake_extract(messages, config, json_mode_hint=None):
        return {
            "updates": [
                {
                    "req_id": "delivery",
                    "value": "不知道是谁拿走的",
                    "evidence": "不知道",
                    "status": "known",
                }
            ],
            "conflicts": [],
        }

    monkeypatch.setattr(llm, "chat", fake_phrase)
    monkeypatch.setattr(llm, "chat_json", fake_extract)

    response = asyncio.run(
        chat_router.chat_endpoint(
            _request(message="不知道", state=ChatState(case_type="测试案由", last_asked="delivery"))
        )
    )

    assert response.state.req_status["delivery"] == "skipped"
    assert "delivery" not in response.state.facts
    assert response.debug.coverage == 0.0


def test_requirement_asked_twice_is_skipped(law_service, monkeypatch) -> None:
    """同一个要件问满两轮还没结果，就不再纠缠，避免原地打转。"""

    async def fake_chat(messages, config, json_mode_hint=None):
        return "只能给条件式意见[[民法典-675]]。"

    async def fake_extract(messages, config, json_mode_hint=None):
        return {"updates": [], "conflicts": []}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "chat_json", fake_extract)

    state = ChatState(
        case_type="测试案由",
        last_asked="delivery",
        ask_counts={"delivery": chat_router.MAX_ASKS_PER_REQUIREMENT},
    )
    response = asyncio.run(
        chat_router.chat_endpoint(_request(message="还是那些", state=state))
    )

    assert response.state.req_status["delivery"] == "skipped"
    assert response.debug.mode == "conditional"


def test_extraction_with_evidence_updates_state(law_service, monkeypatch) -> None:
    """带原话证据的抽取会被采纳（本例最后一个要件确认后直接进入正式意见）。"""

    async def fake_chat(messages, config, json_mode_hint=None):
        return "可以主张返还借款[[民法典-675]]。"

    async def fake_extract(messages, config, json_mode_hint=None):
        return {
            "updates": [
                {
                    "req_id": "delivery",
                    "value": "银行转账",
                    "evidence": "银行转账的",
                    "status": "known",
                }
            ],
            "conflicts": [],
        }

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "chat_json", fake_extract)

    response = asyncio.run(
        chat_router.chat_endpoint(_request(message="银行转账的，一次给清"))
    )

    assert response.state.req_status["delivery"] == "known"
    assert response.state.facts["delivery"] == "银行转账"
    assert response.debug.mode == "formal"


def test_criminal_question_uses_department_template(law_service, monkeypatch) -> None:
    """没有专项清单的案由，回落到部门通用模板并开始追问。"""
    real_sets = requirements.load_all(force=True)
    monkeypatch.setattr(
        requirements, "get", lambda case_type: real_sets.get((case_type or "").strip())
    )

    prompts: list[str] = []

    async def fake_extract(messages, config, json_mode_hint=None):
        return {"updates": [], "conflicts": []}

    async def fake_phrase(messages, config, json_mode_hint=None):
        prompts.extend(item["content"] for item in messages)
        return "这件事里你是当事人，还是替别人问？"

    monkeypatch.setattr(llm, "chat_json", fake_extract)
    monkeypatch.setattr(llm, "chat", fake_phrase)

    response = asyncio.run(
        chat_router.chat_endpoint(_request(message="我朋友过失杀人会被判多少年"))
    )

    assert response.state.case_type == "通用刑事"
    assert response.debug.mode == "ask"
    assert response.state.last_asked == "role", "通用刑事应先问清当事人身份"
    assert "你是当事人" in response.reply
    assert response.progress is not None
    assert response.progress.case_type == "通用刑事"


def test_specific_case_still_wins_over_department(law_service, monkeypatch) -> None:
    real_sets = requirements.load_all(force=True)
    monkeypatch.setattr(
        requirements, "get", lambda case_type: real_sets.get((case_type or "").strip())
    )

    async def fake_extract(messages, config, json_mode_hint=None):
        return {"updates": [], "conflicts": []}

    async def fake_phrase(messages, config, json_mode_hint=None):
        return "这五万是转账还是现金给的？"

    monkeypatch.setattr(llm, "chat_json", fake_extract)
    monkeypatch.setattr(llm, "chat", fake_phrase)

    response = asyncio.run(
        chat_router.chat_endpoint(_request(message="朋友借了我5万块钱，两年了不还"))
    )

    assert response.state.case_type == "民间借贷纠纷"
    assert response.debug.mode == "ask"


def _seven_requirements() -> RequirementSet:
    """7 个要件、每个 3 条依据：模拟买卖合同的规模。"""
    return RequirementSet(
        case_type="七要件案由",
        display_name="七要件案由",
        lawyer_id="chuck",
        disclaimer="",
        requirements=tuple(
            Requirement(
                id=f"req{index}",
                name=f"要件{index}",
                legal_basis=(),
                article_ids=tuple(f"法条{index}-{n}" for n in range(1, 4)),
                facts_to_collect=(),
                questions=(f"要件{index}怎么约定的？",),
                complete_when="",
                conflict_rules="",
                missing_impact="",
            )
            for index in range(7)
        ),
    )


def test_pinned_articles_cover_every_requirement(monkeypatch) -> None:
    """条目上限不能把清单后半段的要件饿死：每个要件至少 1 条依据必须进候选。"""
    monkeypatch.setattr(
        retrieval,
        "get_by_ids",
        lambda ids: [
            {"id": item, "law": "测试法", "article": item, "text": item} for item in ids
        ],
    )
    req_set = _seven_requirements()
    required = chat_router._pinned_articles(req_set, ChatState(case_type="七要件案由"))

    required_ids = {item.id for item in required}
    for item in req_set.requirements:
        assert item.article_ids[0] in required_ids, f"{item.id} 没有必选条文"
    assert len(required) <= chat_router.MAX_PINNED_REQUIRED
    assert len(required) < chat_router.TOP_K_RETRIEVE


@pytest.mark.skipif(
    not any(DEFAULT_LAW_DIR.glob("*.jsonl")),
    reason="真实法条库未构建（运行 scripts/build_laws.py 后再测）",
)
def test_pinned_includes_case_anchors() -> None:
    """案由骨干条文必须常驻：违法解除的 87 条不能因为用户没说「赔偿金」而缺席。"""
    req_set = requirements.load_all(force=True)["违法解除劳动合同"]
    pinned = chat_router._pinned_articles(req_set, ChatState(case_type="违法解除劳动合同"))
    ids = {item.id for item in pinned}
    assert "劳动合同法-87" in ids
    assert "劳动合同法-41" in ids


def test_ensure_pinned_keeps_required_when_rerank_is_full(monkeypatch) -> None:
    """重排名单已满时，必选要件法条要顶掉排名最靠后的一条，而不是被丢弃。"""
    required = [
        chat_router.RetrievedArticle(id="法条-必选", law="测试法", article="", text="", score=0.0)
    ]
    reranked = [
        chat_router.RetrievedArticle(id=f"法条-{index}", law="测试法", article="", text="", score=0.0)
        for index in range(chat_router.MAX_ANSWER_ARTICLES)
    ]
    picked = chat_router._ensure_pinned(reranked, required)
    ids = [item.id for item in picked]
    assert "法条-必选" in ids
    assert len(ids) == chat_router.MAX_ANSWER_ARTICLES
    assert ids[-1] != "法条-必选"


def test_rerank_sees_collected_facts(law_service, monkeypatch) -> None:
    """重排必须看到已登记事实，否则早期提到的「定金」会被当成无关信息丢掉。"""
    captured: list[list[dict]] = []

    async def fake_chat(messages, config, json_mode_hint=None):
        return "按约定处理[[民法典-675]]。"

    async def fake_chat_json(messages, config, json_mode_hint=None):
        captured.append(messages)
        return {"ids": ["民法典-675"]}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "chat_json", fake_chat_json)

    state = ChatState(
        case_type="测试案由",
        req_status={"delivery": "known"},
        facts={"delivery": "已交定金 10 万"},
    )
    asyncio.run(chat_router.chat_endpoint(_request(message="现在能退吗", state=state)))

    rerank_prompts = [item["content"] for messages in captured for item in messages]
    assert any("定金" in text for text in rerank_prompts)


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
