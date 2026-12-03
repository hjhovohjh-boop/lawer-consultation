"""合同审查接口：解析合同 → 逐条款检索 → 模型按要件核查 → 引用白名单校验。

与咨询模式共用同一份要件清单（买卖合同纠纷），区别只是：
咨询是「对人追问」，审查是「对文本核查」。
"""

from __future__ import annotations

import base64
import binascii
import logging
from typing import Any

from fastapi import APIRouter, HTTPException

from app.models import (
    ReviewDebug,
    ReviewFinding,
    ReviewMissing,
    ReviewRequest,
    ReviewResponse,
    RetrievedArticle,
)
from app.services import contract, llm, query_expansion, requirements, retrieval, routing

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["review"])

CONTRACT_CASE_TYPE = "买卖合同纠纷"
# 每条条款各自检索几条，合并后去重
TOP_K_PER_CLAUSE = 5
# 交给模型的候选法条上限
MAX_REVIEW_ARTICLES = 20
# 要件必选条文上限（与咨询模式口径一致：每个要件第 1 条 + 骨干条文）
MAX_REQUIRED_ARTICLES = 12
DEFAULT_SUMMARY = "未发现有明确法律依据的问题"
_RISK_ORDER = {"high": 0, "medium": 1, "low": 2}


@router.post("/review", response_model=ReviewResponse)
async def review_endpoint(request: ReviewRequest) -> ReviewResponse:
    """审查一份买卖合同，返回问题清单、缺失条款与总体提示。"""
    lawyer = routing.get_lawyer(request.lawyer_id)
    if lawyer is None:
        raise HTTPException(status_code=400, detail=f"未知的律师 id：{request.lawyer_id}")

    stats = retrieval.article_count()
    if int(stats.get("total", 0)) == 0:
        raise HTTPException(
            status_code=503, detail="法条库为空，请先运行 scripts/build_laws.py 导入法条"
        )

    # 1. 解析文件（全程在内存中完成，不落盘）
    try:
        raw = base64.b64decode(request.content_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="文件内容解析失败，请重新上传") from None
    try:
        text = contract.extract_text(request.filename, raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    text, truncated = contract.truncate(text)
    if not text.strip():
        raise HTTPException(status_code=400, detail="文件里没有可识别的文字")

    # 2. 只支持买卖合同，识别不出就明确拒绝，避免误审
    contract_type = contract.detect_contract_type(text)
    if contract_type is None:
        raise HTTPException(
            status_code=400,
            detail="目前只支持买卖合同。这份文件里没有识别到出卖人、买受人、货物、价款等买卖合同特征，为避免误审暂不处理。",
        )

    req_set = requirements.get(CONTRACT_CASE_TYPE)
    if req_set is None:
        raise HTTPException(
            status_code=503, detail=f"要件清单缺失：config/requirements/{CONTRACT_CASE_TYPE}.yaml"
        )

    # 3. 切分条款并检索候选法条
    clauses = contract.split_clauses(text)
    if not clauses:
        raise HTTPException(status_code=400, detail="没能从合同里切出条款，请确认是文字版合同")
    candidates = _collect_candidates(clauses, req_set)
    if not candidates:
        raise HTTPException(status_code=503, detail="检索不到可用法条，请检查法条库是否完整")

    # 4. 一次调用完成审查
    prompt = llm.render_prompt(
        llm.load_prompt("review.md"),
        CONTRACT_TYPE=contract_type,
        REQUIREMENTS=_format_requirements(req_set),
        ARTICLES=_format_articles(candidates),
        CONTRACT=_format_contract(clauses),
    )
    messages = [
        {"role": "system", "content": "你是合同审查助手，只输出 JSON 对象，不要输出解释。"},
        {"role": "user", "content": prompt},
    ]
    try:
        data = await llm.chat_json(
            messages,
            request.model,
            json_mode_hint='只输出 JSON 对象 {"findings": [...], "missing": [...], "summary": ""}',
        )
    except llm.LLMJSONError:
        logger.warning("合同审查返回非法 JSON lawyer=%s", lawyer.id)
        raise HTTPException(status_code=502, detail="模型返回内容不是合法 JSON，请重试或更换模型") from None
    except llm.LLMError as exc:
        logger.info("合同审查调用失败 lawyer=%s status=%d", lawyer.id, exc.http_status)
        raise HTTPException(status_code=exc.http_status, detail=exc.message) from None

    # 5. 引用白名单校验：编造的条号剔除，没有依据的问题整条丢弃
    allowed = {article.id for article in candidates}
    hallucinated: list[str] = []
    findings = _clean_findings(data.get("findings"), req_set, allowed, hallucinated)
    missing = _clean_missing(data.get("missing"), req_set)
    summary = str(data.get("summary") or "").strip() or DEFAULT_SUMMARY

    logger.info(
        "review lawyer=%s chars=%d clauses=%d articles=%d findings=%d hallucinated=%d",
        lawyer.id, len(text), len(clauses), len(candidates), len(findings), len(hallucinated),
    )
    return ReviewResponse(
        contract_type=contract_type,
        findings=findings,
        missing=missing,
        summary=summary,
        debug=ReviewDebug(
            chars=len(text),
            clauses=len(clauses),
            articles=len(candidates),
            truncated=truncated,
            hallucinated=hallucinated,
        ),
    )


def _rows(ids: list[str]) -> list[RetrievedArticle]:
    """按 id 直取法条原文。"""
    return [
        RetrievedArticle(
            id=row["id"], law=row["law"], article=row["article"], text=row["text"], score=0.0
        )
        for row in retrieval.get_by_ids(ids)
    ]


def _required_articles(req_set: requirements.RequirementSet) -> list[RetrievedArticle]:
    """要件必选条文：每个要件第 1 条依据 + 案由骨干条文。"""
    ids: list[str] = []
    for item in req_set.requirements:
        if item.article_ids and item.article_ids[0] not in ids:
            ids.append(item.article_ids[0])
    rule = query_expansion.get_case(req_set.case_type)
    if rule is not None:
        for article_id in rule.anchors:
            if article_id not in ids:
                ids.append(article_id)
    return _rows(ids[:MAX_REQUIRED_ARTICLES])


def _collect_candidates(
    clauses: list[contract.Clause], req_set: requirements.RequirementSet
) -> list[RetrievedArticle]:
    """必选条文在前，逐条款 BM25 召回在后，按 id 去重。"""
    picked: dict[str, RetrievedArticle] = {}
    for article in _required_articles(req_set):
        picked.setdefault(article.id, article)
    for clause in clauses:
        for article in retrieval.search(
            clause.text[:200], top_k=TOP_K_PER_CLAUSE, domain=CONTRACT_CASE_TYPE
        ):
            picked.setdefault(article.id, article)
    return list(picked.values())[:MAX_REVIEW_ARTICLES]


def _format_requirements(req_set: requirements.RequirementSet) -> str:
    lines: list[str] = []
    for item in req_set.requirements:
        facts = "、".join(item.facts_to_collect) or "（未定义）"
        lines.append(f"- {item.id} | {item.name} | 需要确认：{facts}")
    return "\n".join(lines)


def _format_articles(articles: list[RetrievedArticle]) -> str:
    return "\n".join(f"{item.id} | {item.law} | {item.article} | {item.text}" for item in articles)


def _format_contract(clauses: list[contract.Clause]) -> str:
    return "\n\n".join(f"【{item.title}】\n{item.text}" for item in clauses)


def _clean_findings(
    raw: Any,
    req_set: requirements.RequirementSet,
    allowed: set[str],
    hallucinated: list[str],
) -> list[ReviewFinding]:
    """校验每条问题：条款号、问题描述、至少一个真实法条，缺一即丢弃。"""
    if not isinstance(raw, list):
        return []
    findings: list[ReviewFinding] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        clause = str(item.get("clause") or "").strip()
        issue = str(item.get("issue") or "").strip()
        if not clause or not issue:
            continue

        basis_raw = item.get("legal_basis")
        basis_list = [str(value).strip() for value in basis_raw] if isinstance(basis_raw, list) else []
        valid: list[str] = []
        for article_id in basis_list:
            if article_id in allowed:
                if article_id not in valid:
                    valid.append(article_id)
            elif article_id and article_id not in hallucinated:
                hallucinated.append(article_id)
        if not valid:  # 没有真实依据的问题不输出
            continue

        risk = str(item.get("risk") or "medium").strip().lower()
        if risk not in _RISK_ORDER:
            risk = "medium"
        req_id = str(item.get("req_id") or "").strip()
        if req_id and req_set.get(req_id) is None:
            req_id = ""
        findings.append(
            ReviewFinding(
                clause=clause,
                req_id=req_id,
                issue=issue,
                risk=risk,
                legal_basis=valid,
                suggestion=str(item.get("suggestion") or "").strip(),
            )
        )
    findings.sort(key=lambda item: _RISK_ORDER[item.risk])
    return findings


def _clean_missing(raw: Any, req_set: requirements.RequirementSet) -> list[ReviewMissing]:
    """缺失项必须是清单里真实存在的要件，名称由后端补全，杜绝自造条款名。"""
    if not isinstance(raw, list):
        return []
    missing: list[ReviewMissing] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        req_id = str(item.get("req_id") or "").strip()
        requirement = req_set.get(req_id)
        if requirement is None or req_id in seen:
            continue
        seen.add(req_id)
        impact = str(item.get("impact") or "").strip() or (requirement.missing_impact or "")
        missing.append(ReviewMissing(req_id=req_id, item=requirement.name, impact=impact))
    return missing
