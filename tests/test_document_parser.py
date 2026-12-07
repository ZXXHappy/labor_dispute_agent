"""通用材料读取与法条识别的离线职责回归。"""
from docx import Document
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from backend.app.service.document_parser import read_source


def test_plain_contract_material_does_not_require_article_headings(tmp_path):
    path = tmp_path / "劳动合同.txt"
    text = "员工姓名：张三\n入职日期：2026年1月1日\n双方签字确认。"
    path.write_bytes(text.encode("gb18030"))
    extracted, spans = read_source(path)
    assert extracted == text
    assert spans and spans[0].page is None


def test_docx_reader_keeps_paragraphs_without_legal_recognition(tmp_path):
    path = tmp_path / "通知.docx"
    doc = Document()
    doc.add_paragraph("张三：")
    doc.add_paragraph("请于周一办理工作交接。")
    doc.save(path)
    text, spans = read_source(path)
    assert text == "张三：\n\n请于周一办理工作交接。"
    assert len(spans) == 2 and all(s.page is None for s in spans)


def test_pdf_reader_preserves_page_spans(tmp_path):
    path = tmp_path / "材料.pdf"
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path))
    for text in ["第一页材料内容。", "第二页签名记录。"]:
        pdf.setFont("STSong-Light", 12)
        pdf.drawString(30, 750, text)
        pdf.showPage()
    pdf.save()
    text, spans = read_source(path)
    assert "第一页材料内容。" in text and "第二页签名记录。" in text
    assert [s.page for s in spans] == [1, 2]


def test_empty_document_is_not_silently_accepted(tmp_path):
    path = tmp_path / "空白.txt"
    path.write_text("\n\n", "utf-8")
    with pytest.raises(ValueError, match="提取不到正文"):
        read_source(path)
