"""无状态会话工具：轮数推进、历史截断、检索查询串拼装。

服务端不保存任何会话，所有状态由客户端每轮带来、服务端计算后原样返回。
"""

from __future__ import annotations

from app.models import ChatState, HistoryMessage

# 返回给客户端的最大历史条数（user + assistant 合计）
MAX_HISTORY_MESSAGES = 10
# 拼装检索查询串时，额外带入的最近 user 消息条数
QUERY_CONTEXT_MESSAGES = 2
# 检索查询串最大字符数
QUERY_MAX_CHARS = 200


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


def build_retrieval_query(message: str, history: list[HistoryMessage]) -> str:
    """拼装 BM25 查询串：最新一句话 + 最近 2 条 user 消息，总长不超过 200 字。"""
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
    query = " ".join(part for part in parts if part).strip()
    return query[:QUERY_MAX_CHARS]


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
