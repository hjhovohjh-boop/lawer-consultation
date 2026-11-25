"""律师配置读取与（阶段一留空的）领域路由。

阶段一不做领域分类：`build_route_hint()` 恒返回 None，等待阶段三接入分类能力。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import yaml

from app import LAWYERS_FILE
from app.models import Lawyer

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


def build_route_hint(lawyer: Lawyer, message: str) -> None:
    """阶段一：不做领域分类，恒返回 None。

    参数保留是为了阶段三直接在此接入 LLM 分类结果（第 2.4 条）。
    """
    logger.debug("阶段一未实现领域分类，律师=%s，消息长度=%d", lawyer.id, len(message or ""))
    return None
