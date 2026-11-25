"""BM25 检索的单元测试（使用临时法条库，不依赖真实数据）。"""

from __future__ import annotations

import json

import pytest

from app.services.retrieval import LawIndexService

ROWS = [
    {
        "id": "民法典-667",
        "law": "中华人民共和国民法典",
        "article": "第六百六十七条",
        "text": "借款合同是借款人向贷款人借款，到期返还借款并支付利息的合同。",
        "effective_from": "2021-01-01",
        "effective_to": None,
        "source_url": "",
    },
    {
        "id": "民法典-675",
        "law": "中华人民共和国民法典",
        "article": "第六百七十五条",
        "text": "借款人应当按照约定的期限返还借款。",
        "effective_from": "2021-01-01",
        "effective_to": None,
        "source_url": "",
    },
    {
        "id": "合同法-206",
        "law": "中华人民共和国合同法",
        "article": "第二百零六条",
        "text": "借款人应当按照约定的期限返还借款。",
        "effective_from": "1999-10-01",
        "effective_to": "2021-01-01",
        "source_url": "",
    },
    {
        "id": "测试法-1",
        "law": "测试法",
        "article": "第一条",
        "text": "鲸落校验词只出现在失效条文里。",
        "effective_from": "2000-01-01",
        "effective_to": "2020-01-01",
        "source_url": "",
    },
]


@pytest.fixture()
def service(tmp_path):
    (tmp_path / "民法典.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in ROWS),
        encoding="utf-8",
    )
    index = LawIndexService(directory=tmp_path)
    index.reload()
    return index


def test_expired_articles_are_filtered(service) -> None:
    assert service.article_count()["total"] == 2
    assert service.search("鲸落校验词", top_k=5) == []


def test_common_question_hits_related_articles(service) -> None:
    ids = [item.id for item in service.search("朋友借钱不还", top_k=5)]
    assert "民法典-675" in ids
    assert "民法典-667" in ids


def test_noise_query_returns_nothing(service) -> None:
    assert service.search("今天天气怎么样", top_k=5) == []


def test_law_name_boost_applies(service) -> None:
    results = service.search("借款 民法典", top_k=5)
    assert results[0].id == "民法典-667"
    assert results[0].score == pytest.approx(1.2, rel=1e-6)


def test_hits_with_zero_normalized_score_are_kept(service) -> None:
    # 两条都命中「借款」，归一化会把最低分压成 0.0，仍必须返回
    results = service.search("借款", top_k=2)
    assert len(results) == 2
    assert any(item.score == 0.0 for item in results)
