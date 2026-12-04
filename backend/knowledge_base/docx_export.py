"""
Markdown -> branded .docx (Cogentix Research Brand Guidelines v1.0).

Cover: near-black block with the COGENTIX / Research wordmark text, orange
accent bar, white title, kind + date, tagline. Body: Inter (Word falls back to
Arial), orange bold headings, #4A4A4A body text. Markdown pipe tables and simple
HTML <table>s become real Word tables (orange header row, #FFFBEB banding,
thin #E5E7EB borders). Footer: brand line + page number.
"""

import io
import re
from datetime import date
from html.parser import HTMLParser
from typing import List, Optional

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ORANGE = "E8890B"
NEAR_BLACK = "1A1A1A"
BODY = "4A4A4A"
BAND = "FFFBEB"
BORDER = "E5E7EB"
WHITE = "FFFFFF"
FONT = "Inter"
FALLBACK = "Arial"
TAGLINE = "Human insights that drive better decisions"
FOOTER = ("Cogentix Research | www.cogentixresearch.com | "
          "ESOMAR-aligned practices · Privacy-first research")

KIND_LABELS = {
    "proposal": "Proposal",
    "questionnaire": "Questionnaire",
    "case_study": "Case Study",
    "email_reply": "Email Reply",
    "answer": "Knowledge Base Answer",
}


# ---------------------------------------------------------------- low-level xml

def _rgb(hex_: str) -> RGBColor:
    return RGBColor.from_string(hex_)


def _set_font(run_or_style, size: Optional[float] = None, color: Optional[str] = None,
              bold: Optional[bool] = None, italic: Optional[bool] = None) -> None:
    font = run_or_style.font
    font.name = FONT
    el = run_or_style.element if hasattr(run_or_style, "element") else run_or_style._element
    rpr = el.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), FONT)
    if size is not None:
        font.size = Pt(size)
    if color is not None:
        font.color.rgb = _rgb(color)
    if bold is not None:
        font.bold = bold
    if italic is not None:
        font.italic = italic


def _shade(cell, fill: str) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcpr.append(shd)


def _table_borders(table, color: str = BORDER, size: int = 4, none: bool = False) -> None:
    tblpr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        b = OxmlElement(f"w:{edge}")
        b.set(qn("w:val"), "nil" if none else "single")
        if not none:
            b.set(qn("w:sz"), str(size))
            b.set(qn("w:space"), "0")
            b.set(qn("w:color"), color)
        borders.append(b)
    tblpr.append(borders)


def _cell_margins(table, cm: float) -> None:
    tblpr = table._tbl.tblPr
    mar = OxmlElement("w:tblCellMar")
    twips = str(int(cm * 567))
    for edge in ("top", "left", "bottom", "right"):
        m = OxmlElement(f"w:{edge}")
        m.set(qn("w:w"), twips)
        m.set(qn("w:type"), "dxa")
        mar.append(m)
    tblpr.append(mar)


def _repeat_header(row) -> None:
    trpr = row._tr.get_or_add_trPr()
    h = OxmlElement("w:tblHeader")
    h.set(qn("w:val"), "true")
    trpr.append(h)


def _page_field(paragraph) -> None:
    run = paragraph.add_run()
    _set_font(run, size=8, color=BODY)
    for tag, text in (("begin", None), (None, "PAGE"), ("end", None)):
        if tag:
            fc = OxmlElement("w:fldChar")
            fc.set(qn("w:fldCharType"), tag)
            run._r.append(fc)
        else:
            instr = OxmlElement("w:instrText")
            instr.set(qn("xml:space"), "preserve")
            instr.text = text
            run._r.append(instr)


# ---------------------------------------------------------------- inline markdown

_INLINE = re.compile(r"(\*\*[^*]+\*\*|__[^_]+__|\*[^*\s][^*]*\*|_[^_\s][^_]*_|`[^`]+`)")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")


