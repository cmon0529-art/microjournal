"""마이크로 저널 — 시나리오 서식 규칙과 내보내기 (PDF · 워드)

파일 형식은 그냥 텍스트다. 어느 메모장으로 열어도 읽힌다.

    제목: 버섯               ← 맨 위 메타 줄 (표지에 쓰임, 없어도 됨)
    작가: 홍길동

    S#1 성당 / 낮            ← 씬 헤딩: S#로 시작
    녹음이 우거진 성당의…     ← 지문: 그냥 줄
    현서<Tab>엄마 나는…       ← 대사: 인물명, 탭, 대사
    <Tab>(이어지는 대사)      ← 인물명 없이 탭으로 시작하면 대사 칸에 이어 씀

서식 기준은 「버섯」 완고: A4, 왼쪽·오른쪽 여백 1인치, 12pt, 줄 간격 24.5pt,
씬 헤딩·인물명 굵게, 대사는 왼쪽 여백에서 40pt 안쪽(이름이 길면 80pt).
"""
import re
import zipfile
from datetime import date
from xml.sax.saxutils import escape

META_RE = re.compile(r"^(제목|작가|날짜|연락처|버전)\s*:\s*(.*)$")
SCENE_RE = re.compile(r"^S#\s*(\d*)\s*\.?\s*(.*)$")
TIME_WORDS = [
    "저녁 무렵", "해 질 녘", "해질녘", "해질녁", "이른 아침", "늦은 밤", "늦은 오후", "동틀 녘", "동틀녘",
    "새벽", "아침", "오전", "정오", "낮", "한낮", "오후", "저녁", "밤", "한밤", "자정", "황혼", "노을",
    "같은 시각", "이어서", "연속", "회상", "과거", "현재", "몽타주",
]
TIME_ALT = "|".join(sorted((re.escape(w) for w in TIME_WORDS), key=len, reverse=True))


# ---------------------------------------------------------------- 파싱
def split_bold(text):
    """'보통 **굵게** 보통' → [(보통, False), (굵게, True), (보통, False)]. 짝이 안 맞는 ** 는 글자 그대로."""
    parts = text.split("**")
    if len(parts) % 2 == 0:          # ** 가 홀수 개 → 마지막 하나는 그냥 글자
        parts[-2:] = [parts[-2] + "**" + parts[-1]]
    return [(p, i % 2 == 1) for i, p in enumerate(parts) if p]


def strip_bold(text):
    return "".join(seg for seg, _ in split_bold(text))


def is_note(ln):
    return ln.lstrip().startswith("//")


def note_text(ln):
    return ln.lstrip()[2:].strip()


def _for_export(text):
    """내보낼 줄만: 머리말·메모를 빼고, 메모가 빠져 겹친 빈 줄은 하나로."""
    out = []
    for it in classify(text.split("\n")):
        if it[0] in ("meta", "note"):
            continue
        if it[0] == "blank" and out and out[-1][0] == "blank":
            continue
        out.append(it)
    return out


def classify(lines):
    """줄마다 종류를 붙인다: meta / scene / dialogue / action / blank"""
    out = []
    in_meta = True
    for ln in lines:
        if in_meta:
            m = META_RE.match(ln)
            if m:
                out.append(("meta", ln, m.group(1), m.group(2)))
                continue
            if ln.strip():
                in_meta = False
        if not ln.strip():
            out.append(("blank", ln))
        elif is_note(ln):
            out.append(("note", ln))         # // 씬 메모: 화면에만, 내보내기·분량에서 빠진다
        elif SCENE_RE.match(ln):
            out.append(("scene", ln))
        elif "\t" in ln:
            name, _, text = ln.partition("\t")
            out.append(("dialogue", ln, name.strip(), text))
        else:
            out.append(("action", ln))
    return out


def meta_of(text):
    meta = {}
    for item in classify(text.split("\n")):
        if item[0] == "meta":
            meta[item[2]] = item[3].strip()
    return meta


