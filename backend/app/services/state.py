"""无状态会话工具：轮数推进、历史截断、检索查询串拼装。

服务端不保存任何会话，所有状态由客户端每轮带来、服务端计算后原样返回。
"""

from __future__ import annotations

from typing import Any

from app.models import ChatState, ConflictItem, HistoryMessage
from app.services.requirements import (
    CONFLICTING,
    KNOWN,
    SKIPPED,
    UNKNOWN,
    Requirement,
    RequirementSet,
)

# 返回给客户端的最大历史条数（user + assistant 合计）
MAX_HISTORY_MESSAGES = 10
# 拼装检索查询串时，额外带入的最近 user 消息条数
QUERY_CONTEXT_MESSAGES = 2
# 检索查询串最大字符数
QUERY_MAX_CHARS = 200
# 单个要件的已登记事实最大字符数（多次回答会合并，避免无限增长）
FACT_VALUE_MAX_CHARS = 120
# 追问轮数下限：要件清单短的时候也要给足追问空间，达到上限后直接给条件式意见
MAX_ROUNDS = 6

# 用户表示「说不清 / 不想说 / 要结论」的说法，用于把要件标记为 skipped 或提前收尾
_UNABLE_MARKERS = (
    "不知道", "不清楚", "记不清", "说不清", "没印象", "忘了", "不方便说", "不想说", "没法说",
    "怎么知道", "我哪知道", "哪知道", "不了解", "不清楚",
)
_CONCLUDE_MARKERS = ("直接给结论", "直接说结论", "别问了", "先说结果", "你就说结果", "不想回答")


def empty_state() -> ChatState:
    """返回一个干净的初始状态。"""
    return ChatState()


def next_round(state: ChatState) -> ChatState:
    """轮数 +1，返回新对象（不修改入参）。"""
    new_state = state.model_copy(deep=True)
    new_state.round = max(0, new_state.round) + 1
    return new_state


def append_turn(state: ChatState, user_message: str, assistant_reply: str) -> ChatState:
    """把本轮问答追加进历史，并只保留最近 10 条。"""
    new_state = state.model_copy(deep=True)
    history = list(new_state.history)
    history.append(HistoryMessage(role="user", content=user_message))
    history.append(HistoryMessage(role="assistant", content=assistant_reply))
    if len(history) > MAX_HISTORY_MESSAGES:
        history = history[-MAX_HISTORY_MESSAGES:]
    new_state.history = history
    return new_state


def build_retrieval_query(
    message: str, history: list[HistoryMessage], facts_text: str = ""
) -> str:
    """拼装 BM25 查询串：最新一句话 + 最近 2 条 user 消息 + 已登记事实。

    必须带上事实：多轮对话里最关键的信息（比如「过失致人死亡」）往往在第一轮，
    只取最近几条消息会让检索丢失案件核心，分则条文就召回不到。
    """
    latest = (message or "").strip()
    recent_user: list[str] = []
    for item in reversed(history):
        if item.role != "user":
            continue
        content = (item.content or "").strip()
        if content:
            recent_user.append(content)
        if len(recent_user) >= QUERY_CONTEXT_MESSAGES:
            break

    parts = [latest] + recent_user
    if facts_text.strip():
        parts.append(facts_text.strip())
    query = " ".join(part for part in parts if part).strip()
    return query[:QUERY_MAX_CHARS]


def facts_query_text(facts: dict[str, Any], limit: int = 120) -> str:
    """把已登记事实压成一段检索词，控制长度。"""
    values = [str(value).strip() for value in facts.values() if str(value).strip()]
    return " ".join(values)[:limit]


def format_history(history: list[HistoryMessage], limit: int = 6) -> str:
    """把历史格式化为提示词里的纯文本对话记录。"""
    if limit <= 0:
        return "（无）"
    recent = history[-limit:]
    if not recent:
        return "（无）"
    lines: list[str] = []
    for item in recent:
        speaker = "用户" if item.role == "user" else "律师"
        content = (item.content or "").strip()
        if content:
            lines.append(f"{speaker}：{content}")
    return "\n".join(lines) if lines else "（无）"


