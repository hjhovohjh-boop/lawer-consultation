"""BM25 法条检索服务。

设计要点：
1. 索引只在启动（或显式 reload）时构建，构建完成后是**只读共享状态**：
   对外暴露的都是不可变元组/字典副本，请求处理过程中不重建索引，可安全并发读。
2. 不使用任何 embedding / 向量库（任务书硬性约束），召回完全依赖 BM25。
3. 中文短查询（如「借钱不还」）容易被 jieba 切成单字导致词面零命中，
   因此额外建一个**字符级 BM25** 做兜底，最终得分做归一化加权融合。
4. 失效条文（`effective_to` 早于今天）在入索引前即被过滤。
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import jieba
import numpy as np
from rank_bm25 import BM25Plus

from app import USER_DICT_FILE, law_dir
from app.models import RetrievedArticle
from app.services import query_expansion

logger = logging.getLogger(__name__)

# 词面命中的权重，字符级兜底的权重
LEXICAL_WEIGHT = 0.7
CHARACTER_WEIGHT = 0.3
# 查询串中出现某部法律名/简称时，该法条文的加权系数
LAW_NAME_BOOST = 1.2
# 口语扩展词相对原词的权重（原词是用户真实表达，必须占主导）
EXPANSION_WEIGHT = 0.6
# 命中案由后，该案由对应法律的加权系数
DOMAIN_BOOST = 1.5
# 命中案由后，该案由「骨干条文」的额外加权系数
ANCHOR_BOOST = 2.0

# 中文停用词（主要拦截高频虚词，避免「的/了/是」主导打分）
_STOPWORDS: frozenset[str] = frozenset(
    {
        "的", "了", "是", "在", "和", "有", "与", "就", "也", "都", "而", "及", "或", "被", "把",
        "对", "为", "以", "等", "我", "你", "他", "她", "它", "我们", "你们", "他们", "这", "那",
        "之", "其", "者", "并", "但", "如果", "因为", "所以", "可以", "能", "会", "要", "还",
        "不", "没", "没有", "吗", "呢", "吧", "啊", "呀", "哦", "着", "过", "地", "得", "很",
        "一个", "这个", "那个", "什么", "怎么", "怎样", "如何", "是否", "以及", "对于", "关于",
    }
)


def _keep_char(char: str) -> bool:
    """判断单个字符是否属于中文或数字。"""
    return "\u4e00" <= char <= "\u9fff" or char.isdigit()


# 字符级检索时忽略的虚词字符：单个虚词命中太多，会把无关条文顶上来
_CHAR_STOPWORDS: frozenset[str] = frozenset(
    "的了是在和有吗呢吧啊呀哦着过之地得而及或就都也与之其为以等个把被"
)


_JIEBA_READY = False
_JIEBA_LOCK = threading.Lock()


def _ensure_jieba() -> None:
    """加载自定义法律词典（缺失时告警但不阻断）。"""
    global _JIEBA_READY
    if _JIEBA_READY:
        return
    with _JIEBA_LOCK:
        if _JIEBA_READY:
            return
        try:
            jieba.setLogLevel(logging.WARNING)
        except (AttributeError, ValueError):  # pragma: no cover - jieba 版本差异
            pass
        if USER_DICT_FILE.exists():
            try:
                jieba.load_userdict(str(USER_DICT_FILE))
                logger.info("已加载自定义法律词典：%s", USER_DICT_FILE)
            except (OSError, ValueError):
                logger.warning("自定义法律词典加载失败，使用默认分词：%s", USER_DICT_FILE)
        else:
            logger.warning(
                "未找到自定义法律词典 %s，法律术语可能被切碎，建议补全该文件", USER_DICT_FILE
            )
        _JIEBA_READY = True


def tokenize(text: str) -> list[str]:
    """jieba 分词并过滤标点、空白、纯符号与单字停用词。"""
    content = (text or "").strip()
    if not content:
        return []
    _ensure_jieba()
    tokens: list[str] = []
    for raw in jieba.lcut(content):
        token = raw.strip()
        if not token:
            continue
        if token in _STOPWORDS:
            continue
        if not any(_keep_char(char) for char in token):
            continue
        tokens.append(token)
    return tokens


def char_tokens(text: str) -> list[str]:
    """字符级切分，仅保留中文与数字，并过滤高频虚词字符（用于短查询兜底）。"""
    return [
        char
        for char in (text or "")
        if _keep_char(char) and char not in _CHAR_STOPWORDS
    ]


@dataclass(frozen=True)
class Article:
    """一条已入索引的法条（不可变）。"""

    id: str
    law: str
    article: str
    text: str

    def to_retrieved(self, score: float) -> RetrievedArticle:
        """转换为对外返回结构。"""
        return RetrievedArticle(
            id=self.id, law=self.law, article=self.article, text=self.text, score=score
        )


def _article_from_row(row: object) -> Article:
    """校验并转换一行 JSONL；字段缺失或类型不对时抛 ValueError。"""
    if not isinstance(row, dict):
        raise ValueError("JSON 行不是对象")
    fields: dict[str, str] = {}
    for key in ("id", "law", "article", "text"):
        value = row.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"字段 {key} 缺失或为空")
        fields[key] = value.strip()
    return Article(
        id=fields["id"], law=fields["law"], article=fields["article"], text=fields["text"]
    )


def _is_effective(row: dict) -> bool:
    """`effective_to` 为空视为长期有效；解析失败时按有效处理，避免误删数据。"""
    raw = row.get("effective_to")
    if raw is None:
        return True
    text = str(raw).strip()
    if not text:
        return True
    try:
        until = date.fromisoformat(text[:10])
    except ValueError:
        return True
    return until >= date.today()


def _law_keys(law: str, article_id: str) -> set[str]:
    """生成可用于「查询串命中法律名」的关键词集合。"""
    keys: set[str] = set()
    name = (law or "").strip()
    if name:
        keys.add(name)
        if name.startswith("中华人民共和国"):
            short = name[len("中华人民共和国") :]
            if short:
                keys.add(short)
    if "-" in article_id:
        abbr = article_id.rsplit("-", 1)[0].strip()
        if abbr:
            keys.add(abbr)
    return keys


def _scores(index: BM25Plus | None, tokens: list[str], size: int) -> np.ndarray:
    """计算得分向量；索引缺失或无 token 时返回全零。"""
    if index is None or not tokens or size <= 0:
        return np.zeros(size, dtype=float)
    try:
        return np.asarray(index.get_scores(tokens), dtype=float)
    except (ZeroDivisionError, ValueError):  # pragma: no cover - 空语料保护
        return np.zeros(size, dtype=float)


def _overlap_mask(index: BM25Plus | None, tokens: list[str], size: int) -> np.ndarray:
    """标记「文档至少命中一个查询词」的位置，用于剔除零命中文档。

    BM25Plus 会给每个文档加上常数项（delta * idf），零命中文档也会得到正分，
    因此必须显式按命中情况过滤，否则任何查询都会返回全部法条。
    """
    if index is None or not tokens or size <= 0:
        return np.zeros(size, dtype=bool)
    terms = set(tokens)
    return np.array(
        [any(term in counter for term in terms) for counter in index.doc_freqs], dtype=bool
    )


def _expansion_tokens(text: str, base_tokens: list[str]) -> list[str]:
    """把口语词扩展出的法律术语切成与索引一致的分词，去掉原查询已有的词。"""
    seen = set(base_tokens)
    extra: list[str] = []
    for term in query_expansion.expand_terms(text):
        for token in tokenize(term):
            if token not in seen:
                seen.add(token)
                extra.append(token)
    return extra


def _domain_anchors(domain: str | None) -> set[str]:
    """取该案由的骨干条文 id；没有规则时返回空集。"""
    if not domain:
        return set()
    rule = query_expansion.get_case(domain)
    return set(rule.anchors) if rule is not None else set()


def _domain_laws(domain: str | None, law_key_map: dict[str, str]) -> set[str]:
    """把案由 id 解析为该案由涉及的法律全称集合。"""
    if not domain:
        return set()
    rule = query_expansion.get_case(domain)
    keys = rule.laws if rule is not None else (domain,)
    return {law_key_map[key] for key in keys if key in law_key_map}


def _normalize(scores: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """在命中集合内做 min-max 归一化到 [0, 1]，未命中一律为 0。"""
    if scores.size == 0 or not bool(mask.any()):
        return np.zeros_like(scores)
    masked = scores[mask]
    lowest = float(masked.min())
    highest = float(masked.max())
    if highest - lowest <= 1e-9:
        normalized = np.zeros_like(scores)
        normalized[mask] = 1.0
        return normalized
    normalized = np.clip((scores - lowest) / (highest - lowest), 0.0, 1.0)
    normalized[~mask] = 0.0
    return normalized


class LawIndexService:
    """法条索引服务：加载、检索、按 id 回查。"""

    def __init__(self, directory: Path | str | None = None) -> None:
        self._directory = Path(directory) if directory is not None else law_dir()
        self._lock = threading.RLock()
        self._articles: tuple[Article, ...] = ()
        self._lexical: BM25Plus | None = None
        self._character: BM25Plus | None = None
        self._by_id: dict[str, Article] = {}
        self._law_counts: dict[str, int] = {}
        self._law_key_map: dict[str, str] = {}
        self._load_errors = 0
        self._source_files = 0
        self._loaded = False

    # ------------------------------------------------------------------ 加载

    @property
    def directory(self) -> Path:
        """当前法条库目录。"""
        return self._directory

    def ensure_loaded(self) -> None:
        """首次访问时惰性加载（启动阶段已由 lifespan 触发一次）。"""
        if self._loaded:
            return
        self.reload()

    def reload(self) -> None:
        """重新扫描目录并原子替换索引；并发请求期间不会读到半成品。"""
        with self._lock:
            articles, errors, files = self._scan()
            lexical_tokens = [tokenize(article.text) for article in articles]
            character_tokens = [char_tokens(article.text) for article in articles]

            lexical = BM25Plus(lexical_tokens) if lexical_tokens else None
            character = BM25Plus(character_tokens) if character_tokens else None

            by_id: dict[str, Article] = {}
            law_counts: dict[str, int] = {}
            law_key_map: dict[str, str] = {}
            for article in articles:
                by_id[article.id] = article
                law_counts[article.law] = law_counts.get(article.law, 0) + 1
                for key in _law_keys(article.law, article.id):
                    law_key_map.setdefault(key, article.law)

            self._articles = tuple(articles)
            self._lexical = lexical
            self._character = character
            self._by_id = by_id
            self._law_counts = law_counts
            self._law_key_map = law_key_map
            self._load_errors = errors
            self._source_files = files
            self._loaded = True

        logger.info(
            "法条索引就绪：目录=%s 文件数=%d 条数=%d 法律部数=%d 解析失败行=%d",
            self._directory,
            files,
            len(articles),
            len(law_counts),
            errors,
        )
        if not articles:
            logger.warning("法条库为空，检索将返回空结果，请先运行 scripts/build_laws.py")

    def _scan(self) -> tuple[list[Article], int, int]:
        """扫描目录下全部 jsonl，返回（法条列表，解析失败行数，文件数）。"""
        directory = self._directory
        if not directory.exists():
            logger.warning("法条库目录不存在：%s", directory)
            return [], 0, 0

        paths = sorted(directory.glob("*.jsonl"))
        articles: list[Article] = []
        seen: set[str] = set()
        errors = 0
        files = 0

        for path in paths:
            files += 1
            try:
                raw = path.read_text(encoding="utf-8")
            except OSError as exc:
                logger.warning("无法读取法条文件 %s：%s", path.name, exc.__class__.__name__)
                continue
            for line_no, line in enumerate(raw.splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    article = _article_from_row(row)
                except (json.JSONDecodeError, ValueError):
                    errors += 1
                    if errors <= 5:
                        logger.warning("跳过无法解析的法条：%s 第 %d 行", path.name, line_no)
                    continue
                if not _is_effective(row):
                    continue
                if article.id in seen:
                    logger.warning("法条 id 重复，保留首条：%s", article.id)
                    continue
                seen.add(article.id)
                articles.append(article)

        if errors > 5:
            logger.warning("共跳过 %d 行无法解析的法条（仅打印前 5 行）", errors)
        return articles, errors, files

    # ------------------------------------------------------------------ 检索

    def search(
        self, query: str, top_k: int = 15, domain: str | None = None
    ) -> list[RetrievedArticle]:
        """BM25 检索，返回按相关度降序的前 top_k 条。

        三路信号融合：
        1. 原词词面得分（权重最高）；
        2. 口语词扩展出的法律术语得分（`data/synonyms.yaml`）；
        3. 字符级召回兜底。

        `domain` 传案由 id（如「民间借贷纠纷」）时，该案由对应法律的条文 ×1.5，
        不做硬过滤——避免因法律范围配漏而把正确条文挡在外面。
        """
        self.ensure_loaded()
        text = (query or "").strip()
        if not text or top_k <= 0:
            return []

        with self._lock:
            articles = self._articles
            lexical = self._lexical
            character = self._character
            law_key_map = dict(self._law_key_map)

        if not articles:
            return []

        words = tokenize(text)
        extra_words = _expansion_tokens(text, words)
        chars = char_tokens(text)
        size = len(articles)

        # 三路召回：原词词面 + 口语扩展词 + 字符兜底，各自在命中集合内归一化
        lexical_mask = _overlap_mask(lexical, words, size)
        expansion_mask = _overlap_mask(lexical, extra_words, size)
        character_mask = _overlap_mask(character, chars, size)
        mask = lexical_mask | expansion_mask | character_mask
        if not bool(mask.any()):
            return []

        lexical_scores = _normalize(_scores(lexical, words, size), lexical_mask)
        if extra_words:
            expansion_scores = _normalize(
                _scores(lexical, extra_words, size), expansion_mask
            )
            # 原词与扩展词合并后重新压回 [0, 1]，避免扩展词把总体分数推高
            lexical_scores = (lexical_scores + EXPANSION_WEIGHT * expansion_scores) / (
                1 + EXPANSION_WEIGHT
            )
        character_scores = _normalize(_scores(character, chars, size), character_mask)
        combined = LEXICAL_WEIGHT * lexical_scores + CHARACTER_WEIGHT * character_scores

        # 法律名加权：查询里出现某部法律名/简称时，该法条文 ×1.2
        named_laws = {law_key_map[key] for key in law_key_map if key and key in text}
        # 案由加权：该案由涉及的法律 ×1.5，其中的骨干条文再 ×2
        domain_laws = _domain_laws(domain, law_key_map)
        anchors = _domain_anchors(domain)
        if named_laws or domain_laws:
            for index, article in enumerate(articles):
                if article.law in named_laws:
                    combined[index] *= LAW_NAME_BOOST
                if article.law in domain_laws:
                    combined[index] *= DOMAIN_BOOST
                if article.id in anchors:
                    combined[index] *= ANCHOR_BOOST

        # 未命中任何查询词的条文直接排除
        combined[~mask] = 0.0
        return self._top_k(articles, combined, mask, top_k)

    @staticmethod
    def _top_k(
        articles: tuple[Article, ...],
        scores: np.ndarray,
        mask: np.ndarray,
        top_k: int,
    ) -> list[RetrievedArticle]:
        """按得分降序取前 top_k 条。

        命中与否**只由 mask 决定**：归一化会把命中集里的最低分压成 0.0，
        若再用「分数 > 0」判断命中，就会把这条真实命中误判为未命中而丢弃。
        """
        if scores.size == 0 or top_k <= 0 or not bool(mask.any()):
            return []
        order = np.argsort(-scores, kind="stable")
        results: list[RetrievedArticle] = []
        for position in order:
            index = int(position)
            if not bool(mask[index]):
                continue
            results.append(articles[index].to_retrieved(round(float(scores[index]), 6)))
            if len(results) >= top_k:
                break
        return results

    # ------------------------------------------------------------------ 回查

    def get_by_ids(self, ids: list[str]) -> list[dict[str, str]]:
        """按 id 批量回查法条原文，顺序与入参一致，找不到的跳过。"""
        self.ensure_loaded()
        with self._lock:
            by_id = dict(self._by_id)
        results: list[dict[str, str]] = []
        for raw_id in ids or []:
            article = by_id.get(str(raw_id).strip())
            if article is None:
                continue
            results.append(
                {
                    "id": article.id,
                    "law": article.law,
                    "article": article.article,
                    "text": article.text,
                }
            )
        return results

    def article_count(self) -> dict[str, object]:
        """返回法条统计：总数、法律部数、按法律分组计数、解析失败行数。"""
        self.ensure_loaded()
        with self._lock:
            return {
                "total": len(self._articles),
                "laws": len(self._law_counts),
                "by_law": dict(self._law_counts),
                "errors": self._load_errors,
                "files": self._source_files,
            }


# 进程级单例：索引只读共享，可被多个请求并发使用
service = LawIndexService()


def reload() -> None:
    """重新加载法条索引（供 lifespan 与测试调用）。"""
    service.reload()


def ensure_loaded() -> None:
    """确保索引已加载。"""
    service.ensure_loaded()


def search(query: str, top_k: int = 15, domain: str | None = None) -> list[RetrievedArticle]:
    """模块级检索入口。"""
    return service.search(query, top_k=top_k, domain=domain)


def get_by_ids(ids: list[str]) -> list[dict[str, str]]:
    """模块级按 id 回查入口。"""
    return service.get_by_ids(ids)


def article_count() -> dict[str, object]:
    """模块级统计入口。"""
    return service.article_count()
