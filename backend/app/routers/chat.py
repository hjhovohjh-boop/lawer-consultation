"""POST /api/chat：无状态的要件式多轮咨询。

每轮流程：
1. 轮数 +1（其余状态原样透传）；
2. 判断案由，加载对应要件清单；
3. LLM 抽取事实 → 代码合并状态（unknown / known / conflicting / skipped）；
4. 代码决定本轮模式：clarify（澄清矛盾）/ ask（继续追问）/ conditional（条件式意见）/ formal（正式意见）；
5. ask、clarify 直接返回模板问句，不调用模型；其余模式走检索 → 重排 → 生成 → 引用校验。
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
    ProgressItem,
    RequirementProgress,
    RetrievedArticle,
)
from app.services import (
    llm,
    query_expansion,
    requirements,
    retrieval,
    routing,
    state as state_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["chat"])

TOP_K_RETRIEVE = 20
TOP_K_RERANK = 6
# 交给模型的法条上限
MAX_ANSWER_ARTICLES = 14
# 强制注入的法条上限：每个要件第 1 条依据 + 案由骨干条文
MAX_PINNED_REQUIRED = 12
MAX_CITATION_ID_LENGTH = 80
# 同一个要件最多追问几次：问满仍无结果就标「说不清」，否则对话会原地打转
MAX_ASKS_PER_REQUIREMENT = 2
# 改写后的追问最长字数：超长说明模型跑偏，退回模板
MAX_QUESTION_CHARS = 70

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


# 校验 evidence 时忽略空白与标点，只比较实际文字
_PUNCT_RE = re.compile(r"[\s，。！？、；：“”‘’（）【】《》,.!?;:\"'()\[\]…—\-]+")

# 模型用这些词描述「用户没说什么」，写进 value 就是把没问到的伪装成已确认
_PLACEHOLDER_MARKERS = (
    "未说明", "未提及", "未明确", "未交代", "尚未说明", "没有说明",
    "均未", "不详", "无法确认", "无法判断",
)


def _compact(text: str) -> str:
    """去掉空白与标点，便于「原话片段是否真的出现过」的子串比较。"""
    return _PUNCT_RE.sub("", text or "")


def _keep_evidenced(
    items: list[dict], message: str, fields: tuple[str, ...]
) -> list[dict]:
    """只保留带 evidence 且 evidence 确实出现在用户消息里的条目。"""
    compact_message = _compact(message)
    kept: list[dict] = []
    for item in items:
        evidence = _compact(str(item.get("evidence") or ""))
        if len(evidence) < 2 or evidence not in compact_message:
            continue
        # 「均未说明」这类占位描述不是事实，留着会让要件假装已确认
        if any(marker in str(item.get("value") or "") for marker in _PLACEHOLDER_MARKERS):
            continue
        cleaned = {"req_id": str(item.get("req_id") or "").strip()}
        for field in fields:
            value = str(item.get(field) or "").strip()
            if value:
                cleaned[field] = value
        if cleaned["req_id"]:
            kept.append(cleaned)
    return kept


def _format_requirements(req_set: requirements.RequirementSet) -> str:
    """把要件清单拼成抽取提示词里的列表文本。"""
    lines: list[str] = []
    for item in req_set.requirements:
        facts = "、".join(item.facts_to_collect) or "（未定义）"
        known_when = item.complete_when or "用户明确说明相关事实"
        lines.append(f"- {item.id} | {item.name} | 需要确认：{facts} | 算已知：{known_when}")
    return "\n".join(lines)


def _progress(req_set, state) -> RequirementProgress | None:
    """把要件状态整理成前端右栏要用的结构。"""
    if req_set is None:
        return None
    items = [
        ProgressItem(
            id=item.id,
            name=item.name,
            status=state.req_status.get(item.id, "unknown"),
            value=str(state.facts.get(item.id) or ""),
        )
        for item in req_set.requirements
    ]
    return RequirementProgress(
        case_type=req_set.case_type,
        display_name=req_set.display_name,
        coverage=req_set.coverage(state.req_status),
        items=items,
    )


async def _phrase_question(
    lawyer, state, req_set, target, template: str, message: str, model_config: ModelConfig
) -> str:
    """把模板问句交给律师人设改写成口语；失败或跑偏时原样退回模板。

    问什么由代码决定（target 是要件），模型只改「怎么说」——
    这样既守住「人设不决定说什么」的硬约束，也不会连续几轮听到同一句模板。
    """
    prompt = llm.render_prompt(
        llm.load_prompt("phrasing.md"),
        LAWYER_NAME=lawyer.name,
        LAWYER_TAGLINE=lawyer.tagline or "",
        STYLE_SAMPLES="\n".join(f"- {item}" for item in lawyer.style_samples) or "（无）",
        FACTS=state_service.format_facts(state, req_set),
        MESSAGE=message,
        REQ_NAME=target.name if target else "澄清前后矛盾",
        TEMPLATE=template,
    )
    messages = [
        {"role": "system", "content": f"你在扮演律师{lawyer.name}，只负责把问题说得像人话。"},
        {"role": "user", "content": prompt},
    ]
    try:
        text = await llm.chat(messages, model_config)
    except llm.LLMError as exc:
        logger.warning("追问改写失败，退回模板：%s", exc.message)
        return template
    return _clean_question(text, template)


def _clean_question(text: str, fallback: str) -> str:
    """清洗改写结果：去引用标记、只取首行、限制长度，不合格就用模板。"""
    cleaned = _CITATION_RE.sub("", text or "").strip().strip("\"'“”‘’")
    cleaned = cleaned.splitlines()[0].strip() if cleaned else ""
    if not cleaned or len(cleaned) > MAX_QUESTION_CHARS:
        return fallback
    if cleaned[-1] not in "？?。！":
        cleaned += "？"
    return cleaned


async def _extract(
    state, req_set: requirements.RequirementSet, message: str, model_config: ModelConfig
) -> tuple[list[dict], list[dict]]:
    """调用模型抽取事实；任何失败都返回空结果，不打断本轮对话。"""
    last = req_set.get(state.last_asked or "")
    prompt = llm.render_prompt(
        llm.load_prompt("extract.md"),
        REQUIREMENTS=_format_requirements(req_set),
        FACTS=state_service.format_facts(state, req_set),
        LAST_QUESTION=f"{last.name}：{last.questions[0]}" if last and last.questions else "（无）",
        MESSAGE=message,
    )
    messages = [
        {"role": "system", "content": "你是法律咨询的信息抽取器，只输出 JSON 对象。"},
        {"role": "user", "content": prompt},
    ]
    for attempt in range(2):
        try:
            data = await llm.chat_json(
                messages,
                model_config,
                json_mode_hint='只输出 JSON 对象 {"updates": [...], "conflicts": [...]}',
            )
        except llm.LLMJSONError:
            logger.warning("事实抽取返回非法 JSON（第 %d 次尝试）", attempt + 1)
            continue
        except llm.LLMError as exc:
            logger.warning("事实抽取调用失败，本轮跳过更新：%s", exc.message)
            return [], []
        raw_updates = data.get("updates")
        raw_conflicts = data.get("conflicts")
        updates = (
            [item for item in raw_updates if isinstance(item, dict)]
            if isinstance(raw_updates, list)
            else []
        )
        conflicts = (
            [item for item in raw_conflicts if isinstance(item, dict)]
            if isinstance(raw_conflicts, list)
            else []
        )
        kept_updates = _keep_evidenced(updates, message, ("value", "status"))
        kept_conflicts = _keep_evidenced(conflicts, message, ("value", "reason"))
        if len(kept_updates) != len(updates) or len(kept_conflicts) != len(conflicts):
            logger.info(
                "抽取证据校验：updates %d→%d，conflicts %d→%d",
                len(updates), len(kept_updates), len(conflicts), len(kept_conflicts),
            )
        return kept_updates, kept_conflicts
    logger.warning("事实抽取两次均失败，本轮跳过更新")
    return [], []


async def _rerank(
    candidates: list[RetrievedArticle], message: str, model_config: ModelConfig
) -> tuple[list[RetrievedArticle], bool]:
    """LLM 重排：返回（Top6，是否降级）。"""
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


def _rows(ids: list[str]) -> list[RetrievedArticle]:
    """按 id 直取法条原文，取不到的跳过。"""
    return [
        RetrievedArticle(
            id=row["id"], law=row["law"], article=row["article"], text=row["text"], score=0.0
        )
        for row in retrieval.get_by_ids(ids)
    ]


def _pinned_articles(
    req_set: requirements.RequirementSet, state
) -> list[RetrievedArticle]:
    """取必须交给模型的法条：每个要件的第 1 条依据 + 该案由的骨干条文。

    两条规则：
    1. 每个要件至少进 1 条，否则条目上限会把清单后半段的要件饿死
       （买卖合同 7 个要件 28 条依据，按顺序截断时后 4 组一条都进不来）；
    2. 案由骨干条文常驻，不要求查询命中。案子叫「违法解除劳动合同」，
       87 条（二倍赔偿金）就必须在场——用户全程不说「赔偿金」三个字时，
       BM25 根本召回不到它，模型只能凭常识报数，等于没有出处。

    这些条文直接按 id 取原文，不经过 BM25，避免「用户说的口语检索不到」
    或「重排把关键条文挤出去」导致引用被误判为幻觉。
    """
    ordered = list(req_set.missing(state.req_status)) + [
        item for item in req_set.requirements if state.req_status.get(item.id) == "known"
    ]
    ids: list[str] = []
    for item in ordered:
        if item.article_ids and item.article_ids[0] not in ids:
            ids.append(item.article_ids[0])

    case_rule = query_expansion.get_case(req_set.case_type)
    if case_rule is not None:
        for article_id in case_rule.anchors:
            if article_id not in ids:
                ids.append(article_id)

    return _rows(ids[:MAX_PINNED_REQUIRED])


def _merge_candidates(
    pinned: list[RetrievedArticle], bm25: list[RetrievedArticle]
) -> list[RetrievedArticle]:
    """要件法条优先，BM25 结果去重后补齐。"""
    seen = {item.id for item in pinned}
    merged = list(pinned) + [item for item in bm25 if item.id not in seen]
    return merged[:TOP_K_RETRIEVE]


def _ensure_pinned(
    reranked: list[RetrievedArticle], pinned: list[RetrievedArticle]
) -> list[RetrievedArticle]:
    """保证必选要件法条一定交给模型：被重排挤出去时顶掉排名最靠后的一条。"""
    picked = list(reranked)[:MAX_ANSWER_ARTICLES]
    ids = {item.id for item in picked}
    missing = [item for item in pinned if item.id not in ids]
    if missing:
        picked = (missing + picked)[:MAX_ANSWER_ARTICLES]
    return picked


async def _generate(
    lawyer,
    request: ChatRequest,
    current_state,
    req_set: requirements.RequirementSet | None,
    mode: str,
    candidates: list[RetrievedArticle],
    history_text: str,
) -> str:
    """调用模型生成回答正文。"""
    articles_text = _format_articles(candidates) if candidates else NO_ARTICLE_PLACEHOLDER
    facts_text = state_service.format_facts(current_state, req_set) if req_set else "（无）"
    missing_text = (
        state_service.format_missing(current_state, req_set) if req_set else "（无要件清单）"
    )
    prompt = llm.render_prompt(
        llm.load_prompt("generate.md"),
        LAWYER_NAME=lawyer.name,
        LAWYER_DOMAIN="、".join(lawyer.domain) if lawyer.domain else "综合法律咨询",
        LAWYER_TAGLINE=lawyer.tagline or "",
        CASE_TYPE=req_set.display_name if req_set else "（未识别案由）",
        MODE=mode,
        FACTS=facts_text,
        MISSING=missing_text,
        QUESTION=request.message.strip(),
        HISTORY=history_text,
        ROUND=str(current_state.round),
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

    # 2. 案由：具体案由优先，判不出时回落到法律部门的通用模板
    domain = (current_state.case_type or "").strip() or routing.detect_domain(lawyer, message)
    req_set = requirements.get(domain)
    if req_set is None:
        department = routing.detect_department(message)
        req_set = requirements.get(department)
        if req_set is not None:
            domain = req_set.case_type
    if req_set is not None:
        current_state.case_type = req_set.case_type
        current_state = state_service.init_requirements(current_state, req_set)

    # 3. 事实抽取 → 代码合并状态（抽取失败不影响本轮）
    extraction: dict[str, list] = {"updates": [], "conflicts": []}
    if req_set is not None:
        updates, conflicts = await _extract(current_state, req_set, message, request.model)
        # 用户说「不知道 / 记不清」时，针对上一轮那个要件的抽取一律作废：
        # 那是「答不上来」，不是事实，留着会把要件假装成已确认并挡住跳过逻辑
        if state_service.is_unable(message) and current_state.last_asked:
            asked = current_state.last_asked
            dropped = [item for item in updates if str(item.get("req_id") or "") == asked]
            if dropped:
                logger.info("用户表示说不清，丢弃对 %s 的抽取 %d 条", asked, len(dropped))
                updates = [item for item in updates if str(item.get("req_id") or "") != asked]
        current_state = state_service.merge_extraction(current_state, req_set, updates, conflicts)
        current_state = state_service.mark_skipped(current_state, req_set, message)
        extraction = {"updates": updates, "conflicts": conflicts}

    # 4. 代码决定本轮模式（追问 / 澄清 / 条件式 / 正式 / 通用）
    mode = state_service.decide_mode(current_state, req_set, message)
    coverage = req_set.coverage(current_state.req_status) if req_set else None

    # 5. 追问与澄清：系统决定问哪个要件，律师人设只负责把话说得像人
    if req_set is not None and mode in ("ask", "clarify"):
        if mode == "clarify" and current_state.conflicts:
            target = req_set.get(current_state.conflicts[0].req_id)
            template = state_service.conflict_question(current_state, req_set)
            target_id = current_state.conflicts[0].req_id
            reply = await _phrase_question(
                lawyer, current_state, req_set, target, template, message, request.model
            )
        else:
            target = requirements.next_requirement(req_set, current_state.req_status)
            # 同一个要件已经问满上限还没结果，就别再纠缠，标成「说不清」换下一个
            while (
                target is not None
                and current_state.ask_counts.get(target.id, 0) >= MAX_ASKS_PER_REQUIREMENT
            ):
                logger.info("要件 %s 已追问 %d 次仍无结果，标记为说不清", target.id, MAX_ASKS_PER_REQUIREMENT)
                current_state = state_service.mark_skipped_id(current_state, target.id)
                target = requirements.next_requirement(req_set, current_state.req_status)
            if target is None:
                mode = "conditional"
                reply = ""
                target_id = None
            else:
                template = state_service.next_question(current_state, req_set, target)
                target_id = target.id
                counts = dict(current_state.ask_counts)
                counts[target.id] = counts.get(target.id, 0) + 1
                current_state.ask_counts = counts
                reply = await _phrase_question(
                    lawyer, current_state, req_set, target, template, message, request.model
                )
        if reply:
            current_state.last_asked = target_id
            final_state = state_service.append_turn(current_state, message, reply)
            logger.info(
                "chat lawyer=%s round=%d mode=%s ask=%s coverage=%s",
                lawyer.id, current_state.round, mode, target_id or "-", coverage,
            )
            return ChatResponse(
                reply=reply,
                citations=[],
                state=final_state,
                route_hint=None,
                progress=_progress(req_set, final_state),
                debug=DebugInfo(
                    domain=domain,
                    extraction=extraction,
                    coverage=coverage,
                    mode=mode,
                ),
            )

    # 6. 检索：要件法条优先，BM25 召回补齐
    query = state_service.build_retrieval_query(
        message,
        current_state.history,
        facts_text=state_service.facts_query_text(current_state.facts),
    )
    candidates = retrieval.search(query, top_k=TOP_K_RETRIEVE, domain=domain)
    required = _pinned_articles(req_set, current_state) if req_set else []
    pool = _merge_candidates(required, candidates)
    logger.info(
        "chat lawyer=%s round=%d domain=%s mode=%s query_len=%d retrieved=%d pinned=%d",
        lawyer.id, current_state.round, domain or "-", mode,
        len(query), len(pool), len(required),
    )

    # 7. LLM 重排（失败降级为前 6），并保证要件法条不被挤掉
    #    重排要看「案件全貌」：只给用户最后一句，定金这类早期事实会被判成无关
    top_articles, rerank_fallback = await _rerank(pool, query, request.model)
    top_articles = _ensure_pinned(top_articles, required)

    # 8. 生成回答
    history_text = state_service.format_history(current_state.history)
    try:
        raw_reply = await _generate(
            lawyer, request, current_state, req_set, mode, top_articles, history_text
        )
    except llm.LLMError as exc:
        logger.info("生成阶段失败 lawyer=%s status=%d", lawyer.id, exc.http_status)
        raise HTTPException(status_code=exc.http_status, detail=exc.message) from None

    # 9. 引用校验
    reply, citations, hallucinated = _resolve_citations(raw_reply, top_articles)
    if not reply:
        reply = "抱歉，本次没有生成有效回答，请重试或更换模型。"

    # 10. 更新历史（截断保留最近 10 条），本轮不再是追问
    current_state.last_asked = None
    final_state = state_service.append_turn(current_state, message, reply)

    debug = DebugInfo(
        domain=domain,
        retrieved=[article.id for article in pool],
        reranked=[article.id for article in top_articles],
        extraction=extraction,
        coverage=coverage,
        mode=mode,
        rerank_fallback=rerank_fallback,
        hallucinated=hallucinated,
    )

    return ChatResponse(
        reply=reply,
        citations=citations,
        state=final_state,
        route_hint=None,
        progress=_progress(req_set, final_state),
        debug=debug,
    )
