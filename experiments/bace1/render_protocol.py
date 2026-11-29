"""Print the three sections of the frozen protocol from the editable Markdown source."""

from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer


def render():
    root = Path(__file__).resolve().parent
    source = (root / "protocol.md").read_text(encoding="utf-8").strip().replace("−", "-")
    intro, *sections = source.split("\n## ")
    title, lead = intro.split("\n\n", 1)
    for name, path in (("Deng", "Deng.ttf"), ("DengB", "Dengb.ttf")):
        pdfmetrics.registerFont(TTFont(name, str(Path("C:/Windows/Fonts") / path)))
    out = root / "output/pdf/BACE1-L4-protocol.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(out), pagesize=A4, leftMargin=50, rightMargin=50, topMargin=62,
                            bottomMargin=58, title=title.lstrip("# "), author="RSI-MOL")
    body = ParagraphStyle("Body", fontName="Deng", fontSize=11.5, leading=19, spaceAfter=12,
                          wordWrap="CJK", textColor=colors.HexColor("#142d38"))
    heading = ParagraphStyle("Section", parent=body, fontName="DengB", fontSize=19,
                             leading=26, spaceAfter=18, textColor=colors.HexColor("#0c5a5a"))
    main_title = ParagraphStyle("Title", parent=heading, fontSize=23, leading=30, spaceAfter=13)
    parts = []
    for i, section in enumerate(sections):
        name, prose = section.strip().split("\n\n", 1)
        if i:
            parts.append(PageBreak())
        else:
            parts += [Paragraph(escape(title.lstrip("# ")), main_title),
                      Paragraph(escape(lead.strip()), body), Spacer(1, 5)]
        parts.append(Paragraph(escape(name), heading))
        for para in prose.split("\n\n"):
            parts.append(Paragraph(escape(para), body))

    def decorate(canvas, frame):
        width, height = A4
        canvas.setFont("DengB", 9)
        canvas.setFillColor(colors.HexColor("#285963"))
        canvas.drawString(55, height - 33, "RSI-MOL   /   实验协议")
        canvas.drawRightString(width - 55, height - 33, "4DJX   ·   L4")
        canvas.setStrokeColor(colors.HexColor("#aac3c6"))
        canvas.line(55, height - 44, width - 55, height - 44)
        canvas.line(55, 44, width - 55, 44)
        canvas.setFont("Deng", 9)
        canvas.drawString(55, 30, "2026-11-28   L4 修订版")
        canvas.drawRightString(width - 55, 30, f"{frame.page}  /  {len(sections)}")

    doc.build(parts, onFirstPage=decorate, onLaterPages=decorate)


if __name__ == "__main__":
    render()