def _add_inline(paragraph, text: str, size: float = 10.5, color: str = BODY,
                bold: bool = False) -> None:
    text = _LINK.sub(r"\1 (\2)", text)
    for part in _INLINE.split(text):
        if not part:
            continue
        b, i, t = bold, False, part
        if (part.startswith("**") and part.endswith("**")) or \
                (part.startswith("__") and part.endswith("__")):
            b, t = True, part[2:-2]
        elif len(part) > 2 and ((part[0] == part[-1] == "*") or (part[0] == part[-1] == "_")):
            i, t = True, part[1:-1]
        elif part.startswith("`") and part.endswith("`"):
            t = part[1:-1]
        run = paragraph.add_run(t)
        _set_font(run, size=size, color=color, bold=b, italic=i)


# ---------------------------------------------------------------- tables

_SEP_CELL = re.compile(r"^\s*:?-{2,}:?\s*$")


def _split_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = re.split(r"(?<!\\)\|", s)
    return [c.strip().replace("\\|", "|") for c in cells]


def _is_sep(line: str) -> bool:
    cells = _split_row(line)
    return bool(cells) and all(_SEP_CELL.match(c) for c in cells)


def parse_pipe_table(lines: List[str]) -> List[List[str]]:
    """Pipe-table lines -> rows (header first, separator dropped)."""
    return [_split_row(ln) for ln in lines if ln.strip() and not _is_sep(ln)]


class _HTMLTableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: List[List[str]] = []
        self._row: Optional[List[str]] = None
        self._cell: Optional[List[str]] = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            if self._row is None:
                self._row = []
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_html_table(html: str) -> List[List[str]]:
    p = _HTMLTableParser()
    p.feed(html)
    p.close()
    return p.rows


def _add_table(doc, rows: List[List[str]]) -> None:
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return
    ncols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=ncols)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    _table_borders(table)
    for ri, row in enumerate(rows):
        for ci in range(ncols):
            cell = table.cell(ri, ci)
            text = row[ci] if ci < len(row) else ""
            para = cell.paragraphs[0]
            para.paragraph_format.space_after = Pt(2)
            if ri == 0:
                _shade(cell, ORANGE)
                _add_inline(para, text, size=9.5, color=WHITE, bold=True)
            else:
                if ri % 2 == 0:
                    _shade(cell, BAND)
                _add_inline(para, text, size=9.5, color=BODY)
    _repeat_header(table.rows[0])
    doc.add_paragraph().paragraph_format.space_after = Pt(4)


# ---------------------------------------------------------------- document

def _base_styles(doc) -> None:
    normal = doc.styles["Normal"]
    _set_font(normal, size=10.5, color=BODY)
    pf = normal.paragraph_format
    pf.line_spacing = 1.2
    pf.space_after = Pt(6)
    pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
    for level, size in ((1, 18), (2, 14), (3, 12), (4, 11)):
        st = doc.styles[f"Heading {level}"]
        _set_font(st, size=size, color=ORANGE, bold=True, italic=False)
        st.paragraph_format.space_before = Pt(14 if level <= 2 else 10)
        st.paragraph_format.space_after = Pt(6)
        st.paragraph_format.keep_with_next = True
    for name in ("List Bullet", "List Number"):
        try:
            _set_font(doc.styles[name], size=10.5, color=BODY)
        except KeyError:
            pass


def _cover(doc, title: str, kind: str) -> None:
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _table_borders(table, none=True)
    _cell_margins(table, 1.2)
    cell = table.cell(0, 0)
    cell.width = Cm(17)
    _shade(cell, NEAR_BLACK)

    def line(text, size, color, bold=False, space_before=0, space_after=4, italic=False):
        p = cell.add_paragraph() if cell.paragraphs[-1].text or len(cell.paragraphs) > 1 \
            else cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(space_after)
        r = p.add_run(text)
        _set_font(r, size=size, color=color, bold=bold, italic=italic)
        return p

    p = line("COGENTIX", 30, WHITE, bold=True, space_before=60, space_after=0)
    r = p.add_run("  Research")
    _set_font(r, size=16, color=WHITE)

    # Orange accent bar: a short paragraph with a thick orange bottom border.
    bar = cell.add_paragraph()
    bar.paragraph_format.space_after = Pt(28)
    ppr = bar._p.get_or_add_pPr()
    pbdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "36")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), ORANGE)
    pbdr.append(bottom)
    ppr.append(pbdr)
    ind = OxmlElement("w:ind")
    ind.set(qn("w:right"), str(int(11 * 567)))
    ppr.append(ind)

    line(title or "Untitled", 26, WHITE, bold=True, space_after=10)
    line(f"{KIND_LABELS.get(kind, (kind or 'Document').replace('_', ' ').title())}"
         f"  ·  {date.today().strftime('%d %B %Y')}", 12, ORANGE, bold=True, space_after=140)
    line(TAGLINE, 12, WHITE, italic=True, space_after=50)

    brk = doc.add_paragraph()
    brk.add_run().add_break(WD_BREAK.PAGE)


