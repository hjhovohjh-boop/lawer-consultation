"""要件清单加载、状态流转与回答模式判定的测试。"""

from __future__ import annotations

import pytest

from app import DEFAULT_LAW_DIR, REQUIREMENTS_DIR
from app.models import ChatState
from app.services import requirements, retrieval
from app.services.requirements import Requirement, RequirementSet, next_requirement
from app.services.state import (
    MAX_ROUNDS,
    decide_mode,
    mark_skipped,
    merge_extraction,
    next_question,
)


def _req(req_id: str, name: str, article_ids: tuple[str, ...] = ()) -> Requirement:
    return Requirement(
        id=req_id,
        name=name,
        legal_basis=(),
        article_ids=article_ids,
        facts_to_collect=(),
        questions=(f"{name}怎么约定的？",),
        complete_when="用户说明",
        conflict_rules="",
        missing_impact=f"缺少{name}会影响结论",
    )


REQ_SET = RequirementSet(
    case_type="测试案由",
    display_name="测试案由",
    lawyer_id="chuck",
    disclaimer="",
    requirements=(
        _req("intent", "借贷合意", ("民法典-667",)),
        _req("delivery", "款项交付", ("民法典-679",)),
        _req("limit", "诉讼时效", ()),
    ),
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("民法典第667条", ["民法典-667"]),
        ("《民法典》第六百六十七条", ["民法典-667"]),
        ("中华人民共和国民法典第188条", ["民法典-188"]),
        ("民间借贷规定第25条", ["民间借贷规定-25"]),
        ("民法典第一审程序", []),
    ],
)
def test_basis_to_ids(text: str, expected: list[str]) -> None:
    assert requirements.basis_to_ids(text) == expected


def test_real_requirement_file_is_complete() -> None:
    """仓库里的借贷清单必须能解析，且每个要件都解析出了法条 id。"""
    path = REQUIREMENTS_DIR / "民间借贷纠纷.yaml"
    if not path.exists():
        pytest.skip("要件清单文件不存在")
    item = requirements.parse_file(path)
    assert item is not None
    ids = [req.id for req in item.requirements]
    assert ids == [
        "lending_intent",
        "delivery",
        "amount_interest",
        "due_date",
        "repayment",
        "limitation",
    ]
    for req in item.requirements:
        assert req.article_ids, f"{req.id} 没有解析出法条 id"


def test_all_requirement_files_parse() -> None:
    """仓库里的 11 份清单都能解析，且每个要件都解析出了法条 id。"""
    sets = requirements.load_all(force=True)
    for key in (
        "民间借贷纠纷",
        "买卖合同纠纷",
        "违法解除劳动合同",
        "诈骗罪",
        "盗窃罪",
        "加班费",
        "工伤",
        "通用刑事",
        "通用劳动",
        "通用商事",
        "通用民事",
    ):
        assert key in sets, f"缺少要件清单：{key}"
    for item in sets.values():
        assert item.requirements, item.case_type
        for req in item.requirements:
            assert req.article_ids, f"{item.case_type}/{req.id} 未解析出法条 id"


def test_all_legal_basis_exist_in_library() -> None:
    """清单里写的每个条号都必须在真实法条库里查得到。"""
    if not any(DEFAULT_LAW_DIR.glob("*.jsonl")):
        pytest.skip("真实法条库未构建")
    sets = requirements.load_all(force=True)
    all_ids = [
        article_id
        for item in sets.values()
        for req in item.requirements
        for article_id in req.article_ids
    ]
    found = {row["id"] for row in retrieval.get_by_ids(all_ids)}
    missing = sorted(set(all_ids) - found)
    assert not missing, f"法条库中不存在：{missing}"


def test_case_anchors_exist_in_library() -> None:
    """词表里写的骨干条文必须真实存在，否则常驻注入会静默失效。"""
    if not any(DEFAULT_LAW_DIR.glob("*.jsonl")):
        pytest.skip("真实法条库未构建")
    from app.services import query_expansion

    anchors = [item for rule in query_expansion.load_cases(force=True) for item in rule.anchors]
    found = {row["id"] for row in retrieval.get_by_ids(anchors)}
    missing = sorted(set(anchors) - found)
    assert not missing, f"骨干条文在法条库中不存在：{missing}"


