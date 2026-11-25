#!/usr/bin/env python
"""把 data/raw/ 下的原始法条文件解析为规范化 JSONL（data/laws/<简称>.jsonl）。

支持格式：
- .txt / .md  ：按行首「第X条」切分
- .docx       ：用 python-docx 读段落后再按「第X条」切分
- .pdf        ：用 pymupdf（未安装则给中文提示并跳过）
- .jsonl/.json：视为已是规范格式，仅做校验与补全

约定：
- id 格式 `法律简称-条号数字`，如 `民法典-667`；`article` 保留中文条号（如 第六百六十七条）。
- 同一条的多个「款」合并进 `text`，用 `\\n` 分段。
- 「法律全称 / 简称」优先读可选的 data/raw/manifest.yaml，其次用内置映射表与文件名推断。
- 幂等：重复运行覆盖输出；写入采用「临时文件 + 原子替换」。

用法：
    python backend/scripts/build_laws.py [--raw data/raw] [--out data/laws]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

# 允许以 `python backend/scripts/build_laws.py` 方式直接运行
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

REPO_ROOT = BACKEND_DIR.parent
DEFAULT_RAW_DIR = REPO_ROOT / "data" / "raw"
DEFAULT_OUT_DIR = REPO_ROOT / "data" / "laws"

TEXT_SUFFIXES = {".txt", ".md"}
DOCX_SUFFIXES = {".docx"}
PDF_SUFFIXES = {".pdf"}
JSON_SUFFIXES = {".jsonl", ".json"}

# 条文标题：行首「第X条」（排除「第X条之一」，其内容合并进本条）
ARTICLE_HEAD_RE = re.compile(r"第([一二三四五六七八九十百千零〇两0-9]{1,12})条(?!之)")
_ID_RE = re.compile(r"^(.+?)-(\d+)$")
_PAGE_NOISE_RE = re.compile(r"^[-—－–\s]*\d{1,4}[-—－–\s]*$")

# 常见法律的全称 → 简称（缺失时用 guess_abbr 推断）
BUILTIN_ABBR: dict[str, str] = {
    "中华人民共和国民法典": "民法典",
    "中华人民共和国民法总则": "民法总则",
    "中华人民共和国刑法": "刑法",
    "中华人民共和国劳动合同法": "劳动合同法",
    "中华人民共和国劳动法": "劳动法",
    "中华人民共和国民事诉讼法": "民事诉讼法",
    "中华人民共和国刑事诉讼法": "刑事诉讼法",
    "中华人民共和国劳动争议调解仲裁法": "劳动争议调解仲裁法",
    "中华人民共和国消费者权益保护法": "消费者权益保护法",
    "中华人民共和国产品质量法": "产品质量法",
    "中华人民共和国公司法": "公司法",
    "工伤保险条例": "工伤保险条例",
    "最高人民法院关于审理民间借贷案件适用法律若干问题的规定": "民间借贷规定",
    "最高人民法院关于审理买卖合同纠纷案件适用法律问题的解释": "买卖合同解释",
    "最高人民法院关于审理劳动争议案件适用法律问题的解释（一）": "劳动争议解释一",
    "最高人民法院关于适用《中华人民共和国民法典》合同编通则若干问题的解释": "民法典合同编解释",
}

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

_CN_PREFIXES = (
    "最高人民法院关于审理",
    "最高人民法院关于适用",
    "最高人民法院关于",
    "关于审理",
    "关于适用",
)
_CN_SUFFIXES = (
    "案件适用法律若干问题的解释",
    "适用法律若干问题的解释",
    "若干问题的解释",
    "案件适用法律问题的解释",
    "的解释",
    "（一）",
    "（二）",
    "（三）",
    "(一)",
    "(二)",
    "(三)",
)


@dataclass
class SourceMeta:
    """manifest.yaml 中对单个原始文件的描述。"""

    file: str
    law: str | None = None
    abbr: str | None = None
    effective_from: str | None = None
    effective_to: str | None = None
    source_url: str | None = None


# --------------------------------------------------------------------- 中文数字


def cn_to_int(text: str) -> int:
    """把中文条号转为整数，支持到「万」量级（如 两千、一千二百三十四）。"""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("条号为空")
    if raw.isdigit():
        return int(raw)

    total = 0
    section = 0
    number = 0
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
        elif char == "万":
            section += number
            total += (section or 1) * 10000
            section = 0
            number = 0
        else:
            raise ValueError(f"无法识别的条号字符：{char}")
    return total + section + number


# --------------------------------------------------------------------- 名称推断


def guess_abbr(law_name: str) -> str:
    """从法律全称推断简称：先查内置映射表，再按前后缀剥离核心词。"""
    name = (law_name or "").strip().replace("《", "").replace("》", "")
    if not name:
        return "未命名法律"
    if name in BUILTIN_ABBR:
        return BUILTIN_ABBR[name]

    core = name
    if core.startswith("中华人民共和国"):
        core = core[len("中华人民共和国") :]
    if core in BUILTIN_ABBR:
        return BUILTIN_ABBR[core]

    for prefix in _CN_PREFIXES:
        if core.startswith(prefix):
            core = core[len(prefix) :]
            break

    changed = True
    while changed:
        changed = False
        for suffix in _CN_SUFFIXES:
            if core.endswith(suffix) and len(core) > len(suffix):
                core = core[: -len(suffix)]
                changed = True

    core = core.replace("《", "").replace("》", "").strip()
    return core or name


def safe_filename(name: str) -> str:
    """去掉文件名中的非法字符，避免写出越界路径。"""
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", (name or "").strip())
    return cleaned.strip("._") or "未命名法律"


# --------------------------------------------------------------------- manifest


def load_manifest(raw_dir: Path) -> dict[str, SourceMeta]:
    """读取可选的 manifest.yaml，返回「文件名 → 元信息」。"""
    path = raw_dir / "manifest.yaml"
    if not path.exists():
        return {}
    try:
        import yaml  # 延迟导入，避免未安装时影响其他格式
    except ImportError:
        print(f"[告警] 未安装 PyYAML，忽略 {path.name}，改用文件名推断法律名称")
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        print(f"[告警] {path.name} 解析失败（{exc.__class__.__name__}），改用文件名推断法律名称")
        return {}

    items = raw.get("sources") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        print(f"[告警] {path.name} 缺少 sources 列表，改用文件名推断法律名称")
        return {}

    manifest: dict[str, SourceMeta] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        file_name = str(item.get("file") or "").strip()
        if not file_name:
            continue
        manifest[Path(file_name).name] = SourceMeta(
            file=Path(file_name).name,
            law=_optional_str(item.get("law")),
            abbr=_optional_str(item.get("abbr")),
            effective_from=_optional_str(item.get("effective_from")),
            effective_to=_optional_str(item.get("effective_to")),
            source_url=_optional_str(item.get("source_url")),
        )
    return manifest


def _optional_str(value: Any) -> str | None:
    """把 YAML 值转成可选字符串（None/空串统一为 None）。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# --------------------------------------------------------------------- 文本切分