def _footer(doc) -> None:
    section = doc.sections[0]
    footer = section.footer
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    r = p.add_run(FOOTER + "    Page ")
    _set_font(r, size=8, color=BODY)
    _page_field(p)


_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)[-*+•]\s+(.*)$")
_NUMBER = re.compile(r"^(\s*)(\d+)[.)]\s+(.*)$")
_HR = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")


def _render_markdown(doc, markdown: str) -> None:
    lines = (markdown or "").replace("\r\n", "\n").split("\n")
    i, para_buf = 0, []

    def flush():
        if para_buf:
            p = doc.add_paragraph()
            _add_inline(p, " ".join(s.strip() for s in para_buf))
            para_buf.clear()

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            flush(); i += 1; continue

        if stripped.startswith("```"):
            flush()
            i += 1
            code = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i]); i += 1
            i += 1
            p = doc.add_paragraph()
            r = p.add_run("\n".join(code))
            r.font.name = "Consolas"
            r.font.size = Pt(9)
            continue

        if re.match(r"<table\b", stripped, re.I):
            flush()
            html = []
            while i < len(lines):
                html.append(lines[i])
                if re.search(r"</table>", lines[i], re.I):
                    i += 1
                    break
                i += 1
            _add_table(doc, parse_html_table("\n".join(html)))
            continue

        if stripped.startswith("|") and i + 1 < len(lines) and _is_sep(lines[i + 1]):
            flush()
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i]); i += 1
            _add_table(doc, parse_pipe_table(block))
            continue

        m = _HEADING.match(stripped)
        if m:
            flush()
            level = min(len(m.group(1)), 4)
            h = doc.add_heading(level=level)
            _add_inline(h, m.group(2).replace("**", ""), size={1: 18, 2: 14, 3: 12, 4: 11}[level],
                        color=ORANGE, bold=True)
            i += 1
            continue

        if _HR.match(stripped):
            flush(); i += 1; continue

        m = _BULLET.match(line)
        if m:
            flush()
            p = doc.add_paragraph(style="List Bullet")
            if len(m.group(1).expandtabs(4)) >= 2:
                p.paragraph_format.left_indent = Cm(1.6)
            _add_inline(p, m.group(2))
            i += 1
            continue

        m = _NUMBER.match(line)
        if m:
            flush()
            p = doc.add_paragraph()
            depth = 1 if len(m.group(1).expandtabs(4)) >= 2 else 0
            p.paragraph_format.left_indent = Cm(0.9 + 0.7 * depth)
            p.paragraph_format.first_line_indent = Cm(-0.6)
            p.paragraph_format.space_after = Pt(3)
            _add_inline(p, f"{m.group(2)}. ")
            _add_inline(p, m.group(3))
            i += 1
            continue

        if stripped.startswith(">"):
            flush()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.8)
            _add_inline(p, stripped.lstrip("> ").strip())
            for r in p.runs:
                r.font.italic = True
            i += 1
            continue

        para_buf.append(line)
        i += 1
    flush()


def build_docx(title: str, markdown: str, kind: str = "") -> bytes:
    doc = Document()
    section = doc.sections[0]
    section.left_margin = section.right_margin = Cm(2.2)
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    doc.core_properties.title = title or ""
    doc.core_properties.author = "Cogentix Research"
    _base_styles(doc)
    _cover(doc, title, kind)
    _render_markdown(doc, markdown)
    _footer(doc)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def safe_filename(title: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._ -]+", "", title or "").strip().replace(" ", "_")
    return (base[:80] or "document") + ".docx"
