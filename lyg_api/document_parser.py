"""文档解析与切分。

支持格式：
    pdf   按页提取文本，保留页码
    docx  按段落提取
    xlsx  逐工作表逐行提取为文本行
    html  去标签、保留段落
    txt / md  直接读取

设计取舍：
    解析只负责"把文件变成带位置信息的文本块"，不做业务判断；
    条款切分属于业务逻辑，单独一层，便于后续替换为分行业策略。
"""

from __future__ import annotations

import re
from pathlib import Path

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".html", ".htm", ".txt", ".md"}

CLAUSE_PATTERN = re.compile(r"第[一二三四五六七八九十百零〇0-9]{1,4}条")
CHAPTER_PATTERN = re.compile(r"第[一二三四五六七八九十百零〇0-9]{1,4}[章节]")


class UnsupportedFormatError(ValueError):
    """不支持的文件格式。"""


class ParseError(RuntimeError):
    """解析失败。"""


def parse_document_native(path: Path) -> tuple[str, list[dict], str]:
    """优先使用 Semantica 原生解析器，按格式择优。

    取舍依据（已实测）：
        PDF / DOCX / XLSX / PPTX 用原生：结构化字段丰富（段落、表格、章节）；
        HTML / TXT / MD 用自研：原生 HTML 解析保留导航与页脚，噪音显著更多
        （实测 4512 字符中大量是菜单文本）。

    返回（全文, 分段, 解析器标识）。
    """
    suffix = path.suffix.lower()
    if suffix in (".html", ".htm", ".txt", ".md"):
        text, blocks = parse_document(path)
        return text, blocks, "lyg-clean"

    try:
        from semantica.parse.document_parser import DocumentParser

        result = DocumentParser().parse_document(path)
        data = result if isinstance(result, dict) else vars(result)
        text = str(data.get("full_text") or data.get("text") or "")
        if not text.strip():
            raise ParseError("原生解析未产出文本")

        blocks: list[dict] = []
        for paragraph in data.get("paragraphs") or []:
            value = (paragraph.get("text") if isinstance(paragraph, dict)
                     else getattr(paragraph, "text", None))
            if value:
                blocks.append({"page": None, "text": str(value).strip()})
        if not blocks:
            blocks = [{"page": None, "text": line.strip()}
                      for line in text.splitlines() if line.strip()]
        return text, blocks, "semantica-native"
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("PDF 提取失败，退化为原生解析: %s", exc)
        text, blocks = parse_document(path)
        return text, blocks, "lyg-fallback"


def parse_document(path: Path) -> tuple[str, list[dict]]:
    """解析文件，返回（全文, 分段列表）。

    分段元素：{"page": int|None, "text": str}
    """
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFormatError(f"不支持的文件格式: {suffix}")

    if suffix == ".pdf":
        return _parse_pdf(path)
    if suffix == ".docx":
        return _parse_docx(path)
    if suffix == ".xlsx":
        return _parse_xlsx(path)
    if suffix in (".html", ".htm"):
        return _parse_html(path)
    return _parse_text(path)


def _parse_pdf(path: Path) -> tuple[str, list[dict]]:
    """按页提取 PDF 文本。"""
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 pypdf 依赖") from exc

    try:
        reader = PdfReader(str(path))
        blocks = []
        for index, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                blocks.append({"page": index, "text": text})
    except Exception as exc:
        raise ParseError(f"PDF 解析失败: {type(exc).__name__}") from exc

    if not blocks:
        raise ParseError("PDF 未提取到任何文本，可能是扫描件，需要 OCR")
    return "\n".join(block["text"] for block in blocks), blocks


def _parse_docx(path: Path) -> tuple[str, list[dict]]:
    """按段落提取 DOCX 文本。"""
    try:
        import docx
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 python-docx 依赖") from exc

    try:
        document = docx.Document(str(path))
    except Exception as exc:
        raise ParseError(f"DOCX 解析失败: {type(exc).__name__}") from exc

    blocks = []
    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if text:
            blocks.append({"page": None, "text": text})
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                blocks.append({"page": None, "text": " | ".join(cells)})

    if not blocks:
        raise ParseError("DOCX 未提取到任何文本")
    return "\n".join(block["text"] for block in blocks), blocks