# --------------------------------------------------------------------- 要件状态


def is_unable(message: str) -> bool:
    """用户表示记不清、不方便说，本轮不必再追问。"""
    text = message or ""
    return any(marker in text for marker in _UNABLE_MARKERS)


def wants_conclusion(message: str) -> bool:
    """用户要求跳过追问、直接给结论。"""
    text = message or ""
    return any(marker in text for marker in _CONCLUDE_MARKERS)


def init_requirements(state: ChatState, req_set: RequirementSet) -> ChatState:
    """首次进入某案由时补齐要件状态（已有状态保持不变，避免覆盖用户进度）。"""
    new_state = state.model_copy(deep=True)
    status = dict(new_state.req_status)
    for item in req_set.requirements:
        status.setdefault(item.id, UNKNOWN)
    new_state.req_status = status
    return new_state


def _merge_value(old: str, new: str) -> str:
    """合并同一要件的新旧说法，避免「只答了一部分」把已登记信息冲掉。

    用户先说「付了定金 3 万」，后来追问违约金时只答「没有」，
    如果直接覆盖，定金就没了，定金罚则那条法条也就检索不到。
    两边互相包含时保留信息更全的那一份，否则拼接（真实更正由模型判 conflict 处理）。
    """
    if not old:
        return new[:FACT_VALUE_MAX_CHARS]
    if new in old:
        return old
    if old in new:
        return new[:FACT_VALUE_MAX_CHARS]
    return f"{old}；{new}"[:FACT_VALUE_MAX_CHARS]


def merge_extraction(
    state: ChatState,
    req_set: RequirementSet,
    updates: list[dict[str, Any]] | None,
    conflicts: list[dict[str, Any]] | None,
) -> ChatState:
    """把模型抽取结果合并进状态。

    模型负责「判断前后说法是否矛盾」（语义问题），代码负责状态迁移（确定性问题）：
    - 普通更新：覆盖事实，要件置 known；若此前是 conflicting，视为澄清已完成。
    - 判为矛盾：保留原值，新说法记进 conflicts，要件置 conflicting。
    """
    new_state = state.model_copy(deep=True)
    status = dict(new_state.req_status)
    facts = dict(new_state.facts)
    for item in req_set.requirements:
        status.setdefault(item.id, UNKNOWN)

    conflict_ids = {
        str(raw.get("req_id") or "").strip()
        for raw in (conflicts or [])
        if isinstance(raw, dict) and req_set.get(str(raw.get("req_id") or "").strip())
    }
    conflict_values = {
        str(raw.get("req_id") or "").strip(): str(raw.get("value") or "").strip()
        for raw in (conflicts or [])
        if isinstance(raw, dict)
    }

    applied: set[str] = set()
    for raw in updates or []:
        if not isinstance(raw, dict):
            continue
        req_id = str(raw.get("req_id") or "").strip()
        if req_set.get(req_id) is None or req_id in conflict_ids:
            continue
        if str(raw.get("status") or "known").strip() == UNKNOWN:
            continue
        value = str(raw.get("value") or "").strip()
        if not value:
            continue
        facts[req_id] = _merge_value(str(facts.get(req_id) or "").strip(), value)
        status[req_id] = KNOWN
        applied.add(req_id)

    pending = [item for item in new_state.conflicts]
    for req_id in conflict_ids:
        status[req_id] = CONFLICTING
        if not any(item.req_id == req_id for item in pending):
            pending.append(
                ConflictItem(
                    req_id=req_id,
                    previous=str(facts.get(req_id) or ""),
                    current=conflict_values.get(req_id, ""),
                )
            )
    # 本轮已澄清的矛盾（该要件有更新且未被再次判为矛盾）才清除
    pending = [
        item for item in pending if item.req_id in conflict_ids or item.req_id not in applied
    ]

    new_state.facts = facts
    new_state.req_status = status
    new_state.conflicts = pending
    return new_state