def characters(text):
    """인물명 → (대사 수, 처음 나오는 씬 번호)"""
    stats, scene_no = {}, 0
    for item in classify(text.split("\n")):
        if item[0] == "scene":
            scene_no += 1
        elif item[0] == "dialogue" and item[2]:
            name = re.sub(r"\s*\((V\.?O\.?|O\.?S\.?|E|사이|계속)\)\s*$", "", item[2], flags=re.I).strip()
            n, first = stats.get(name, (0, scene_no))
            stats[name] = (n + 1, first)
    return stats


def places_and_times(text):
    places, times = {}, {}
    for item in classify(text.split("\n")):
        if item[0] == "scene":
            body = SCENE_RE.match(item[1]).group(2)
            if " / " in body:
                p, _, t = body.rpartition(" / ")
                times[t.strip()] = times.get(t.strip(), 0) + 1
            else:
                p = body
            if p.strip():
                places[p.strip()] = places.get(p.strip(), 0) + 1
    return places, times


def scenes(text):
    """[(줄 번호, 씬 번호, 헤딩)]"""
    out, n = [], 0
    for i, ln in enumerate(text.split("\n")):
        m = SCENE_RE.match(ln)
        if m:
            n += 1
            out.append((i, n, m.group(2)))
    return out


# ---------------------------------------------------------------- 표기 통일 · 번호
def normalize_line(ln):
    """한 줄의 표기를 통일한다. 바뀐 줄을 돌려준다."""
    if is_note(ln):
        return ln
    m = SCENE_RE.match(ln)
    if m:
        body = m.group(2).strip()
        # 집 앞/ 낮 · 집 앞 /낮 → 집 앞 / 낮
        body = re.sub(r"\s*/\s*", " / ", body)
        # 집. 낮 · 집, 낮 · 집 - 낮 → 집 / 낮 (마지막이 시간 낱말일 때만)
        if " / " not in body:
            body = re.sub(rf"\s*[.,\-–—]\s*({TIME_ALT})$", r" / \1", body)
        num = m.group(1)
        return f"S#{num} {body}".rstrip() if body else f"S#{num} "
    if "\t" in ln:
        name, _, text = ln.partition("\t")
        name = re.sub(r"\(\s*v\.?\s*o\.?\s*\)", "(V.O.)", name, flags=re.I)
        name = re.sub(r"\(\s*o\.?\s*s\.?\s*\)", "(O.S.)", name, flags=re.I)
        name = re.sub(r"\s+\(", "(", name.rstrip())
        return f"{name}\t{text}"
    return ln


def renumber_and_normalize(text, renumber=True, normalize=True):
    lines = text.split("\n")
    n = 0
    in_meta = True
    for i, ln in enumerate(lines):
        if in_meta and META_RE.match(ln):
            continue
        if ln.strip():
            in_meta = False
        new = normalize_line(ln) if normalize else ln
        m = SCENE_RE.match(new)
        if m and renumber:
            n += 1
            new = f"S#{n} {m.group(2)}".rstrip() if m.group(2) else f"S#{n} "
        lines[i] = new
    return "\n".join(lines)


# ---------------------------------------------------------------- 분량
PAGE_LINES = 28          # A4, 위아래 1인치, 24.5pt 간격
ACTION_CHARS = 37        # 본문 폭 451pt / 12pt
DIALOGUE_CHARS = 34      # 본문 폭 - 40pt