def _parse_xlsx(path: Path) -> tuple[str, list[dict]]:
    """逐工作表逐行提取，行内单元格用 | 连接。"""
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 openpyxl 依赖") from exc

    try:
        workbook = load_workbook(str(path), data_only=True)
    except Exception as exc:
        raise ParseError(f"XLSX 解析失败: {type(exc).__name__}") from exc

    blocks = []
    for sheet in workbook.worksheets:
        blocks.append({"page": None, "text": f"[工作表] {sheet.title}"})
        for row in sheet.iter_rows(values_only=True):
            cells = ["" if cell is None else str(cell).strip() for cell in row]
            if any(cells):
                blocks.append({"page": None, "text": " | ".join(cells)})

    if len(blocks) <= 1:
        raise ParseError("XLSX 未提取到数据行")
    return "\n".join(block["text"] for block in blocks), blocks


def _parse_html(path: Path) -> tuple[str, list[dict]]:
    """去标签，保留段落边界。"""
    raw = path.read_text(encoding="utf-8", errors="ignore")
    cleaned = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    cleaned = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", cleaned)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = cleaned.replace("&nbsp;", " ").replace("&amp;", "&")
    cleaned = re.sub(r"[ \t\u00a0]+", " ", cleaned)

    blocks = []
    for line in cleaned.split("\n"):
        text = line.strip()
        if len(text) >= 4:
            blocks.append({"page": None, "text": text})
    if not blocks:
        raise ParseError("HTML 未提取到正文")
    return "\n".join(block["text"] for block in blocks), blocks


def _parse_text(path: Path) -> tuple[str, list[dict]]:
    """纯文本 / Markdown。"""
    text = path.read_text(encoding="utf-8", errors="ignore")
    if not text.strip():
        raise ParseError("文件内容为空")
    blocks = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            blocks.append({"page": None, "text": stripped})
    return text, blocks


def detect_category(text: str, file_name: str) -> str:
    """按关键词粗判文档类别，供后续抽取策略选择。"""
    corpus = f"{file_name} {text[:2000]}"
    if re.search(r"第[一二三四五六七八九十百零〇0-9]{1,4}条|条例|办法|规定|通知|公告", corpus):
        return "policy"
    if re.search(r"统计年鉴|年鉴|统计表", corpus):
        return "yearbook"
    if re.search(r"万吨|产量|播种面积|单位面积产量|产值", corpus):
        return "econ"
    return "global"


def split_clauses(text: str, blocks: list[dict]) -> list[dict]:
    """按"第X条"切分条款；无条款编号时按段落聚合。

    返回：[{clause_no, clause_text, char_start, char_end, page}]
    """
    matches = list(CLAUSE_PATTERN.finditer(text))
    clauses: list[dict] = []

    if matches:
        for index, match in enumerate(matches):
            start = match.start()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            body = text[start:end].strip()
            if len(body) < 8:
                continue
            clause_no = match.group(0)
            clause_text = body[len(clause_no):].strip()
            clauses.append({
                "clause_no": clause_no,
                "clause_text": clause_text[:4000],
                "char_start": start,
                "char_end": end,
                "page": _locate_page(start, blocks),
            })
        return clauses

    # 无条款编号：按段落聚合，每 3 段或 600 字一段
    buffer = []
    buffer_start = 0
    offset = 0
    for block in blocks:
        if not buffer:
            buffer_start = offset
        buffer.append(block["text"])
        offset += len(block["text"]) + 1
        if len(buffer) >= 3 or sum(len(item) for item in buffer) >= 600:
            clauses.append({
                "clause_no": f"段{len(clauses) + 1}",
                "clause_text": "\n".join(buffer)[:4000],
                "char_start": buffer_start,
                "char_end": offset,
                "page": _locate_page(buffer_start, blocks),
            })
            buffer = []
    if buffer:
        clauses.append({
            "clause_no": f"段{len(clauses) + 1}",
            "clause_text": "\n".join(buffer)[:4000],
            "char_start": buffer_start,
            "char_end": offset,
            "page": None,
        })
    return clauses


def _locate_page(char_offset: int, blocks: list[dict]) -> int | None:
    """根据字符偏移定位页码（仅 PDF 有页码）。"""
    cursor = 0
    for block in blocks:
        cursor += len(block["text"]) + 1
        if char_offset < cursor:
            return block["page"]
    return None