def read_text_file(path: Path) -> str:
    """按常见中文编码依次尝试读取纯文本。"""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
        except OSError as exc:
            raise RuntimeError(f"读取失败：{exc.__class__.__name__}") from exc
    raise RuntimeError("无法识别文件编码（已尝试 UTF-8 / GB18030）")


def _clean_body(text: str) -> str:
    """清理条款正文：去空行、去页码噪声、统一缩进。"""
    lines: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.replace("\u3000", " ").strip()
        if not stripped:
            continue
        if _PAGE_NOISE_RE.match(stripped):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def split_articles(text: str) -> list[tuple[int, str, str]]:
    """按行首「第X条」切分，返回 [(条号数字, 中文条号, 正文), ...]。

    行内出现的「依照本法第六百六十七条」不会被当作切分点；
    同一条号重复出现时（如目录 + 正文），保留正文最长的一次。
    """
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    heads: list[tuple[int, int, str]] = []
    for match in ARTICLE_HEAD_RE.finditer(normalized):
        line_start = normalized.rfind("\n", 0, match.start()) + 1
        if normalized[line_start : match.start()].strip():
            continue
        heads.append((match.start(), match.end(), match.group(0)))

    if not heads:
        return []

    collected: dict[int, tuple[str, str]] = {}
    for index, (start, end, head) in enumerate(heads):
        stop = heads[index + 1][0] if index + 1 < len(heads) else len(normalized)
        body = _clean_body(normalized[end:stop])
        number_text = head[1:-1]
        try:
            number = cn_to_int(number_text)
        except ValueError:
            print(f"[告警] 跳过无法识别的条号：{head}")
            continue
        previous = collected.get(number)
        if previous is None or len(body) > len(previous[1]):
            collected[number] = (head, body)

    return [
        (number, head, body)
        for number, (head, body) in sorted(collected.items())
        if body
    ]


# --------------------------------------------------------------------- 各格式解析