def _wrap_count(text, width):
    w = 0
    for ch in text:
        w += 1 if ord(ch) > 0x2E80 else 0.55
    return max(1, int(-(-w // width)))


def estimate_pages(text):
    lines = 0
    for item in classify(text.split("\n")):
        k = item[0]
        if k in ("meta", "note"):
            continue
        if k in ("blank", "scene"):
            lines += 1
        elif k == "action":
            lines += _wrap_count(item[1], ACTION_CHARS)
        else:
            lines += _wrap_count(item[3], DIALOGUE_CHARS)
    return max(1, round(lines / PAGE_LINES + 0.49)) if lines else 0


# ---------------------------------------------------------------- PDF
PT = dict(page_w=595.28, page_h=841.89, left=72, right=72, top=72, bottom=72,
          size=12, pitch=24.5, dlg=40, dlg_long=80)


def _pango():
    import gi
    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    gi.require_foreign("cairo")
    import cairo
    from gi.repository import Pango, PangoCairo
    return cairo, Pango, PangoCairo


class _PdfWriter:
    def __init__(self, path, font, page_numbers=True):
        self.cairo, self.Pango, self.PangoCairo = _pango()
        self.surface = self.cairo.PDFSurface(path, PT["page_w"], PT["page_h"])
        self.ctx = self.cairo.Context(self.surface)
        self.font = font
        self.page_numbers = page_numbers
        self.page = 0          # 본문 쪽 번호 (표지 제외)
        self.y = PT["top"]
        self.started = False

    def layout(self, text, size=None, bold=False, width=None):
        lay = self.PangoCairo.create_layout(self.ctx)
        self.PangoCairo.context_set_resolution(lay.get_context(), 72)
        desc = self.Pango.FontDescription.from_string(f"{self.font} {size or PT['size']}")
        if bold:
            desc.set_weight(self.Pango.Weight.BOLD)
        lay.set_font_description(desc)
        if width:
            lay.set_width(int(width * self.Pango.SCALE))
            lay.set_wrap(self.Pango.WrapMode.WORD_CHAR)
        if "**" in text and not bold:
            from xml.sax.saxutils import escape as _esc
            lay.set_markup("".join(f"<b>{_esc(t)}</b>" if b else _esc(t) for t, b in split_bold(text)), -1)
        else:
            lay.set_text(strip_bold(text) if "**" in text else text, -1)
        return lay

    def text_width(self, text, bold=False):
        return self.layout(strip_bold(text), bold=bold).get_pixel_extents()[1].width

    def _baseline(self):
        return self.y + PT["pitch"] / 2 + PT["size"] * 0.38

    def _footer(self):
        if self.page_numbers and self.page > 0:
            lay = self.layout(f"- {self.page} -", size=10)
            w = lay.get_pixel_extents()[1].width
            self.ctx.move_to((PT["page_w"] - w) / 2, PT["page_h"] - 46)
            self.PangoCairo.show_layout(self.ctx, lay)

    def new_page(self):
        if self.started:
            self._footer()
            self.ctx.show_page()
        self.started = True
        self.page += 1
        self.y = PT["top"]

    def room(self, lines):
        return self.y + lines * PT["pitch"] <= PT["page_h"] - PT["bottom"]

    def ensure(self, lines=1):
        if not self.started or not self.room(lines):
            self.new_page()

    def blank(self):
        if self.started and self.y > PT["top"]:
            self.y += PT["pitch"]

    def put_lines(self, lay, x):
        n = lay.get_line_count()
        for i in range(n):
            self.ensure(1)
            line = lay.get_line_readonly(i)
            self.ctx.move_to(x, self._baseline())
            self.PangoCairo.show_layout_line(self.ctx, line)
            self.y += PT["pitch"]

    def title_page(self, title, author, when):
        self.started = True
        self.page = 0
        lay = self.layout(title, size=26, bold=True)
        w = lay.get_pixel_extents()[1].width
        self.ctx.move_to((PT["page_w"] - w) / 2, 330)
        self.PangoCairo.show_layout(self.ctx, lay)
        y = 400
        for t, s in ((author, 14), (when, 11)):
            if t:
                lay = self.layout(t, size=s)
                w = lay.get_pixel_extents()[1].width
                self.ctx.move_to((PT["page_w"] - w) / 2, y)
                self.PangoCairo.show_layout(self.ctx, lay)
                y += 30
        self.ctx.show_page()
        self.started = False

    def finish(self):
        if self.started:
            self._footer()
        self.surface.finish()


def export_pdf(text, path, font, title_page=True, page_numbers=True, fallback_title=""):
    meta = meta_of(text)
    w = _PdfWriter(path, font, page_numbers)
    body_w = PT["page_w"] - PT["left"] - PT["right"]
    if title_page:
        w.title_page(meta.get("제목") or fallback_title, meta.get("작가", ""),
                     meta.get("날짜") or date.today().strftime("%Y. %m. %d."))
    items = _for_export(text)
    while items and items[0][0] == "blank":
        items.pop(0)
    for idx, it in enumerate(items):
        kind = it[0]
        if kind == "blank":
            if not w.started:
                continue
            w.ensure(1)
            w.blank()
        elif kind == "scene":
            # 씬 헤딩이 쪽 맨 아래에 홀로 남지 않게
            w.ensure(2)
            w.put_lines(w.layout(it[1].strip(), bold=True, width=body_w), PT["left"])
        elif kind == "action":
            w.put_lines(w.layout(it[1].strip(), width=body_w), PT["left"])
        else:
            name, speech = it[2], it[3].strip()
            nw = w.text_width(name, bold=True) if name else 0
            off = PT["dlg"] if nw < PT["dlg"] - 6 else PT["dlg_long"]
            lay = w.layout(speech or " ", width=body_w - off)
            w.ensure(1)
            if name:
                nl = w.layout(name, bold=True)
                w.ctx.move_to(PT["left"], w._baseline())
                w.PangoCairo.show_layout_line(w.ctx, nl.get_line_readonly(0))
            w.put_lines(lay, PT["left"] + off)
    w.finish()


def export_pdf_prose(text, path, font, page_numbers=True):
    """일반 글: 첫 줄을 제목으로, 나머지는 문단."""
    w = _PdfWriter(path, font, page_numbers)
    body_w = PT["page_w"] - PT["left"] - PT["right"]
    lines = text.split("\n")
    first = True
    for ln in lines:
        if first and ln.strip():
            w.ensure(2)
            w.put_lines(w.layout(ln.strip(), size=16, bold=True, width=body_w), PT["left"])
            w.blank()
            first = False
            continue
        if not ln.strip():
            if w.started:
                w.ensure(1)
                w.blank()
            continue
        w.put_lines(w.layout(ln, width=body_w), PT["left"])
    w.finish()


# ---------------------------------------------------------------- 워드 (.docx)
_TW = 20  # 1pt = 20 twips


def _run(text, bold=False, size=24):
    if "**" in text:
        return "".join(_run1(seg, bold or b, size) for seg, b in split_bold(text))
    return _run1(text, bold, size)


def _run1(text, bold=False, size=24):
    rpr = f'<w:rPr><w:rFonts w:ascii="{{F}}" w:hAnsi="{{F}}" w:eastAsia="{{F}}"/>{"<w:b/>" if bold else ""}<w:sz w:val="{size}"/><w:szCs w:val="{size}"/></w:rPr>'
    parts = text.split("\t")
    out = []
    for i, p in enumerate(parts):
        if i:
            out.append(f"<w:r>{rpr}<w:tab/></w:r>")
        if p:
            out.append(f'<w:r>{rpr}<w:t xml:space="preserve">{escape(p)}</w:t></w:r>')
    return "".join(out)


def _para(runs, ind_left=0, hanging=0, tab=None, align=None, page_break_before=False, keep_next=False):
    # pPr 안의 순서는 워드 규격(OOXML)이 정해 둔 대로여야 한다. 틀리면 워드가 파일을 '손상됨'으로 본다.
    # keepNext → pageBreakBefore → tabs → spacing → ind → jc
    ppr = []
    if keep_next:
        ppr.append("<w:keepNext/>")
    if page_break_before:
        ppr.append("<w:pageBreakBefore/>")
    if tab:
        ppr.append(f'<w:tabs><w:tab w:val="left" w:pos="{tab}"/></w:tabs>')
    ppr.append(f'<w:spacing w:before="0" w:after="0" w:line="{int(PT["pitch"] * _TW)}" w:lineRule="exact"/>')
    if ind_left or hanging:
        ppr.append(f'<w:ind w:left="{ind_left}" w:hanging="{hanging}"/>')
    if align:
        ppr.append(f'<w:jc w:val="{align}"/>')
    return f"<w:p><w:pPr>{''.join(ppr)}</w:pPr>{runs}</w:p>"


def _write_docx(path, body_xml, font, page_numbers=True, title_pg=False):
    ns = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
    footer_ref = '<w:footerReference w:type="default" r:id="rIdFooter"/>' if page_numbers else ""
    sect = (f'<w:sectPr>{footer_ref}<w:pgSz w:w="11906" w:h="16838"/>'
            f'<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
            f'{"<w:titlePg/>" if title_pg else ""}</w:sectPr>')
    doc = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {ns}><w:body>{body_xml.replace("{F}", escape(font))}{sect}</w:body></w:document>'
    footer = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr {ns}><w:p><w:pPr><w:jc w:val="center"/></w:pPr>'
              f'<w:r><w:rPr><w:sz w:val="20"/></w:rPr><w:t xml:space="preserve">- </w:t></w:r>'
              f'<w:r><w:rPr><w:sz w:val="20"/></w:rPr><w:fldChar w:fldCharType="begin"/></w:r>'
              f'<w:r><w:rPr><w:sz w:val="20"/></w:rPr><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
              f'<w:r><w:rPr><w:sz w:val="20"/></w:rPr><w:fldChar w:fldCharType="end"/></w:r>'
              f'<w:r><w:rPr><w:sz w:val="20"/></w:rPr><w:t xml:space="preserve"> -</w:t></w:r></w:p></w:ftr>')
    settings = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:settings {ns}>'
                f'<w:defaultTabStop w:val="800"/></w:settings>')
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
          '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
          '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
          '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>')
    doc_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rIdFooter" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>'
                '<Relationship Id="rIdSettings" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/>'
                '</Relationships>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", doc)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        z.writestr("word/footer1.xml", footer)
        z.writestr("word/settings.xml", settings)


