"""合同审查的文本处理：解码、解析、切分、类型识别。

只做确定性工作，不调用模型；文件内容全程在内存中处理，不落盘、不写日志。
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass

# 合同正文上限：超出部分在条款边界截断，并在结果里提示
MAX_CONTRACT_CHARS = 20_000
# 条款数量上限：极长的附件表格不应被当成条款逐一审查
MAX_CLAUSES = 200

# 「第X条」优先级最高
_ARTICLE_RE = re.compile(r"^\s*第[一二三四五六七八九十百千零〇两0-9]{1,6}条")
# 其次是「一、」「二、」这类中文序号
_CN_ITEM_RE = re.compile(r"^\s*[一二三四五六七八九十]{1,3}[、.．]")
# 最后是「1.」「2、」这类阿拉伯数字序号
_NUM_ITEM_RE = re.compile(r"^\s*\d{1,3}[、.．)）]")

# 买卖合同的特征词：命中 2 个以上才认为是买卖合同
_BUY_SELL_WORDS = ("出卖人", "买受人", "卖方", "买方", "供货", "货物", "价款", "验收", "交付")


@dataclass(frozen=True)
class Clause:
    """切分后的一条条款。`title` 是条款号（如「第三条」），用于在结果里定位。"""

    title: str
    text: str


def extract_text(filename: str, data: bytes) -> str:
    """把上传的文件转成纯文本；格式不支持时抛 ValueError（由接口转成 400）。"""
    suffix = (filename or "").lower().rsplit(".", 1)[-1]
    if suffix == "docx":
        return _read_docx(data)
    if suffix in ("txt", "md", "text"):
        return _decode_text(data)
    raise ValueError("只支持 .txt 与 .docx 格式，扫描件请先转成文字版")


def _decode_text(data: bytes) -> str:
    """按 UTF-8 优先、GB18030 兜底解码：国内 Word 导出的 txt 多半是 GBK。"""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("文本编码无法识别，请另存为 UTF-8 编码后重试")


def _read_docx(data: bytes) -> str:
    try:
        from docx import Document  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - 依赖缺失时才会走到
        raise ValueError("服务端缺少 python-docx，无法解析 Word 文件") from exc
    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 - 解析失败统一转成可读提示
        raise ValueError("Word 文件解析失败，请确认文件未损坏") from exc
    lines = [paragraph.text.strip() for paragraph in document.paragraphs]
    return "\n".join(line for line in lines if line)


def truncate(text: str, limit: int | None = None) -> tuple[str, bool]:
    """超长时在最近的条款边界截断，返回（正文，是否截断）。"""
    if limit is None:
        limit = MAX_CONTRACT_CHARS
    if len(text) <= limit:
        return text, False
    head = text[:limit]
    boundary = max(head.rfind("\n第"), head.rfind("\n一、"), head.rfind("\n二、"))
    if boundary > limit // 2:
        head = head[:boundary]
    return head.strip(), True


def detect_contract_type(text: str) -> str | None:
    """只识别买卖合同；识别不出返回 None，由接口明确拒绝。"""
    hits = sum(1 for word in _BUY_SELL_WORDS if word in text)
    return "买卖合同" if hits >= 2 else None


def split_clauses(text: str) -> list[Clause]:
    """按「第X条」切分；没有编号时退到中文序号、阿拉伯数字序号，最后按空行分段。"""
    lines = [line.strip() for line in text.splitlines()]
    starts = [
        index
        for index, line in enumerate(lines)
        if line and (_ARTICLE_RE.match(line) or _CN_ITEM_RE.match(line) or _NUM_ITEM_RE.match(line))
    ]
    if not starts:
        return _split_by_blank_line(text)

    clauses: list[Clause] = []
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        body = "\n".join(line for line in lines[start:end] if line).strip()
        if not body:
            continue
        clauses.append(Clause(title=_title_of(body.splitlines()[0]), text=body))
        if len(clauses) >= MAX_CLAUSES:
            break
    return clauses


def _split_by_blank_line(text: str) -> list[Clause]:
    blocks = [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]
    if not blocks:
        return [Clause(title="全文", text=text.strip())] if text.strip() else []
    return [
        Clause(title=f"第{index + 1}段", text=block)
        for index, block in enumerate(blocks[:MAX_CLAUSES])
    ]


def _title_of(line: str) -> str:
    """取条款的编号部分作为标题，取不到就截前 12 个字。"""
    for pattern in (_ARTICLE_RE, _CN_ITEM_RE, _NUM_ITEM_RE):
        match = pattern.match(line)
        if match:
            return line[: match.end()].strip()
    return line[:12].strip()
