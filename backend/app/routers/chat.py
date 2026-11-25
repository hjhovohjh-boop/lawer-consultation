"""POST /api/chat：无状态多律师问答（阶段一最小链路）。

流程：轮数 +1 → BM25 召回 Top15 → LLM 重排 Top5（失败降级）→ LLM 生成 → 引用校验 → 返回新状态。
阶段一不含事实抽取与要件状态机，`req_status` 原样透传。
"""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, HTTPException

from app.models import (
    ChatRequest,
    ChatResponse,
    Citation,
    DebugInfo,
    ModelConfig,
    RetrievedArticle,
)
from app.services import llm, retrieval, routing, state as state_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["chat"])

TOP_K_RETRIEVE = 15
TOP_K_RERANK = 5
MAX_CITATION_ID_LENGTH = 80

# [[民法典-667]] 形式的引用标记
_CITATION_RE = re.compile(r"\[\[([^\[\]]{1," + str(MAX_CITATION_ID_LENGTH) + r"})\]\]")
# 剔除标记后可能残留的多余空白
_SPACE_RUN_RE = re.compile(r"[ \t]{2,}")
_BLANK_RUN_RE = re.compile(r"\n{3,}")
# 中文标点前的多余空格（标记被删除后容易遗留）
_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([，。；：、！？）】」』])")
# 两个汉字之间的多余空格（同样由标记删除产生，中文正文里不需要）
_SPACE_BETWEEN_CJK_RE = re.compile(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])")

NO_ARTICLE_PLACEHOLDER = "（本轮未检索到可用法条，请不要引用任何法条编号）"


def _format_candidates(articles: list[RetrievedArticle]) -> str:
    """把候选法条拼成重排提示词里的列表文本。"""
    lines: list[str] = []
    for article in articles:
        text = article.text.replace("\n", " ")
        lines.append(f"{article.id} | {article.law} | {article.article} | {text}")
    return "\n".join(lines)


def _format_articles(articles: list[RetrievedArticle]) -> str:
    """把交给模型引用的法条原文拼成块（保留分段，便于模型理解）。"""
    blocks: list[str] = []
    for article in articles:
        blocks.append(
            f"[{article.id}] {article.law} {article.article}\n{article.text}"
        )
    return "\n\n".join(blocks)


def _format_style_samples(samples: list[str]) -> str:
    """把风格样例拼成编号列表。"""
    if not samples:
        return "（无风格样例）"
    return "\n".join(f"{index}. {sample}" for index, sample in enumerate(samples, start=1))


def _pick_ids(data: dict, by_id: dict[str, RetrievedArticle]) -> list[RetrievedArticle]:
    """从模型返回的 {"ids": [...]} 中取出合法且去重的 Top5。"""
    raw = data.get("ids")
    if not isinstance(raw, list):
        return []
    picked: list[RetrievedArticle] = []
    seen: set[str] = set()
    for item in raw:
        candidate_id = str(item).strip()
        if candidate_id in seen:
            continue
        article = by_id.get(candidate_id)
        if article is None:
            continue
        seen.add(candidate_id)
        picked.append(article)
        if len(picked) >= TOP_K_RERANK:
            break
    return picked


async def _rerank(
    candidates: list[RetrievedArticle], message: str, model_config: ModelConfig
) -> tuple[list[RetrievedArticle], bool]:
    """LLM 重排：返回（Top5，是否降级）。"""
    if not candidates:
        return [], False
    if len(candidates) <= TOP_K_RERANK:
        return list(candidates), False

    prompt = llm.render_prompt(
        llm.load_prompt("rerank.md"),
        QUESTION=message,
        COUNT=str(len(candidates)),
        CANDIDATES=_format_candidates(candidates),
    )
    messages = [
        {"role": "system", "content": "你是法律检索结果重排助手，只输出 JSON 对象，不要输出解释。"},
        {"role": "user", "content": prompt},
    ]
    by_id = {article.id: article for article in candidates}

    for attempt in range(2):
        try:
            data = await llm.chat_json(
                messages, model_config, json_mode_hint='只输出 JSON 对象 {"ids": [...]}'
            )
        except llm.LLMJSONError:
            logger.warning("重排返回非法 JSON（第 %d 次尝试）", attempt + 1)
            continue
        except llm.LLMError as exc:
            logger.warning("重排调用失败，降级为 BM25 前 %d 条：%s", TOP_K_RERANK, exc.message)
            return list(candidates[:TOP_K_RERANK]), True

        picked = _pick_ids(data, by_id)
        if picked:
            return picked, False
        logger.warning("重排未返回可用 id（第 %d 次尝试）", attempt + 1)

    logger.warning("重排两次均失败，降级为 BM25 前 %d 条", TOP_K_RERANK)
    return list(candidates[:TOP_K_RERANK]), True


