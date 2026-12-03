"""合同审查：解析、切分、接口与引用校验的测试。"""

from __future__ import annotations

import asyncio
import base64
import io
import json

import pytest
from fastapi import HTTPException

from app import DEFAULT_LAW_DIR as _DEFAULT_LAWS
from app.models import ModelConfig, ReviewRequest
from app.routers import review as review_router
from app.services import contract, llm, requirements, retrieval
from app.services.retrieval import LawIndexService

ROWS = [
    {
        "id": "民法典-615",
        "law": "中华人民共和国民法典",
        "article": "第六百一十五条",
        "text": "出卖人应当按照约定的质量要求交付标的物。",
    },
    {
        "id": "民法典-617",
        "law": "中华人民共和国民法典",
        "article": "第六百一十七条",
        "text": "出卖人交付的标的物不符合质量要求的，买受人可以请求承担违约责任。",
    },
]

CONTRACT_TEXT = """买卖合同

第一条 标的物
出卖人向买受人供应服务器一批，货款共计十万元。

第二条 交付
出卖人应于合同签订后三十日内交付货物，买受人验收后付款。
"""


def _request(text: str = CONTRACT_TEXT, filename: str = "合同.txt") -> ReviewRequest:
    return ReviewRequest(
        lawyer_id="chuck",
        filename=filename,
        content_b64=base64.b64encode(text.encode("utf-8")).decode(),
        model=ModelConfig(
            base_url="https://api.deepseek.com",
            api_key="sk-test-should-not-leak",
            model="deepseek-v4-flash",
        ),
    )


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


def test_split_clauses_by_article_number() -> None:
    clauses = contract.split_clauses(CONTRACT_TEXT)
    assert [item.title for item in clauses][:2] == ["第一条", "第二条"]
    assert "服务器" in clauses[0].text


def test_split_clauses_falls_back_to_blank_line() -> None:
    clauses = contract.split_clauses("甲方供货一批。\n\n乙方付款十万元。")
    assert [item.title for item in clauses] == ["第1段", "第2段"]


def test_detect_contract_type_only_accepts_sale() -> None:
    assert contract.detect_contract_type(CONTRACT_TEXT) == "买卖合同"
    assert contract.detect_contract_type("租赁合同：出租人将房屋交承租人使用，租金每月三千。") is None


def test_extract_text_decodes_gbk() -> None:
    data = CONTRACT_TEXT.encode("gb18030")
    assert "出卖人" in contract.extract_text("合同.txt", data)


def test_extract_text_reads_docx() -> None:
    from docx import Document

    document = Document()
    document.add_paragraph("第一条 标的物")
    document.add_paragraph("出卖人向买受人供应设备，货款五万元。")
    buffer = io.BytesIO()
    document.save(buffer)

    text = contract.extract_text("合同.docx", buffer.getvalue())
    assert "出卖人" in text


def test_extract_text_rejects_pdf() -> None:
    with pytest.raises(ValueError):
        contract.extract_text("合同.pdf", b"%PDF-1.4")


def test_truncate_marks_and_cuts_at_boundary() -> None:
    text = "第一条 " + "甲" * 100 + "\n第二条 " + "乙" * 100
    head, truncated = contract.truncate(text, limit=120)
    assert truncated
    assert len(head) <= 120


def test_review_rejects_non_sale_contract(law_service) -> None:
    request = _request("租赁合同：出租人将房屋交承租人使用。")
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(review_router.review_endpoint(request))
    assert exc_info.value.status_code == 400
    assert "买卖合同" in exc_info.value.detail


def test_review_filters_hallucinated_and_unsupported_findings(law_service, monkeypatch) -> None:
    async def fake_chat_json(messages, config, json_mode_hint=None):
        return {
            "findings": [
                {
                    "clause": "第一条",
                    "req_id": "quality",
                    "issue": "未约定质量标准",
                    "risk": "high",
                    "legal_basis": ["民法典-615"],
                    "suggestion": "补充质量标准与验收期限",
                },
                {
                    "clause": "第二条",
                    "issue": "编造依据",
                    "risk": "low",
                    "legal_basis": ["民法典-999"],
                },
                {"clause": "", "issue": "没有条款号", "legal_basis": ["民法典-615"]},
            ],
            "missing": [
                {"req_id": "limitation", "impact": "管辖不明"},
                {"req_id": "不存在的要件", "impact": "x"},
            ],
            "summary": "共 1 条高风险",
        }

    monkeypatch.setattr(llm, "chat_json", fake_chat_json)

    response = asyncio.run(review_router.review_endpoint(_request()))

    assert response.contract_type == "买卖合同"
    assert [item.issue for item in response.findings] == ["未约定质量标准"]
    assert response.debug.hallucinated == ["民法典-999"]
    assert [item.req_id for item in response.missing] == ["limitation"]
    req_set = requirements.get("买卖合同纠纷")
    assert response.missing[0].item == req_set.get("limitation").name
    assert response.debug.clauses == 2


def test_candidates_include_penalty_adjustment_article() -> None:
    """违约金调整（585）不在任何要件的第 1 条里，必须靠骨干条文常驻进候选。"""
    if not any(_DEFAULT_LAWS.glob("*.jsonl")):
        pytest.skip("真实法条库未构建")
    req_set = requirements.get("买卖合同纠纷")
    clauses = contract.split_clauses("第四条 违约责任\n逾期付款每日按总价款百分之三支付违约金。")
    ids = [item.id for item in review_router._collect_candidates(clauses, req_set)]
    assert "民法典-585" in ids


def test_review_rejects_broken_json(law_service, monkeypatch) -> None:
    async def broken(messages, config, json_mode_hint=None):
        raise llm.LLMJSONError()

    monkeypatch.setattr(llm, "chat_json", broken)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(review_router.review_endpoint(_request()))
    assert exc_info.value.status_code == 502


def test_review_reports_truncation(law_service, monkeypatch) -> None:
    async def fake_chat_json(messages, config, json_mode_hint=None):
        return {"findings": [], "missing": [], "summary": "未发现有明确法律依据的问题"}

    monkeypatch.setattr(llm, "chat_json", fake_chat_json)
    monkeypatch.setattr(contract, "MAX_CONTRACT_CHARS", 60)

    long_text = CONTRACT_TEXT * 5
    response = asyncio.run(review_router.review_endpoint(_request(long_text)))
    assert response.debug.truncated
    assert response.summary == "未发现有明确法律依据的问题"
