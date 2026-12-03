"""口语词 → 法律术语：案由初判与检索查询扩展。

问题背景：BM25 是字面匹配。用户说「公司把我开除了」，法条写的是「解除劳动合同」，
两边一个共同词都没有，召回必然为 0。本模块用一张人工维护的词表
（`data/synonyms.yaml`）把口语映射到法条里的真实表述，纯本地计算、不消耗 token。

两个出口：
- `detect_case()`：按关键词判断案由，供检索按案由加权法律范围。
- `expand_terms()`：把命中的口语词扩展成法律术语，交回检索参与打分。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import yaml

from app import DATA_DIR

logger = logging.getLogger(__name__)

SYNONYMS_FILE = DATA_DIR / "synonyms.yaml"


@dataclass(frozen=True)
class CaseRule:
    """一条案由规则：法律范围、锚定条文、口语关键词、口语→术语映射。

    anchors 是该案由的「骨干条文」——一个有经验的律师接到这类咨询一定会先翻的几条。
    它们只有被查询命中（mask 为真）才会被加权，不会凭空塞进候选集。
    priority 只在命中字数打平时用于决胜：事实特征更具体的案由优先，
    比如「货款」比「不还」更能说明这是买卖而不是借贷。
    """

    id: str
    name: str
    laws: tuple[str, ...]
    keywords: tuple[str, ...]
    synonyms: dict[str, tuple[str, ...]]
    anchors: tuple[str, ...] = ()
    priority: int = 0


@dataclass(frozen=True)
class DepartmentRule:
    """部门兜底规则：没有具体案由清单时，按关键词判断属于哪个法律部门。"""

    id: str
    priority: int
    keywords: tuple[str, ...]


def _to_int(value: object) -> int:
    """把 yaml 里的优先级安全转成整数，非法值按 0 处理。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


_cache: tuple[CaseRule, ...] | None = None
_department_cache: tuple[DepartmentRule, ...] | None = None
_cache_lock = threading.Lock()


def load_cases(force: bool = False) -> tuple[CaseRule, ...]:
    """读取词表（进程内缓存）；文件缺失或格式错误时返回空元组，不影响检索主流程。"""
    global _cache, _department_cache
    with _cache_lock:
        if _cache is not None and not force:
            return _cache
        if force:
            _department_cache = None
        _cache = _read_file()
        logger.info("口语词表已加载：%d 个案由", len(_cache))
        return _cache


def load_departments(force: bool = False) -> tuple[DepartmentRule, ...]:
    """读取部门兜底规则（与案由词表同一文件，各自缓存）。"""
    global _department_cache
    with _cache_lock:
        if _department_cache is not None and not force:
            return _department_cache
        _department_cache = _read_departments()
        return _department_cache


def _read_departments() -> tuple[DepartmentRule, ...]:
    """解析 synonyms.yaml 的 departments 段。"""
    path = SYNONYMS_FILE
    if not path.exists():
        return ()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return ()
    items = raw.get("departments") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return ()
    rules: list[DepartmentRule] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        department_id = str(item.get("id") or "").strip()
        keywords = tuple(
            str(value).strip() for value in (item.get("keywords") or []) if str(value).strip()
        )
        if not department_id or not keywords:
            continue
        try:
            priority = int(item.get("priority") or 0)
        except (TypeError, ValueError):
            priority = 0
        rules.append(DepartmentRule(id=department_id, priority=priority, keywords=keywords))
    return tuple(rules)


def detect_department(message: str) -> str | None:
    """按关键词判断法律部门；一个都没命中时返回 None。

    先用命中关键词的字数之和排序，避免「合同」这类泛词压过「劳动合同」；
    同分时按 priority 高者优先（劳动 > 商事 > 刑事 > 民事）。
    """
    text = (message or "").strip()
    if not text:
        return None
    best: DepartmentRule | None = None
    best_score = 0
    for rule in load_departments():
        score = sum(len(word) for word in rule.keywords if word in text)
        if score <= 0:
            continue
        if best is None or score > best_score or (
            score == best_score and rule.priority > best.priority
        ):
            best, best_score = rule, score
    return best.id if best else None


def _read_file() -> tuple[CaseRule, ...]:
    """解析 synonyms.yaml，跳过字段不完整的条目。"""
    path = SYNONYMS_FILE
    if not path.exists():
        logger.warning("未找到口语词表：%s，检索将只用原词匹配", path)
        return ()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("口语词表解析失败（%s）：%s", path, exc.__class__.__name__)
        return ()

    items = raw.get("cases") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        logger.warning("口语词表缺少 cases 列表：%s", path)
        return ()

    rules: list[CaseRule] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        case_id = str(item.get("id") or "").strip()
        if not case_id:
            continue
        synonyms: dict[str, tuple[str, ...]] = {}
        raw_synonyms = item.get("synonyms")
        if isinstance(raw_synonyms, dict):
            for key, values in raw_synonyms.items():
                terms = tuple(str(v).strip() for v in (values or []) if str(v).strip())
                word = str(key).strip()
                if word and terms:
                    synonyms[word] = terms
        rules.append(
            CaseRule(
                id=case_id,
                name=str(item.get("name") or case_id).strip(),
                laws=tuple(str(v).strip() for v in (item.get("laws") or []) if str(v).strip()),
                keywords=tuple(
                    str(v).strip() for v in (item.get("keywords") or []) if str(v).strip()
                ),
                synonyms=synonyms,
                anchors=tuple(
                    str(v).strip() for v in (item.get("anchors") or []) if str(v).strip()
                ),
                priority=_to_int(item.get("priority")),
            )
        )
    return tuple(rules)


def get_case(case_id: str) -> CaseRule | None:
    """按案由 id 查找规则。"""
    target = (case_id or "").strip()
    if not target:
        return None
    for rule in load_cases():
        if rule.id == target:
            return rule
    return None


def detect_case(message: str) -> CaseRule | None:
    """按命中的关键词总长度判断案由；一个都没命中时返回 None。

    用「命中关键词的字数之和」而不是命中个数，避免「偷」这类单字词
    盖过「违法解除劳动合同」这样的长词。

    字数打平时看 priority：像「他欠我货款不还」，「货款」和「不还」各命中两字，
    但货款明确指向买卖，应当归买卖合同而不是民间借贷。
    """
    text = (message or "").strip()
    if not text:
        return None
    best: CaseRule | None = None
    best_score = 0
    for rule in load_cases():
        score = sum(len(word) for word in rule.keywords if word in text)
        if score <= 0:
            continue
        if score > best_score or (
            score == best_score and best is not None and rule.priority > best.priority
        ):
            best, best_score = rule, score
    return best


def expand_terms(message: str) -> list[str]:
    """返回该消息命中口语词对应的法律术语（去重、保持词表顺序）。"""
    text = (message or "").strip()
    if not text:
        return []
    terms: list[str] = []
    seen: set[str] = set()
    for rule in load_cases():
        for word, synonyms in rule.synonyms.items():
            if word not in text:
                continue
            for term in synonyms:
                if term not in seen:
                    seen.add(term)
                    terms.append(term)
    return terms