def export_docx(text, path, font, title_page=True, page_numbers=True, fallback_title=""):
    meta = meta_of(text)
    body = []
    if title_page:
        for _ in range(10):
            body.append(_para(""))
        body.append(_para(_run(meta.get("제목") or fallback_title, bold=True, size=52), align="center"))
        body.append(_para(""))
        if meta.get("작가"):
            body.append(_para(_run(meta["작가"], size=28), align="center"))
        body.append(_para(_run(meta.get("날짜") or date.today().strftime("%Y. %m. %d."), size=22), align="center"))
    first = True
    items = _for_export(text)
    while items and items[0][0] == "blank":
        items.pop(0)
    for it in items:
        pb = title_page and first
        k = it[0]
        if k == "blank":
            body.append(_para("", page_break_before=pb))
        elif k == "scene":
            body.append(_para(_run(it[1].strip(), bold=True), page_break_before=pb, keep_next=True))
        elif k == "action":
            body.append(_para(_run(it[1].strip()), page_break_before=pb))
        else:
            name, speech = it[2], it[3].strip()
            off = (PT["dlg"] if len(name) <= 3 else PT["dlg_long"]) * _TW
            runs = (_run(name, bold=True) if name else "") + _run("\t" + speech)
            body.append(_para(runs, ind_left=off, hanging=off, tab=off, page_break_before=pb))
        first = False
    _write_docx(path, "".join(body), font, page_numbers, title_pg=title_page)


def export_docx_prose(text, path, font, page_numbers=True):
    body, first = [], True
    for ln in text.split("\n"):
        if first and ln.strip():
            body.append(_para(_run(ln.strip(), bold=True, size=32)))
            body.append(_para(""))
            first = False
            continue
        body.append(_para(_run(ln) if ln.strip() else ""))
    _write_docx(path, "".join(body), font, page_numbers)
