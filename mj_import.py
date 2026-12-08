#!/usr/bin/env python3
"""기존 원고를 마이크로 저널 형식으로 가져온다.

  python3 mj_import.py 원고.docx                → 시나리오면 '시나리오', 아니면 '생각' 폴더로
  python3 mj_import.py 원고.docx --folder 소설   → 폴더를 정해서
  python3 mj_import.py 원고.docx --dry          → 저장하지 않고 결과만 보기

읽을 수 있는 것: .docx (워드) · .hwpx (한글 → '다른 이름으로 저장 → HWPX') · .txt · .md
굵게는 **…**로, 시나리오는 씬 헤딩 / 인물⇥대사 / 지문으로 나눠 준다.
"""
import argparse
import os
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mj_scenario as SC  # noqa: E402

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class Para:
    def __init__(self, text, ind=0, center=False, bold_all=False):
        self.text = text                       # 굵게는 ** 표시가 들어간 글
        self.plain = SC.strip_bold(text) if "**" in text else text
        self.ind = ind                         # 왼쪽 들여쓰기 (twip, 1cm ≈ 567)
        self.center = center
        self.bold_all = bold_all


# ---------- 읽기
def _is_on(el):
    if el is None:
        return False
    val = el.get(W + "val")
    return val not in ("0", "false", "off")


def _wrap_bold(pieces):
    """[(글, 굵게?)] → '보통 **굵게** 보통' (공백만 있는 굵게는 그냥 둔다)"""
    out, buf, cur = [], [], None
    for text, bold in pieces + [("", None)]:
        if bold != cur and buf:
            seg = "".join(buf)
            if cur and seg.strip():
                lead = seg[:len(seg) - len(seg.lstrip())]
                trail = seg[len(seg.rstrip()):]
                out.append(f"{lead}**{seg.strip()}**{trail}")
            else:
                out.append(seg)
            buf = []
        cur = bold
        if text:
            buf.append(text)
    return "".join(out)


def read_docx(path):
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    body = root.find(W + "body")
    paras = []
    for p in body.iter(W + "p"):
        ppr = p.find(W + "pPr")
        ind, center = 0, False
        if ppr is not None:
            i = ppr.find(W + "ind")
            if i is not None:
                ind = int(i.get(W + "left") or i.get(W + "start") or 0)
            jc = ppr.find(W + "jc")
            center = jc is not None and jc.get(W + "val") == "center"
        pieces = []
        for r in p.iter(W + "r"):
            rpr = r.find(W + "rPr")
            bold = rpr is not None and _is_on(rpr.find(W + "b"))
            for ch in r:
                if ch.tag == W + "t":
                    pieces.append((ch.text or "", bold))
                elif ch.tag == W + "tab":
                    pieces.append(("\t", bold))
                elif ch.tag in (W + "br", W + "cr"):
                    pieces.append(("\n", bold))
        text = _wrap_bold(pieces)
        plain = "".join(t for t, _ in pieces)
        bold_all = bool(plain.strip()) and all(b for t, b in pieces if t.strip())
        for k, line in enumerate(text.split("\n")):     # 줄바꿈(Shift+Enter)은 문단처럼
            paras.append(Para(line, ind, center, bold_all))
    return paras


def read_hwpx(path):
    """HWPX(한글 새 형식): 글자만 (굵게는 읽지 않는다)"""
    paras = []
    with zipfile.ZipFile(path) as z:
        sections = sorted(n for n in z.namelist() if re.match(r"Contents/section\d+\.xml$", n))
        for name in sections:
            root = ET.fromstring(z.read(name))
            for p in root.iter():
                if not p.tag.endswith("}p"):
                    continue
                buf = []
                for el in p.iter():
                    tag = el.tag.rsplit("}", 1)[-1]
                    if tag == "t":
                        buf.append(el.text or "")
                        for sub in el:
                            if sub.tag.endswith("}tab"):
                                buf.append("\t")
                            if sub.tail:
                                buf.append(sub.tail)
                text = "".join(buf)
                if p.find(".//{*}p") is None:              # 표 안의 문단이 겹쳐 나오지 않게
                    paras.append(Para(text))
    return paras


def read_text(path):
    return [Para(ln) for ln in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()]


def read_any(path):
    ext = Path(path).suffix.lower()
    if ext == ".docx":
        return read_docx(path)
    if ext == ".hwpx":
        return read_hwpx(path)
    if ext in (".txt", ".md", ".fountain"):
        return read_text(path)
    if ext == ".hwp":
        raise ValueError("옛 한글(.hwp)은 못 읽어. 한글에서 '다른 이름으로 저장 → HWPX' 또는 워드(.docx)로 저장해서 넣어줘.")
    raise ValueError(f"{ext} 파일은 아직 못 읽어 (docx · hwpx · txt · md)")


