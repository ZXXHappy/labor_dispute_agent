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
        spans.append(TextSpan(offset, offset + len(content), page))
        offset += len(content)
    return "".join(text_parts), tuple(spans)


def decode_txt(raw: bytes, filename: str) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{filename}: 无法解码（已尝试 utf-8-sig、gb18030）")


def read_source(path: Path) -> tuple[str, tuple[TextSpan, ...]]:
    """按扩展名读取；PDF 保留每页在拼接文本中的位置。"""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"{path.name}: 不支持的格式 {suffix or '(无扩展名)'}")
    try:
        if suffix == ".pdf":
            pages = [(page.extract_text() or "", number) for number, page in enumerate(PdfReader(path).pages, 1)]
            text, spans = _join_text(pages, "\n")
        elif suffix == ".docx":
            paragraphs = [(paragraph.text, None) for paragraph in DocxDocument(path).paragraphs]
            text, spans = _join_text(paragraphs, "\n\n")
        else:
            text, spans = _join_text([(decode_txt(path.read_bytes(), path.name), None)], "")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"{path.name}: {suffix[1:].upper()} 读取失败：{exc}") from exc
    if not text.strip():
        raise ValueError(f"{path.name}: 提取不到正文；扫描版 PDF 请先 OCR")
    return text, spans


