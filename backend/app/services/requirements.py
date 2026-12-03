"""要件清单加载与状态计算。

清单是阶段二的核心资产：每个案由一份 YAML（`config/requirements/*.yaml`），
代码按它逐项核对事实、决定下一句问什么。模型只负责「从用户话里抽事实」，
不负责决定问什么、什么时候停——这两件事必须由代码掌握，否则多轮会跑偏。
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app import REQUIREMENTS_DIR

logger = logging.getLogger(__name__)

# 要件状态：未知 / 已知 / 用户前后说法矛盾 / 用户表示无法提供
UNKNOWN = "unknown"
KNOWN = "known"
CONFLICTING = "conflicting"
SKIPPED = "skipped"

# 追问优先级：先澄清矛盾，再问未知，最后才回头问用户说不清的
_STATUS_PRIORITY = {CONFLICTING: 0, UNKNOWN: 1, SKIPPED: 2}

_BASIS_RE = re.compile(r"^(?P<law>[^第]+?)第(?P<num>[0-9一二三四五六七八九十百千零〇两]+)条$")
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_to_int(text: str) -> int | None:
    """中文条号转整数（支持到千位），失败返回 None。"""
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    total = section = number = 0
    for char in raw:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
        elif char == "十":
            section += (number or 1) * 10
            number = 0
        elif char == "百":
            section += (number or 1) * 100
            number = 0
        elif char == "千":
            section += (number or 1) * 1000
            number = 0
        else:
            return None
    return total + section + number


def basis_to_ids(basis: str) -> list[str]:
    """把「民法典第667条」归一为 `民法典-667`；无法识别时返回空列表。

    只处理清单里实际会出现的写法：简称 + 条号。校验是否真实存在由
    `scripts/check_basis.py` 负责，这里只做 id 化，供按 id 取条文原文用。
    """
    text = (basis or "").strip().replace("《", "").replace("》", "").replace(" ", "")
    if text.startswith("中华人民共和国"):
        text = text[len("中华人民共和国") :]
    match = _BASIS_RE.match(text)
    if not match:
        return []
    number = _cn_to_int(match.group("num"))
    if number is None:
        return []
    return [f"{match.group('law')}-{number}"]


@dataclass(frozen=True)
class Requirement:
    """一条要件定义。"""

    id: str
    name: str
    legal_basis: tuple[str, ...]
    article_ids: tuple[str, ...]
    facts_to_collect: tuple[str, ...]
    questions: tuple[str, ...]
    complete_when: str
    conflict_rules: str
    missing_impact: str


@dataclass(frozen=True)
class RequirementSet:
    """一个案由的完整要件清单。"""

    case_type: str
    display_name: str
    lawyer_id: str
    disclaimer: str
    requirements: tuple[Requirement, ...]

    def get(self, requirement_id: str) -> Requirement | None:
        """按 id 取要件。"""
        for item in self.requirements:
            if item.id == requirement_id:
                return item
        return None

    def coverage(self, req_status: dict[str, str]) -> float:
        """已知要件占比，0～1。"""
        if not self.requirements:
            return 0.0
        known = sum(1 for item in self.requirements if req_status.get(item.id) == KNOWN)
        return round(known / len(self.requirements), 4)

    def missing(self, req_status: dict[str, str]) -> list[Requirement]:
        """返回尚未确认的要件，按「矛盾 → 未知 → 说不清」排序。"""
        gaps = [item for item in self.requirements if req_status.get(item.id) != KNOWN]
        return sorted(
            gaps, key=lambda item: _STATUS_PRIORITY.get(req_status.get(item.id, UNKNOWN), 1)
        )

    def article_ids(self) -> list[str]:
        """全部要件的法条 id（去重、保持顺序）。"""
        seen: set[str] = set()
        result: list[str] = []
        for item in self.requirements:
            for article_id in item.article_ids:
                if article_id not in seen:
                    seen.add(article_id)
                    result.append(article_id)
        return result


_cache: dict[str, RequirementSet] | None = None
_cache_lock = threading.Lock()


def load_all(force: bool = False) -> dict[str, RequirementSet]:
    """加载全部要件清单（进程内缓存），键为 case_type。"""
    global _cache
    with _cache_lock:
        if _cache is not None and not force:
            return dict(_cache)
        _cache = _read_directory(REQUIREMENTS_DIR)
        logger.info("要件清单已加载：%s", "、".join(_cache) or "（无）")
        return dict(_cache)


def _read_directory(directory: Path) -> dict[str, RequirementSet]:
    """读取目录下全部 YAML，单个文件出错只告警，不影响其他清单。"""
    if not directory.exists():
        logger.warning("要件清单目录不存在：%s", directory)
        return {}
    result: dict[str, RequirementSet] = {}
    for path in sorted(directory.glob("*.yaml")) + sorted(directory.glob("*.yml")):
        try:
            item = parse_file(path)
        except (OSError, yaml.YAMLError, ValueError) as exc:
            logger.warning("要件清单解析失败：%s（%s）", path.name, exc.__class__.__name__)
            continue
        if item is None:
            continue
        result[item.case_type] = item
    return result


def parse_file(path: Path) -> RequirementSet | None:
    """解析单个 YAML；字段缺失或要件 id 重复时抛 ValueError。"""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("顶层必须是对象")
    case_type = str(raw.get("case_type") or "").strip()
    if not case_type:
        raise ValueError("缺少 case_type")

    requirements: list[Requirement] = []
    seen: set[str] = set()
    for item in raw.get("requirements") or []:
        if not isinstance(item, dict):
            raise ValueError("requirements 中存在非对象条目")
        req_id = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        if not req_id or not name:
            raise ValueError("要件缺少 id 或 name")
        if req_id in seen:
            raise ValueError(f"要件 id 重复：{req_id}")
        seen.add(req_id)

        basis = _as_list(item.get("legal_basis"))
        article_ids: list[str] = []
        for one in basis:
            article_ids.extend(basis_to_ids(one))
        requirements.append(
            Requirement(
                id=req_id,
                name=name,
                legal_basis=tuple(basis),
                article_ids=tuple(article_ids),
                facts_to_collect=tuple(_as_list(item.get("facts_to_collect"))),
                questions=tuple(_as_list(item.get("questions"))),
                complete_when=str(item.get("complete_when") or "").strip(),
                conflict_rules=str(item.get("conflict_rules") or "").strip(),
                missing_impact=str(item.get("missing_impact") or "").strip(),
            )
        )
    if not requirements:
        raise ValueError("requirements 为空")

    return RequirementSet(
        case_type=case_type,
        display_name=str(raw.get("display_name") or case_type).strip(),
        lawyer_id=str(raw.get("lawyer_id") or "").strip(),
        disclaimer=str(raw.get("disclaimer") or "").strip(),
        requirements=tuple(requirements),
    )


def _as_list(value: Any) -> list[str]:
    """把 YAML 字段统一成字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def get(case_type: str | None) -> RequirementSet | None:
    """按案由取清单；案由为空或未配置时返回 None（退回阶段一的通用问答）。"""
    target = (case_type or "").strip()
    if not target:
        return None
    return load_all().get(target)


def initial_status(req_set: RequirementSet) -> dict[str, str]:
    """初始要件状态：全部 unknown。"""
    return {item.id: UNKNOWN for item in req_set.requirements}


def next_requirement(req_set: RequirementSet, req_status: dict[str, str]) -> Requirement | None:
    """挑下一个要问的要件：先澄清矛盾项，再按清单顺序取第一个未知项。

    用户说过「记不清 / 不知道」的要件不再追问——它已被标为 skipped，
    再问一遍只会让对话原地打转；这类要件改由条件式意见说明其影响。
    """
    gaps = [item for item in req_set.missing(req_status) if req_status.get(item.id) != SKIPPED]
    return gaps[0] if gaps else None