# ---------- 시나리오 알아보기
TIME = r"(낮|밤|아침|저녁|새벽|오전|오후|해질녘|해 질 녘|황혼|밤늦게|DAY|NIGHT|MORNING|EVENING|CONTINUOUS)"
HEAD_RES = [
    re.compile(r"^\s*[Ss]\s*#\s*(\d+)\s*[.)]?\s*(.*)$"),                      # S#1. 성당 / 낮
    re.compile(r"^\s*#\s*(\d+)\s*[.)]?\s*(.+)$"),                              # #1 성당 - 낮
    re.compile(r"^\s*(?:씬|신|장면|SCENE|Scene)\s*(\d+)\s*[.:)]?\s*(.*)$"),      # 씬 1 성당
    re.compile(r"^\s*(\d+)\s*[.)]\s*(.+?\b" + TIME + r".*)$"),                  # 1. 성당 앞 - 낮
    re.compile(r"^\s*()((?:INT|EXT|I/E)\.?\s.+)$"),                            # INT. HOUSE - DAY
]
NAME_COLON = re.compile(r"^\s*([^\s:：\t][^:：\t]{0,14}?)\s*[:：]\s*(\S.*)$")
PAREN = re.compile(r"^\s*\(.{1,30}\)\s*$")
# 콜론이 있어도 인물 이름이 아닌 것 (전환 · 자막 등)
NOT_NAME = re.compile(r"^\s*(cut\s*to|fade|dissolve|insert|montage|flash\s*back|super|title|time|"
                      r"인서트|몽타주|디졸브|컷|플래시백|자막|타이틀|장소|시간|때|곳|배경|참고|메모|주)\b", re.I)


def heading_of(text):
    for rx in HEAD_RES:
        m = rx.match(text)
        if m:
            num, rest = m.group(1), m.group(2).strip()
            return f"S#{num} {rest}".rstrip() if num else f"S# {rest}"
    return None


def looks_like_scenario(paras):
    heads = sum(1 for p in paras if heading_of(p.plain))
    talk = sum(1 for p in paras if "\t" in p.plain.strip() or NAME_COLON.match(p.plain))
    return heads >= 2 or (heads >= 1 and talk >= 5)


def is_name_line(p, nxt):
    t = p.plain.strip()
    if not t or len(t) > 12 or t.endswith((".", "?", "!", "…", ",", "다", "요")) or heading_of(t):
        return False
    t2 = re.sub(r"\((V\.?O\.?|O\.?S\.?|v\.?o\.?|o\.?s\.?|E|소리|목소리)\)", "", t).strip()
    if len(t2.split()) > 2:
        return False
    if nxt is None or not nxt.plain.strip():
        return False
    return p.center or p.bold_all or nxt.ind > p.ind or t2.isupper()


# ---------- 바꾸기
def convert_scenario(paras, fallback_title):
    paras = [p for p in paras]
    first = next((i for i, p in enumerate(paras) if heading_of(p.plain)), len(paras))
    front = [p.plain.strip() for p in paras[:first] if p.plain.strip()]
    title, author = "", ""
    is_date = lambda t: bool(re.match(r"^\d{4}\s*[.\-/년]", t))
    for t in front:
        m = re.match(r"^(?:작가|각본|글|극본|written by|by)\s*[:：]?\s*(.+)$", t, re.I)
        if m and not author:
            author = m.group(1).strip()
        elif not title and len(t) <= 40 and not is_date(t):
            title = re.sub(r"^제목\s*[:：]\s*", "", t)
        elif title and not author and len(t) <= 20 and not is_date(t):
            author = t           # 표지에서 제목 다음 짧은 줄은 보통 작가
    title = title or fallback_title
    out = [f"제목: {title}"] + ([f"작가: {author}"] if author else []) + [""]
    last = "blank"

    def emit(kind, line):
        nonlocal last
        if kind == "scene" and last != "blank":
            out.append("")       # 씬 헤딩 앞엔 빈 줄
        out.append(line)
        last = kind

    i = first
    while i < len(paras):
        p = paras[i]
        t = p.text.strip()
        plain = p.plain.strip()
        nxt = paras[i + 1] if i + 1 < len(paras) else None
        if not plain:
            if last != "blank":
                out.append("")
                last = "blank"
            i += 1
            continue
        h = heading_of(plain)
        if h:
            emit("scene", h)
            i += 1
            continue
        if "\t" in t.strip("\t") and not t.startswith("\t"):            # 이름⇥대사
            name, _, speech = t.partition("\t")
            emit("dialogue", f"{SC.strip_bold(name).strip()}\t{re.sub(r'\t+', ' ', speech.strip())}")
            i += 1
            continue
        if p.text.startswith("\t") and last == "dialogue":            # 대사 이어지는 줄 (앞 탭은 strip 전에 본다)
            out.append("\t" + t.strip())
            i += 1
            continue
        m = NAME_COLON.match(plain)
        if m and len(m.group(1)) <= 12 and not re.search(r"\d{1,2}:\d{2}", plain) and not NOT_NAME.match(plain):
            speech = t.split(":", 1)[1] if ":" in t else t.split("：", 1)[1]
            emit("dialogue", f"{m.group(1).strip()}\t{speech.strip()}")
            i += 1
            continue
        if is_name_line(p, nxt):                                        # 이름만 있는 줄 + 다음 줄이 대사
            name = plain
            j = i + 1
            speech = []
            while j < len(paras) and paras[j].plain.strip() and not heading_of(paras[j].plain) \
                    and (paras[j].ind >= nxt.ind or PAREN.match(paras[j].plain)) and not is_name_line(paras[j], paras[j + 1] if j + 1 < len(paras) else None):
                speech.append(paras[j].text.strip())
                j += 1
                if paras[j - 1].ind < p.ind:
                    break
            if speech:
                emit("dialogue", f"{name}\t{speech[0]}")
                for s in speech[1:]:
                    out.append("\t" + s)
                i = j
                continue
        emit("action", t)
        i += 1
    text = "\n".join(out).rstrip() + "\n"
    text = re.sub(r"\n{3,}", "\n\n", text)
    return SC.renumber_and_normalize(text, renumber=False, normalize=True), title