def _resolve_citations(
    reply: str, candidates: list[RetrievedArticle]
) -> tuple[str, list[Citation], list[str]]:
    """校验引用标记：只保留候选集内的 id，其余记为幻觉并从正文剔除。"""
    by_id = {article.id: article for article in candidates}
    citations: list[Citation] = []
    hallucinated: list[str] = []
    seen: set[str] = set()

    def _replace(match: re.Match[str]) -> str:
        candidate_id = match.group(1).strip()
        article = by_id.get(candidate_id)
        if article is not None:
            if candidate_id not in seen:
                seen.add(candidate_id)
                citations.append(
                    Citation(
                        id=article.id,
                        law=article.law,
                        article=article.article,
                        text=article.text,
                    )
                )
        elif candidate_id and candidate_id not in hallucinated:
            hallucinated.append(candidate_id)
        # 标记本身不展示给用户（前端用引用卡片渲染原文）
        return ""

    cleaned = _CITATION_RE.sub(_replace, reply or "")
    cleaned = _SPACE_RUN_RE.sub(" ", cleaned)
    cleaned = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", cleaned)
    cleaned = _SPACE_BETWEEN_CJK_RE.sub("", cleaned)
    cleaned = _BLANK_RUN_RE.sub("\n\n", cleaned).strip()
    return cleaned, citations, hallucinated


async def _generate(
    lawyer, request: ChatRequest, candidates: list[RetrievedArticle], history_text: str
) -> str:
    """调用模型生成回答正文。"""
    articles_text = _format_articles(candidates) if candidates else NO_ARTICLE_PLACEHOLDER
    prompt = llm.render_prompt(
        llm.load_prompt("generate.md"),
        LAWYER_NAME=lawyer.name,
        LAWYER_DOMAIN="、".join(lawyer.domain) if lawyer.domain else "综合法律咨询",
        LAWYER_TAGLINE=lawyer.tagline or "",
        QUESTION=request.message.strip(),
        HISTORY=history_text,
        ROUND=str(request.state.round + 1),
        ARTICLE_COUNT=str(len(candidates)),
        ARTICLES=articles_text,
        STYLE_SAMPLES=_format_style_samples(lawyer.style_samples),
    )
    messages = [
        {
            "role": "system",
            "content": (
                f"你是{lawyer.name}，一位中国执业律师。"
                "回答必须依据给定的法条原文，不得编造法条编号，不得教唆违法。"
            ),
        },
        {"role": "user", "content": prompt},
    ]
    return await llm.chat(messages, request.model)


@router.post("/chat", response_model=ChatResponse, summary="多律师问答（无状态）")
async def chat_endpoint(request: ChatRequest) -> ChatResponse:
    """处理一轮问答，服务端不保存任何会话内容。"""
    message = (request.message or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="消息不能为空")

    lawyer = routing.get_lawyer(request.lawyer_id)
    if lawyer is None:
        raise HTTPException(status_code=400, detail=f"未知的律师 id：{request.lawyer_id}")

    stats = retrieval.article_count()
    if int(stats.get("total", 0)) == 0:
        raise HTTPException(
            status_code=503, detail="法条库为空，请先运行 scripts/build_laws.py 导入法条"
        )

    # 1. 轮数 +1（其余状态原样透传）
    current_state = state_service.next_round(request.state)

    # 2. BM25 召回 Top15
    query = state_service.build_retrieval_query(message, request.state.history)
    candidates = retrieval.search(query, top_k=TOP_K_RETRIEVE)
    logger.info(
        "chat lawyer=%s round=%d query_len=%d retrieved=%d",
        lawyer.id,
        current_state.round,
        len(query),
        len(candidates),
    )

    # 3. LLM 重排 Top5（失败降级为 BM25 前 5）
    top_articles, rerank_fallback = await _rerank(candidates, message, request.model)

    # 4. 生成回答
    history_text = state_service.format_history(request.state.history)
    try:
        raw_reply = await _generate(lawyer, request, top_articles, history_text)
    except llm.LLMError as exc:
        logger.info("生成阶段失败 lawyer=%s status=%d", lawyer.id, exc.http_status)
        raise HTTPException(status_code=exc.http_status, detail=exc.message) from None

    # 5. 引用校验
    reply, citations, hallucinated = _resolve_citations(raw_reply, top_articles)
    if not reply:
        reply = "抱歉，本次没有生成有效回答，请重试或更换模型。"

    # 6. 更新历史（截断保留最近 10 条）
    final_state = state_service.append_turn(current_state, message, reply)

    debug = DebugInfo(
        retrieved=[article.id for article in candidates],
        reranked=[article.id for article in top_articles],
        extraction={"updates": []},
        coverage=None,
        mode="answer",
        rerank_fallback=rerank_fallback,
        hallucinated=hallucinated,
    )

    return ChatResponse(
        reply=reply,
        citations=citations,
        state=final_state,
        route_hint=None,
        debug=debug,
    )
