#!/usr/bin/env python
"""校验要件清单中的 legal_basis 是否都能在法条库中查到。

用法规约：把「民法典第667条」这类文本归一为 `民法典-667`，逐条与 data/laws/*.jsonl 的 id 比对；
任一未命中即以退出码 1 结束，避免把不存在的法条编号写进要件清单。

用法：
    python backend/scripts/check_basis.py [--requirements config/requirements] [--laws data/laws]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

# 允许以 `python backend/scripts/check_basis.py` 方式直接运行
SCRIPTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPTS_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from build_laws import BUILTIN_ABBR, cn_to_int, guess_abbr  # noqa: E402  (需先设置 sys.path)

REPO_ROOT = BACKEND_DIR.parent
DEFAULT_REQUIREMENTS_DIR = REPO_ROOT / "config" / "requirements"
DEFAULT_LAWS_DIR = REPO_ROOT / "data" / "laws"

_NUM = r"[一二三四五六七八九十百千零〇两0-9]{1,12}"
ARTICLE_RE = re.compile(rf"第\s*({_NUM})\s*条")
# 「第667、675条」这种省略写法需要先展开
_ARTICLE_LIST_RE = re.compile(rf"第\s*({_NUM})((?:\s*[、，,]\s*{_NUM})+)条")
# 未知法律名按后缀推断（已登记的法律名会优先匹配，见 _detect_law）
_LAW_GUESS_RE = re.compile(r"[一-鿿]{2,40}(?:法典|条例|规定|解释|办法|细则|法)")


def _resolve(path_text: str) -> Path:
    """相对路径按仓库根目录解析。"""
    candidate = Path(path_text).expanduser()
    return candidate if candidate.is_absolute() else (REPO_ROOT / candidate)


def law_to_abbr(law_name: str) -> str:
    """把法律名（全称/简称/带书名号）归一为简称。"""
    name = (law_name or "").strip().replace("《", "").replace("》", "").replace(" ", "")
    if not name:
        return ""
    if name in BUILTIN_ABBR:
        return BUILTIN_ABBR[name]
    if name in BUILTIN_ABBR.values():
        return name
    if name.startswith("中华人民共和国"):
        short = name[len("中华人民共和国") :]
        if short in BUILTIN_ABBR:
            return BUILTIN_ABBR[short]
        return short
    return guess_abbr(name)


def normalize_basis(text: str) -> list[tuple[str, str]]:
    """把法条依据归一为 [(id, 原文片段), ...]。

    支持：
    - 民法典第667条
    - 《民法典》第667条、第675条
    - 民法典第667、675条
    - 民法典第667条、刑法第264条（中途切换法律）
    """
    raw = (text or "").strip()
    if not raw:
        return []
    compact = raw.replace("《", "").replace("》", "").replace(" ", "").replace("\u3000", "")
    expanded = _expand_article_lists(compact)
    matches = list(ARTICLE_RE.finditer(expanded))
    if not matches:
        return []

    known_names = set(BUILTIN_ABBR.keys()) | set(BUILTIN_ABBR.values())
    results: list[tuple[str, str]] = []
    current_law: str | None = None
    previous_end = 0
    for match in matches:
        detected = _detect_law(expanded[previous_end : match.start()], known_names)
        if detected:
            current_law = detected
        previous_end = match.end()
        if not current_law:
            continue
        abbr = law_to_abbr(current_law)
        if not abbr:
            continue
        try:
            number = cn_to_int(match.group(1))
        except ValueError:
            continue
        results.append((f"{abbr}-{number}", match.group(0)))
    return results


def _expand_article_lists(text: str) -> str:
    """把「第667、675、680条」展开成「第667条、第675条、第680条」。"""
    def _repl(match: re.Match[str]) -> str:
        numbers = [match.group(1), *re.findall(_NUM, match.group(2))]
        return "、".join(f"第{number}条" for number in numbers)

    return _ARTICLE_LIST_RE.sub(_repl, text)


def _detect_law(chunk: str, known_names: set[str]) -> str | None:
    """从两条法令之间的片段识别法律名：已知名称优先取最长，其次按法律后缀推断。"""
    cleaned = chunk.strip(" \t，,、;；。:：")
    if not cleaned:
        return None
    hits = [name for name in known_names if name and name in cleaned]
    if hits:
        return max(hits, key=len)
    match = _LAW_GUESS_RE.search(cleaned)
    return match.group(0) if match else None


def load_law_ids(laws_dir: Path) -> set[str]:
    """读取法条库中所有 id。"""
    ids: set[str] = set()
    if not laws_dir.exists():
        return ids
    for path in sorted(laws_dir.glob("*.jsonl")):
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"[告警] 无法读取法条文件 {path.name}：{exc.__class__.__name__}")
            continue
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            article_id = row.get("id") if isinstance(row, dict) else None
            if isinstance(article_id, str) and article_id.strip():
                ids.add(article_id.strip())
    return ids


def iter_basis_entries(doc: Any) -> list[tuple[str, str]]:
    """从要件清单 YAML 中取出 [(要件 id, legal_basis 文本), ...]。"""
    entries: list[tuple[str, str]] = []
    requirements = doc.get("requirements") if isinstance(doc, dict) else None
    if not isinstance(requirements, list):
        return entries
    for item in requirements:
        if not isinstance(item, dict):
            continue
        req_id = str(item.get("id") or "（未命名要件）").strip()
        basis = item.get("legal_basis")
        if isinstance(basis, str):
            entries.append((req_id, basis))
        elif isinstance(basis, list):
            for one in basis:
                if isinstance(one, str):
                    entries.append((req_id, one))
    return entries


def main(argv: list[str] | None = None) -> int:
    """命令行入口：命中打印清单，未命中退出码 1。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):  # pragma: no cover
        pass

    parser = argparse.ArgumentParser(description="校验要件清单的 legal_basis 是否命中法条库")
    parser.add_argument(
        "--requirements", default=str(DEFAULT_REQUIREMENTS_DIR), help="要件清单目录，默认 config/requirements"
    )
    parser.add_argument("--laws", default=str(DEFAULT_LAWS_DIR), help="法条库目录，默认 data/laws")
    args = parser.parse_args(argv)

    requirements_dir = _resolve(args.requirements)
    laws_dir = _resolve(args.laws)

    yaml_files = sorted(requirements_dir.glob("*.yaml")) + sorted(requirements_dir.glob("*.yml"))
    if not yaml_files:
        print(f"尚无要件清单（阶段二填充）：{requirements_dir}")
        return 0

    try:
        import yaml
    except ImportError:
        print("[错误] 未安装 PyYAML，无法读取要件清单，请执行 pip install pyyaml")
        return 1

    law_ids = load_law_ids(laws_dir)
    if not law_ids:
        print(f"[告警] 法条库为空或未找到：{laws_dir}")
        print("请先运行 python backend/scripts/build_laws.py 导入法条，再执行本校验。")

    hit: list[tuple[str, str, str]] = []
    missed: list[tuple[str, str, str]] = []
    unsupported: list[tuple[str, str, str]] = []

    for path in yaml_files:
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            print(f"[失败] {path.name} 解析失败：{exc.__class__.__name__}")
            missed.append((path.name, "（文件）", "解析失败"))
            continue

        entries = iter_basis_entries(doc)
        if not entries:
            print(f"[提示] {path.name} 未找到 requirements / legal_basis 字段")
            continue

        for req_id, basis_text in entries:
            normalized = normalize_basis(basis_text)
            if not normalized:
                unsupported.append((path.name, req_id, basis_text))
                continue
            for article_id, snippet in normalized:
                if article_id in law_ids:
                    hit.append((path.name, req_id, f"{basis_text} → {article_id}"))
                else:
                    missed.append((path.name, req_id, f"{basis_text} → {article_id}（{snippet}）"))

    print("")
    print("法律依据校验结果")
    print(f"  要件清单目录：{requirements_dir}")
    print(f"  法条库目录：{laws_dir}（共 {len(law_ids)} 条）")
    if hit:
        print(f"  [命中] {len(hit)} 条：")
        for file_name, req_id, detail in hit:
            print(f"    - {file_name} / {req_id}：{detail}")
    if missed:
        print(f"  [未命中] {len(missed)} 条：")
        for file_name, req_id, detail in missed:
            print(f"    - {file_name} / {req_id}：{detail}")
    if unsupported:
        print(f"  [无法解析] {len(unsupported)} 条（请写成「法律简称第X条」）：")
        for file_name, req_id, detail in unsupported:
            print(f"    - {file_name} / {req_id}：{detail}")

    print(f"  小计：命中 {len(hit)}，未命中 {len(missed)}，无法解析 {len(unsupported)}")
    if missed or unsupported:
        print("  [结论] 校验未通过：存在未命中或无法解析的法律依据。")
        return 1
    print("  [结论] 校验通过：全部 legal_basis 均可在法条库中查到。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
