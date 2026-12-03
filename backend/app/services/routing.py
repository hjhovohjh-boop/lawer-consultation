"""律师配置读取与领域路由。

`detect_domain()` 用关键词词表初判案由，供检索按案由加权（不调用模型）；
「选错律师」提示用的 `build_route_hint()` 仍留空，等阶段三接入。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import yaml

from app import LAWYERS_FILE
from app.models import Lawyer
from app.services import query_expansion

logger = logging.getLogger(__name__)

_cache: list[Lawyer] | None = None
_cache_lock = threading.Lock()


def load_lawyers(force: bool = False) -> list[Lawyer]:
    """读取 config/lawyers.yaml，返回律师列表（带进程内缓存）。"""
    global _cache
    with _cache_lock:
        if _cache is not None and not force:
            return list(_cache)
        lawyers = _read_lawyers_file(LAWYERS_FILE)
        _cache = lawyers
        logger.info("律师配置已加载：%s 位", len(lawyers))
        return list(lawyers)


def _read_lawyers_file(path: Path) -> list[Lawyer]:
    """解析 YAML 配置文件；文件缺失或格式错误时返回空列表并记录中文告警。"""
    if not path.exists():
        logger.warning("未找到律师配置：%s", path)
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("律师配置解析失败（%s）：%s", path, exc.__class__.__name__)
        return []

    items = raw.get("lawyers") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        logger.warning("律师配置格式不正确，缺少 lawyers 列表：%s", path)
        return []

    lawyers: list[Lawyer] = []
    for item in items:
        if not isinstance(item, dict):
            logger.warning("跳过一条格式不正确的律师配置")
            continue
        try:
            lawyers.append(
                Lawyer(
                    id=str(item.get("id", "")).strip(),
                    name=str(item.get("name", "")).strip(),
                    domain=[str(d).strip() for d in (item.get("domain") or []) if str(d).strip()],
                    tagline=str(item.get("tagline", "")).strip(),
                    style_samples=[str(s) for s in (item.get("style_samples") or [])],
                    card_image=item.get("card_image"),
                )
            )
        except (TypeError, ValueError):
            logger.warning("跳过一条无法解析的律师配置")
    return [lawyer for lawyer in lawyers if lawyer.id and lawyer.name]


def get_lawyer(lawyer_id: str) -> Lawyer | None:
    """按 id 查找律师，找不到返回 None。"""
    target = (lawyer_id or "").strip()
    for lawyer in load_lawyers():
        if lawyer.id == target:
            return lawyer
    return None


def detect_domain(lawyer: Lawyer, message: str) -> str | None:
    """按关键词初判案由，返回案由 id（不确定时返回 None）。

    这是纯规则判断，不调用模型：宁可判不出，也不要为了判案由多花一次 token。
    检索会用该 id 给对应法律加权，判错的最坏结果是加权落空，不会丢召回。
    """
    case = query_expansion.detect_case(message)
    if case is None:
        logger.debug("案由未识别，律师=%s，消息长度=%d", lawyer.id, len(message or ""))
        return None
    logger.debug("案由初判：%s，律师=%s", case.id, lawyer.id)
    return case.id


def detect_department(message: str) -> str | None:
    """案由判不出时，按关键词判断法律部门（刑事 / 劳动 / 商事 / 民事）。"""
    return query_expansion.detect_department(message)


def build_route_hint(lawyer: Lawyer, message: str) -> None:
    """「选错律师」提示，阶段一恒返回 None；阶段三接入后返回 RouteHint。"""
    logger.debug("阶段一未实现选错律师提示，律师=%s，消息长度=%d", lawyer.id, len(message or ""))
    return None