def convert_prose(paras, fallback_title):
    lines, blank = [], 0
    for p in paras:
        t = p.text.rstrip()
        if not t.strip():
            blank += 1
            if blank == 1 and lines:
                lines.append("")
            continue
        blank = 0
        lines.append(t.strip("\t "))
    title = next((SC.strip_bold(ln) for ln in lines if ln.strip()), fallback_title)
    return "\n".join(lines).rstrip() + "\n", title[:40]


def convert(path, force=None):
    """→ (글, 제목, 시나리오인가)"""
    paras = read_any(path)
    stem = Path(path).stem
    scen = looks_like_scenario(paras) if force is None else force
    if scen:
        text, title = convert_scenario(paras, stem)
    else:
        text, title = convert_prose(paras, stem)
    return text, title, scen


# ---------- 저장
def safe_name(s):
    s = re.sub(r'[\\/:*?"<>|\n\t]', " ", s).strip()
    return re.sub(r"\s+", " ", s)[:60] or datetime.now().strftime("%y%m%d")


def import_file(path, docs_dir, folder=None, force=None, dry=False):
    text, title, scen = convert(path, force)
    folder = folder or ("시나리오" if scen else "생각")
    dest = Path(docs_dir) / folder / f"{safe_name(title if scen else Path(path).stem)}.txt"
    n = 2
    while dest.exists():
        dest = dest.with_name(f"{safe_name(title if scen else Path(path).stem)} ({n}).txt")
        n += 1
    if not dry:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    return dest, text, scen


def summary(text, scen):
    if scen:
        lines = text.split("\n")
        kinds = [k[0] for k in SC.classify(lines)]
        return (f"씬 {kinds.count('scene')}개 · 대사 {kinds.count('dialogue')}줄 · 지문 {kinds.count('action')}줄"
                f" · 약 {SC.estimate_pages(text)}쪽")
    return f"{len(text):,}자"


def main():
    ap = argparse.ArgumentParser(description="원고를 마이크로 저널로 가져오기")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--folder", help="넣을 폴더 (기본: 시나리오면 '시나리오', 아니면 '생각')")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--scenario", action="store_true", help="시나리오로 읽기")
    g.add_argument("--prose", action="store_true", help="일반 글로 읽기")
    ap.add_argument("--dry", action="store_true", help="저장하지 않고 앞부분만 보여주기")
    a = ap.parse_args()
    home = Path(os.environ.get("MJ_HOME", Path.home() / "microjournal"))
    force = True if a.scenario else (False if a.prose else None)
    for f in a.files:
        try:
            dest, text, scen = import_file(f, home / "documents", a.folder, force, a.dry)
        except Exception as ex:  # noqa: BLE001
            print(f"✗ {f}: {ex}")
            continue
        kind = "시나리오" if scen else "일반 글"
        print(f"✓ {Path(f).name} → {dest.parent.name}/{dest.name}  ({kind} · {summary(text, scen)})")
        if a.dry:
            print("\n".join(text.split("\n")[:25]))
            print("…")


if __name__ == "__main__":
    main()
