"""通用文档文字读取；不识别法条，也不写入公共法律知识库。"""
from dataclasses import dataclass
from pathlib import Path
from docx import Document as DocxDocument
from pypdf import PdfReader

SUPPORTED_SUFFIXES = {".pdf", ".docx", ".txt"}

@dataclass(frozen=True)
class TextSpan:
    start: int
    end: int
    page: int | None
    location: str = ""


def _join_text(parts: list[tuple[str, int | None]], separator: str) -> tuple[str, tuple[TextSpan, ...]]:
    text_parts: list[str] = []
    spans: list[TextSpan] = []
    offset = 0
    for raw, page in parts:
        content = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not content:
            continue
        if text_parts:
            text_parts.append(separator)
            offset += len(separator)
        text_parts.append(content)
        spans.append(TextSpan(offset, offset + len(content), page, f"第{page}页" if page else f"段落{len(spans) + 1}"))
        offset += len(content)
    return "".join(text_parts), tuple(spans)


def decode_txt(raw: bytes, filename: str) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{filename}: 无法解码（已尝试 utf-8-sig、gb18030）")


def read_source(path: Path, *, max_chars: int | None = None, max_pages: int | None = None) -> tuple[str, tuple[TextSpan, ...]]:
    """按扩展名读取；PDF 保留每页在拼接文本中的位置。"""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"{path.name}: 不支持的格式 {suffix or '(无扩展名)'}")
    try:
        if suffix == ".pdf":
            reader = PdfReader(path)
            if reader.is_encrypted:
                raise ValueError(f"{path.name}: 加密 PDF 请先解密")
            if max_pages is not None and len(reader.pages) > max_pages:
                raise ValueError("PDF 页数过多，请拆分材料")
            pages, count = [], 0
            for number, page in enumerate(reader.pages, 1):
                content = page.extract_text() or ""
                count += len(content)
                if max_chars is not None and count > max_chars:
                    raise ValueError("提取文本过长，请拆分材料")
                pages.append((content, number))
            text, spans = _join_text(pages, "\n")
        elif suffix == ".docx":
            from docx.table import Table
            document = DocxDocument(path)
            parts, locations = [], []
            for index, block in enumerate(document.iter_inner_content(), 1):
                if isinstance(block, Table):
                    for row_index, row in enumerate(block.rows, 1):
                        parts.append((" | ".join(cell.text for cell in row.cells), None))
                        locations.append(f"表格{index}行{row_index}")
                else:
                    parts.append((block.text, None))
                    locations.append(f"段落{index}")
            text, spans = _join_text(parts, "\n\n")
            nonempty = [location for (raw, _), location in zip(parts, locations) if raw.strip()]
            spans = tuple(TextSpan(span.start, span.end, None, location) for span, location in zip(spans, nonempty))
        else:
            text, spans = _join_text([(decode_txt(path.read_bytes(), path.name), None)], "")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"{path.name}: {suffix[1:].upper()} 读取失败：{exc}") from exc
    if not text.strip():
        raise ValueError(f"{path.name}: 提取不到正文；扫描版 PDF 请先 OCR")
    return text, spans