def mark_skipped_id(state: ChatState, req_id: str) -> ChatState:
    """把指定要件标为「说不清」，已确认的不动。"""
    if not req_id or state.req_status.get(req_id) == KNOWN:
        return state
    new_state = state.model_copy(deep=True)
    status = dict(new_state.req_status)
    status[req_id] = SKIPPED
    new_state.req_status = status
    return new_state


def mark_skipped(state: ChatState, req_set: RequirementSet, message: str) -> ChatState:
    """用户表示说不清时，把上一轮追问的要件标记为 skipped，避免反复追问同一问题。"""
    target = (state.last_asked or "").strip()
    if not target or not is_unable(message) or req_set.get(target) is None:
        return state
    if state.req_status.get(target) == KNOWN:
        return state
    new_state = state.model_copy(deep=True)
    status = dict(new_state.req_status)
    status[target] = SKIPPED
    new_state.req_status = status
    return new_state


def round_limit(req_set: RequirementSet) -> int:
    """本轮之后不再追问的轮数。

    至少要能保证每个要件都被问过一次：买卖合同有 7 个要件，若仍按固定 6 轮收尾，
    最后一个要件（时效）永远问不到，条件式意见里就少一条关键提示。
    """
    return max(MAX_ROUNDS, len(req_set.requirements) + 1)


def decide_mode(state: ChatState, req_set: RequirementSet | None, message: str) -> str:
    """决定本轮回答模式：clarify / ask / conditional / formal / answer。

    - `answer`：没有对应要件清单（案由不在这 6 个里），退回阶段一的通用问答；
    - 其余四种都由代码判定，不看模型脸色。
    """
    if req_set is None:
        return "answer"
    if state.conflicts:
        return "clarify"
    if wants_conclusion(message):
        return "conditional"
    if not req_set.missing(state.req_status):
        return "formal"
    if state.round >= round_limit(req_set):
        return "conditional"
    return "ask"


def next_question(
    state: ChatState, req_set: RequirementSet, target: Requirement
) -> str:
    """从模板里挑一句追问。

    默认用第一句；如果上一轮刚问过同一要件（用户没答到点上），换第二句，
    避免连续两轮出现一模一样的问题。
    """
    questions = target.questions or (f"请说说「{target.name}」的具体情况。",)
    if state.last_asked == target.id and len(questions) > 1:
        return questions[1]
    return questions[0]


def conflict_question(state: ChatState, req_set: RequirementSet) -> str:
    """把待澄清的矛盾拼成一句追问。"""
    item = state.conflicts[0]
    requirement = req_set.get(item.req_id)
    name = requirement.name if requirement else item.req_id
    previous = item.previous or "（未记录）"
    current = item.current or "（本次说法）"
    return f"关于{name}，你前面说的是「{previous}」，刚才说的是「{current}」，以哪个为准？"


def format_facts(state: ChatState, req_set: RequirementSet) -> str:
    """把已登记事实拼成提示词文本。"""
    lines: list[str] = []
    for item in req_set.requirements:
        status = state.req_status.get(item.id, UNKNOWN)
        value = str(state.facts.get(item.id) or "").strip()
        if status == KNOWN and value:
            lines.append(f"- {item.name}：{value}")
        elif status == SKIPPED:
            lines.append(f"- {item.name}：用户表示无法提供")
    return "\n".join(lines) if lines else "（暂无）"


def format_missing(state: ChatState, req_set: RequirementSet) -> str:
    """把缺失要件及其影响拼成提示词文本。"""
    lines: list[str] = []
    for item in req_set.missing(state.req_status):
        impact = item.missing_impact or "影响结论的确定性"
        lines.append(f"- {item.name}：{impact}")
    return "\n".join(lines) if lines else "（无，要件已齐备）"
