"""口语词表、案由初判与查询扩展的测试。"""

from __future__ import annotations

import json

import pytest

from app import DEFAULT_LAW_DIR
from app.models import Lawyer
from app.services import query_expansion, routing
from app.services.retrieval import LawIndexService

LAWYER = Lawyer(id="test", name="测试律师")

ROWS = [
    {
        "id": "劳动合同法-37",
        "law": "中华人民共和国劳动合同法",
        "article": "第三十七条",
        "text": "劳动者提前三十日以书面形式通知用人单位，可以解除劳动合同。",
    },
    {
        "id": "劳动合同法-87",
        "law": "中华人民共和国劳动合同法",
        "article": "第八十七条",
        "text": "用人单位违反本法规定解除或者终止劳动合同的，应当依照本法第四十七条规定的经济补偿标准的二倍向劳动者支付赔偿金。",
    },
]


def test_detect_case_by_colloquial_words() -> None:
    assert query_expansion.detect_case("公司把我开除了") is not None
    assert query_expansion.detect_case("公司把我开除了").id == "违法解除劳动合同"
    assert query_expansion.detect_case("老板天天让我加班还不给加班费").id == "加班费"
    assert query_expansion.detect_case("我在工地上班时从架子上摔下来受伤了").id == "工伤"
    assert query_expansion.detect_case("朋友借我五万两年没还").id == "民间借贷纠纷"


def test_detect_case_prefers_sale_when_goods_money_mentioned() -> None:
    """「货款」指向买卖，「不还」是泛词；字数打平时不能把买卖判成借贷。"""
    assert query_expansion.detect_case("他欠我三万货款一直不还").id == "买卖合同纠纷"
    assert query_expansion.detect_case("供应商迟延交货一个月了").id == "买卖合同纠纷"
    assert query_expansion.detect_case("交了五万定金对方不发货").id == "买卖合同纠纷"
    # 反向守住：纯借钱的话仍归民间借贷
    assert query_expansion.detect_case("朋友借我五万两年没还").id == "民间借贷纠纷"


def test_detect_case_labor_phrasings() -> None:
    """「不跟我签合同」要说人话，但不能把商事合同问题抢走。"""
    assert query_expansion.detect_case("公司一直不跟我签合同，干了两年").id == "违法解除劳动合同"
    assert query_expansion.detect_case("入职半年单位没签劳动合同").id == "违法解除劳动合同"
    assert query_expansion.detect_case("跟供应商签合同要注意什么").id == "买卖合同纠纷"


def test_detect_case_scam_phrasings() -> None:
    """诈骗的多种口语说法都要认出来，帮人收款这类共犯情形也算诈骗案由。"""
    assert query_expansion.detect_case("我在网上刷单被骗了三万").id == "诈骗罪"
    assert query_expansion.detect_case("冒充公检法说我涉嫌洗钱让我转钱").id == "诈骗罪"
    assert query_expansion.detect_case("帮朋友收款转钱会不会算诈骗").id == "诈骗罪"
    assert query_expansion.detect_case("有人偷了我的电动车").id == "盗窃罪"


def test_detect_case_theft_phrasings() -> None:
    """盗窃与诈骗不能互相抢：偷是违背意志取得，骗是自愿交付。"""
    assert query_expansion.detect_case("我电动车被偷了").id == "盗窃罪"
    assert query_expansion.detect_case("有人撬锁进我家偷东西").id == "盗窃罪"
    assert query_expansion.detect_case("两年内偷了三次手机").id == "盗窃罪"
    assert query_expansion.detect_case("网上刷单被骗三万").id == "诈骗罪"


def test_detect_case_returns_none_for_unrelated_text() -> None:
    assert query_expansion.detect_case("今天天气怎么样") is None
    assert query_expansion.detect_case("") is None


def test_detect_department_by_keywords() -> None:
    assert query_expansion.detect_department("我朋友过失杀人会被判多少年") == "通用刑事"
    assert query_expansion.detect_department("公司拖欠我工资还把我开除了") == "通用劳动"
    assert query_expansion.detect_department("签了合同对方一直不付货款") == "通用商事"
    assert query_expansion.detect_department("邻居家漏水把我家淹了") == "通用民事"
    assert query_expansion.detect_department("今天天气怎么样") is None


def test_labor_keywords_beat_generic_contract_word() -> None:
    """「劳动合同」不能被「合同」抢到商事模板去。"""
    assert query_expansion.detect_department("公司没跟我签劳动合同") == "通用劳动"


def test_expand_terms_maps_colloquial_to_legal_words() -> None:
    terms = query_expansion.expand_terms("公司把我开除了")
    assert "解除劳动合同" in terms
    assert "赔偿金" in terms


def test_expand_terms_empty_when_nothing_matches() -> None:
    assert query_expansion.expand_terms("今天天气怎么样") == []


def test_detect_domain_wraps_case_rule() -> None:
    assert routing.detect_domain(LAWYER, "公司把我开除了") == "违法解除劳动合同"
    assert routing.detect_domain(LAWYER, "今天天气怎么样") is None


def test_colloquial_query_recalls_violation_article(tmp_path) -> None:
    """口语问题要能召回「违法解除」条文，而不是只召回「劳动者辞职」条文。"""
    (tmp_path / "劳动合同法.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in ROWS),
        encoding="utf-8",
    )
    index = LawIndexService(directory=tmp_path)
    index.reload()

    ids = [item.id for item in index.search("公司把我开除了", top_k=2, domain="违法解除劳动合同")]
    assert "劳动合同法-87" in ids


def test_unknown_domain_does_not_break_search(tmp_path) -> None:
    (tmp_path / "劳动合同法.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in ROWS),
        encoding="utf-8",
    )
    index = LawIndexService(directory=tmp_path)
    index.reload()
    assert index.search("劳动合同", top_k=2, domain="不存在的案由")


@pytest.mark.skipif(
    not any(DEFAULT_LAW_DIR.glob("*.jsonl")),
    reason="真实法条库未构建（运行 scripts/build_laws.py 后再测）",
)
def test_real_library_recalls_key_articles() -> None:
    """回归测试：这些口语问题曾经排在 Top15 之外，改检索时不能退步。"""
    index = LawIndexService(directory=DEFAULT_LAW_DIR)
    index.reload()
    cases = {
        "朋友借我5万块钱，两年了一直不还": ["民法典-675"],
        "公司没提前通知就把我开除了": ["劳动合同法-87"],
        "买到假货对方不退款": ["民法典-617"],
        "我买了一批货有质量问题对方不退钱": ["民法典-615", "民法典-617"],
        "交了五万定金对方不发货": ["民法典-587", "民法典-598"],
        "公司说我严重违纪把我辞退了": ["劳动合同法-39"],
        "入职半年没签劳动合同能要二倍工资吗": ["劳动合同法-82"],
        "帮朋友收款转钱会不会算诈骗": ["诈骗解释-7"],
        "有人撬锁进我家偷东西": ["刑法-264", "盗窃解释-3"],
        "网上刷单被骗了三万": ["刑法-266"],
        "加班到晚上十点公司不给加班费": ["劳动法-44"],
    }
    for question, expected in cases.items():
        domain = routing.detect_domain(LAWYER, question)
        ids = [item.id for item in index.search(question, top_k=15, domain=domain)]
        assert domain is not None, question
        for article_id in expected:
            assert article_id in ids, f"{question} 未召回 {article_id}"