def _rows_from_text(
    text: str,
    *,
    law: str,
    abbr: str,
    meta: SourceMeta | None,
    source_file: str,
) -> list[dict[str, Any]]:
    """把纯文本正文解析为规范行。"""
    items = split_articles(text)
    if not items:
        raise ValueError("未识别到任何行首「第X条」，请确认文件是否为法条正文")

    rows: list[dict[str, Any]] = []
    for number, article_cn, body in items:
        rows.append(
            {
                "id": f"{abbr}-{number}",
                "law": law,
                "article": article_cn,
                "text": body,
                "effective_from": (meta.effective_from if meta else None),
                "effective_to": (meta.effective_to if meta else None),
                "source_url": (meta.source_url if meta else None),
            }
        )
    if not rows:
        raise ValueError(f"{source_file} 未解析出任何条文")
    return rows


def parse_txt(path: Path, law: str, abbr: str, meta: SourceMeta | None) -> list[dict[str, Any]]:
    """解析 .txt / .md。"""
    text = read_text_file(path)
    return _rows_from_text(text, law=law, abbr=abbr, meta=meta, source_file=path.name)


def parse_docx(path: Path, law: str, abbr: str, meta: SourceMeta | None) -> list[dict[str, Any]]:
    """解析 .docx：按段落聚合文本后切分。"""
    try:
        from docx import Document  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("缺少 python-docx 依赖，请执行 pip install python-docx") from exc
    try:
        document = Document(str(path))
    except Exception as exc:  # noqa: BLE001 - 第三方库异常类型不稳定
        raise RuntimeError(f"docx 解析失败：{exc.__class__.__name__}") from exc

    paragraphs = [paragraph.text for paragraph in document.paragraphs]
    text = "\n".join(paragraphs)
    return _rows_from_text(text, law=law, abbr=abbr, meta=meta, source_file=path.name)


def parse_pdf(path: Path, law: str, abbr: str, meta: SourceMeta | None) -> list[dict[str, Any]]:
    """解析 .pdf：优先 pymupdf，兼容旧版 fitz 导入名。"""
    module = None
    try:
        import pymupdf as module  # type: ignore[import-not-found]
    except ImportError:
        try:
            import fitz as module  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("缺少 pymupdf 依赖，请执行 pip install pymupdf 后重试") from exc

    pages: list[str] = []
    try:
        with module.open(str(path)) as document:
            for page in document:
                pages.append(page.get_text("text"))
    except Exception as exc:  # noqa: BLE001 - 第三方库异常类型不稳定
        raise RuntimeError(f"pdf 解析失败：{exc.__class__.__name__}") from exc

    text = "\n".join(pages)
    if not text.strip():
        raise RuntimeError("pdf 未提取到任何文本（可能是扫描件），请改用文字版文件")
    return _rows_from_text(text, law=law, abbr=abbr, meta=meta, source_file=path.name)


def parse_structured(path: Path) -> list[dict[str, Any]]:
    """解析已经是规范格式的 .jsonl / .json。"""
    text = read_text_file(path)
    try:
        if path.suffix.lower() == ".jsonl":
            items: Any = [
                json.loads(line) for line in text.splitlines() if line.strip()
            ]
        else:
            data = json.loads(text)
            items = data.get("articles") if isinstance(data, dict) else data
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 解析失败：第 {exc.lineno} 行") from exc

    if not isinstance(items, list):
        raise ValueError("JSON 顶层必须是数组，或包含 articles 数组的对象")

    rows: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 条不是 JSON 对象")
        for field in ("id", "law", "article", "text"):
            value = item.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"第 {index} 条缺少字段 {field}")
        article_id = str(item["id"]).strip()
        if not _ID_RE.match(article_id):
            raise ValueError(f"第 {index} 条的 id「{article_id}」不符合「简称-数字」格式")
        rows.append(
            {
                "id": article_id,
                "law": str(item["law"]).strip(),
                "article": str(item["article"]).strip(),
                "text": str(item["text"]).strip(),
                "effective_from": _optional_str(item.get("effective_from")),
                "effective_to": _optional_str(item.get("effective_to")),
                "source_url": _optional_str(item.get("source_url")),
            }
        )
    if not rows:
        raise ValueError("文件未包含任何法条")
    return rows


# --------------------------------------------------------------------- 写盘