def test_retrieval_query_keeps_collected_facts() -> None:
    """多轮后核心事实仍要进入检索串，否则分则条文召回不到。"""
    from app.services.state import build_retrieval_query

    query = build_retrieval_query("主动自首了", [], facts_text="过失杀了人 25岁")
    assert "过失杀了人" in query
    assert len(query) <= 200


def test_facts_in_query_recall_specific_crime_article() -> None:
    if not any(DEFAULT_LAW_DIR.glob("*.jsonl")):
        pytest.skip("真实法条库未构建")
    query = "主动自首了 昨天晚上刚发生 满了25岁了 过失杀了人 过失 年龄25岁"
    ids = [item.id for item in retrieval.search(query, top_k=8, domain="通用刑事")]
    assert "刑法-233" in ids


def test_long_message_still_recalls_deposit_rule() -> None:
    """用户一次性说全时，消息很长会稀释单个词的权重，定金罚则仍要召回。"""
    if not any(DEFAULT_LAW_DIR.glob("*.jsonl")):
        pytest.skip("真实法条库未构建")
    message = (
        "我在他工厂签了书面合同买了一批货，约定全新正品；昨天送到我公司我自己签收的；"
        "货款50万已付30万还差20万约定月底付清；他没约定违约金，我交了10万定金；"
        "货有问题他已经明确拒绝退款，我要求退货退款；昨天发现的，微信催过一次有记录"
    )
    ids = [item.id for item in retrieval.search(message, top_k=20, domain="买卖合同纠纷")]
    assert "民法典-587" in ids


def test_coverage_counts_only_known() -> None:
    status = {"intent": "known", "delivery": "skipped", "limit": "unknown"}
    assert REQ_SET.coverage(status) == pytest.approx(1 / 3, rel=1e-3)
    assert REQ_SET.coverage({"intent": "known", "delivery": "known", "limit": "known"}) == 1.0


def test_merge_extraction_sets_known() -> None:
    state = ChatState(case_type="测试案由")
    merged = merge_extraction(
        state,
        REQ_SET,
        [{"req_id": "intent", "value": "有借条", "status": "known"}],
        [],
    )
    assert merged.req_status["intent"] == "known"
    assert merged.facts["intent"] == "有借条"
    assert merged.conflicts == []


def test_merge_extraction_records_conflict_and_keeps_old_value() -> None:
    state = ChatState(
        case_type="测试案由",
        facts={"intent": "是借款"},
        req_status={"intent": "known"},
    )
    merged = merge_extraction(
        state,
        REQ_SET,
        [{"req_id": "intent", "value": "其实是投资", "status": "known"}],
        [{"req_id": "intent", "value": "其实是投资"}],
    )
    assert merged.req_status["intent"] == "conflicting"
    assert merged.facts["intent"] == "是借款"
    assert len(merged.conflicts) == 1
    assert merged.conflicts[0].previous == "是借款"
    assert merged.conflicts[0].current == "其实是投资"


def test_merge_extraction_keeps_earlier_detail() -> None:
    """用户只回答要件的一部分时，之前登记过的事实不能被冲掉。"""
    state = ChatState(
        case_type="测试案由",
        facts={"intent": "付了定金 3 万"},
        req_status={"intent": "known"},
    )
    merged = merge_extraction(
        state,
        REQ_SET,
        [{"req_id": "intent", "value": "未约定违约金", "status": "known"}],
        [],
    )
    value = merged.facts["intent"]
    assert "定金 3 万" in value
    assert "未约定违约金" in value


def test_merge_extraction_clears_conflict_after_clarification() -> None:
    state = ChatState(
        case_type="测试案由",
        facts={"intent": "是借款"},
        req_status={"intent": "conflicting"},
        conflicts=[{"req_id": "intent", "previous": "是借款", "current": "其实是投资"}],
    )
    merged = merge_extraction(
        state,
        REQ_SET,
        [{"req_id": "intent", "value": "确认是借款", "status": "known"}],
        [],
    )
    assert merged.req_status["intent"] == "known"
    assert merged.conflicts == []
    assert merged.facts["intent"] == "确认是借款"


def test_invalid_req_id_is_ignored() -> None:
    state = ChatState(case_type="测试案由")
    merged = merge_extraction(
        state,
        REQ_SET,
        [{"req_id": "不存在的要件", "value": "x", "status": "known"}],
        [{"req_id": "也不存在", "value": "y"}],
    )
    assert "不存在的要件" not in merged.facts
    assert merged.req_status.get("不存在的要件") is None


def test_mark_skipped_only_marks_last_asked() -> None:
    state = ChatState(case_type="测试案由", last_asked="delivery")
    skipped = mark_skipped(state, REQ_SET, "这个我记不清了")
    assert skipped.req_status["delivery"] == "skipped"

    untouched = mark_skipped(state, REQ_SET, "银行转账")
    assert untouched.req_status.get("delivery") != "skipped"


def test_next_question_switches_template_when_repeated() -> None:
    req = Requirement(
        id="delivery",
        name="款项交付",
        legal_basis=(),
        article_ids=(),
        facts_to_collect=(),
        questions=("第一句问法？", "换个问法？"),
        complete_when="",
        conflict_rules="",
        missing_impact="",
    )
    again = ChatState(case_type="测试案由", last_asked="delivery")
    assert next_question(again, REQ_SET, req) == "换个问法？"

    other = ChatState(case_type="测试案由", last_asked="intent")
    assert next_question(other, REQ_SET, req) == "第一句问法？"


def test_saying_how_would_i_know_counts_as_unable() -> None:
    """「这我怎么知道」这类反问也要算用户答不上来。"""
    from app.services.state import is_unable

    assert is_unable("这我怎么知道，撬锁又不是什么麻烦事")
    assert is_unable("不了解")
    assert not is_unable("银行转账的，一次给清")


def test_next_requirement_skips_skipped_items() -> None:
    """用户说过「记不清」的要件不再追问，否则对话会原地打转。"""
    status = {"intent": "known", "delivery": "skipped", "limit": "unknown"}
    assert next_requirement(REQ_SET, status).id == "limit"

    all_done = {"intent": "known", "delivery": "skipped", "limit": "skipped"}
    assert next_requirement(REQ_SET, all_done) is None


def test_next_requirement_prefers_conflicting() -> None:
    status = {"intent": "unknown", "delivery": "conflicting", "limit": "unknown"}
    assert next_requirement(REQ_SET, status).id == "delivery"


def test_decide_mode_transitions() -> None:
    fresh = ChatState(case_type="测试案由", round=1)
    assert decide_mode(fresh, REQ_SET, "借了五万") == "ask"

    all_known = ChatState(
        case_type="测试案由",
        req_status={"intent": "known", "delivery": "known", "limit": "known"},
    )
    assert decide_mode(all_known, REQ_SET, "好的") == "formal"

    assert decide_mode(fresh, None, "今天天气怎么样") == "answer"
    assert decide_mode(fresh, REQ_SET, "别问了，直接给结论") == "conditional"

    too_long = ChatState(case_type="测试案由", round=MAX_ROUNDS)
    assert decide_mode(too_long, REQ_SET, "还在说") == "conditional"

    # 要件比 MAX_ROUNDS 多的清单，必须保证每个要件都有机会被问到
    seven = RequirementSet(
        case_type="七要件案由",
        display_name="七要件案由",
        lawyer_id="chuck",
        disclaimer="",
        requirements=tuple(
            _req(f"r{index}", f"要件{index}", ("民法典-595",)) for index in range(7)
        ),
    )
    seventh = ChatState(case_type="七要件案由", round=7)
    assert decide_mode(seventh, seven, "还在说") == "ask"
    eighth = ChatState(case_type="七要件案由", round=8)
    assert decide_mode(eighth, seven, "还在说") == "conditional"

    conflicted = ChatState(
        case_type="测试案由", conflicts=[{"req_id": "intent", "previous": "借款", "current": "投资"}]
    )
    assert decide_mode(conflicted, REQ_SET, "嗯") == "clarify"