def write_jsonl(rows: Iterable[dict[str, Any]], out_path: Path) -> int:
    """原子写入 JSONL：先写临时文件，再 os.replace 覆盖。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        suffix=".tmp",
        prefix=f".{out_path.stem}-",
        dir=str(out_path.parent),
        delete=False,
    )
    temp_path = Path(handle.name)
    try:
        with handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                count += 1
        os.replace(temp_path, out_path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return count


def _resolve(path_text: str) -> Path:
    """相对路径按仓库根目录解析。"""
    candidate = Path(path_text).expanduser()
    return candidate if candidate.is_absolute() else (REPO_ROOT / candidate)


def _group_key(row: dict[str, Any], abbr_fallback: str) -> str:
    """决定一行写入哪个文件：优先用行内 id 的简称前缀，其次用推断的简称。"""
    match = _ID_RE.match(str(row.get("id", "")))
    if match:
        return safe_filename(match.group(1))
    return safe_filename(abbr_fallback)


# --------------------------------------------------------------------- 主流程


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):  # pragma: no cover - 部分终端不支持
        pass

    parser = argparse.ArgumentParser(
        description="把 data/raw 下的原始法条文件解析为 data/laws/*.jsonl"
    )
    parser.add_argument("--raw", default=str(DEFAULT_RAW_DIR), help="原始文件目录，默认 data/raw")
    parser.add_argument("--out", default=str(DEFAULT_OUT_DIR), help="输出目录，默认 data/laws")
    args = parser.parse_args(argv)

    raw_dir = _resolve(args.raw)
    out_dir = _resolve(args.out)

    if not raw_dir.exists():
        print(f"[错误] 原始目录不存在：{raw_dir}")
        print("请先创建该目录并把法条原文（txt / md / docx / pdf / jsonl）放进去。")
        return 1

    manifest = load_manifest(raw_dir)
    groups: dict[str, list[dict[str, Any]]] = {}
    seen_ids: set[str] = set()
    failures: list[tuple[str, str]] = []
    skipped: list[tuple[str, str]] = []
    processed = 0

    files = sorted(
        path
        for path in raw_dir.iterdir()
        if path.is_file()
        and not path.name.startswith(".")
        and path.name != "manifest.yaml"
        and not path.name.lower().startswith("readme")
    )
    if not files:
        print(f"[提示] {raw_dir} 下没有可解析的文件，请放入法条原文后重试。")
        return 0

    for path in files:
        suffix = path.suffix.lower()
        meta = manifest.get(path.name)
        law = (meta.law if meta else None) or path.stem
        abbr = (meta.abbr if meta else None) or guess_abbr(law)

        try:
            if suffix in TEXT_SUFFIXES:
                rows = parse_txt(path, law, abbr, meta)
            elif suffix in DOCX_SUFFIXES:
                rows = parse_docx(path, law, abbr, meta)
            elif suffix in PDF_SUFFIXES:
                rows = parse_pdf(path, law, abbr, meta)
            elif suffix in JSON_SUFFIXES:
                rows = parse_structured(path)
            else:
                skipped.append((path.name, f"不支持的扩展名 {suffix or '（无）'}"))
                continue
        except (ValueError, RuntimeError) as exc:
            failures.append((path.name, str(exc)))
            print(f"[失败] {path.name}：{exc}")
            continue
        except Exception as exc:  # noqa: BLE001 - 单个文件失败不得中断整体流程
            failures.append((path.name, f"未预期错误：{exc.__class__.__name__}"))
            print(f"[失败] {path.name}：未预期错误（{exc.__class__.__name__}）")
            continue

        processed += 1
        for row in rows:
            article_id = row["id"]
            if article_id in seen_ids:
                print(f"[告警] 法条 id 重复，已跳过：{article_id}（来源 {path.name}）")
                continue
            seen_ids.add(article_id)
            groups.setdefault(_group_key(row, abbr), []).append(row)

    # 写盘
    written: dict[str, int] = {}
    for abbr_name, rows in sorted(groups.items()):
        rows.sort(key=lambda item: int(_ID_RE.match(item["id"]).group(2)) if _ID_RE.match(item["id"]) else 0)
        out_path = out_dir / f"{abbr_name}.jsonl"
        try:
            written[abbr_name] = write_jsonl(rows, out_path)
        except OSError as exc:
            failures.append((str(out_path), f"写入失败：{exc.__class__.__name__}"))
            print(f"[失败] 无法写入 {out_path}：{exc.__class__.__name__}")

    # 中文统计
    print("")
    print("法条库构建完成")
    print(f"  原始目录：{raw_dir}")
    print(f"  输出目录：{out_dir}")
    if written:
        for abbr_name, count in written.items():
            print(f"  {abbr_name}：{count} 条")
    total = sum(written.values())
    print(f"  合计：{total} 条 / {len(written)} 部法律 / 成功文件 {processed} 个")

    if skipped:
        print(f"  跳过文件（{len(skipped)} 个）：")
        for name, reason in skipped:
            print(f"    - {name}：{reason}")
    if failures:
        print(f"  失败文件（{len(failures)} 个）：")
        for name, reason in failures:
            print(f"    - {name}：{reason}")

    if total == 0:
        print("  [提示] 没有写出任何法条，请检查原始文件格式是否为法条正文。")
        return 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
