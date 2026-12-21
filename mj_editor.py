#!/usr/bin/env python3
"""마이크로 저널 한글판 — 편집기 시제품 (일반 글 모드)

실행:
    python3 mj_editor.py              # 1280x400 창 (기기 화면 흉내)
    python3 mj_editor.py --fullscreen # 기기에서 전체화면
환경변수 MJ_HOME 으로 저장 위치를 바꿀 수 있다 (기본 ~/microjournal).
"""
import difflib
import json
import os
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
import sys
import time
_T0 = time.time()          # 켜지는 데 걸린 시간 재기 (startup.log)
import uuid
from datetime import datetime, date
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402
_T_IMPORT = time.time()

import mj_scenario as SC
import mj_typing as TY  # noqa: E402

APP_ID = "kr.microjournal.editor"
IS_MAC = sys.platform == "darwin"
HOME = Path(os.environ.get("MJ_HOME", Path.home() / "microjournal"))
DOCS = HOME / "documents"
TRASH = HOME / ".trash"
EXPORTS = HOME / "exports"
INBOX = HOME / "가져오기"          # 여기 넣은 docx·hwpx·txt를 설정 → 가져오기로 옮겨 온다
DOCX_MIRROR = HOME / ".docx_mirror"   # 드라이브 docx/ 폴더로 올라갈 워드 사본
DOCX_FORMAT = "2"   # 워드 만드는 방식을 고치면 올린다 → 드라이브 사본 전부 새로 만듦
HISTORY = HOME / ".history"
KEYMAPS = HOME / "keymaps"         # 키보드 배열(.vil) — 업데이트로 받아 온다
CONFIG_PATH = HOME / "config.json"
STATE_PATH = HOME / "state.json"

APP_DIR = Path(__file__).resolve().parent
OLD_DEFAULT_FONTS = {"KoPubWorldDotum, KoPubWorld돋움체, NanumGothic, Noto Sans CJK KR, sans-serif",
                     "'SM Senaru Std', NanumGothic, Apple SD Gothic Neo, Noto Sans CJK KR, sans-serif",
                     "'Limgul 13', NanumGothic, Apple SD Gothic Neo, Noto Sans CJK KR, sans-serif",
                     "'Limgul 13', '림굴13', NanumGothic, Apple SD Gothic Neo, Noto Sans CJK KR, sans-serif"}
# 픽셀 글꼴은 정해진 px의 배수에서 가장 선명하다
PIXEL_FONT_STEP = {"Limgul 12": 12, "림굴12": 12, "Limgul 13": 13, "림굴13": 13}



# 노브 키보드는 F13~F16을 보낸다. 리눅스(X, evdev 배열)는 이걸 XF86Tools·XF86Launch5~7로 바꿔서 들여보내므로
# 편집기 안에서는 다시 F13~F16으로 읽는다.
_KEY_ALIAS = {"XF86Tools": "F13", "XF86Launch5": "F14", "XF86Launch6": "F15", "XF86Launch7": "F16",
              "Tools": "F13", "Launch5": "F14", "Launch6": "F15", "Launch7": "F16"}   # GTK4는 XF86 없이 부른다


def key_name(keyval):
    n = Gdk.keyval_name(keyval) or ""
    return _KEY_ALIAS.get(n, n)

def register_bundled_fonts():
    """프로그램 폴더의 fonts/ 안 글꼴을 설치 없이 이 프로그램에서만 쓰게 등록한다."""
    font_dir = APP_DIR / "fonts"
    if not font_dir.is_dir():
        return
    import ctypes
    import ctypes.util
    if sys.platform == "darwin":
        # 맥: 이 프로그램만 쓰는 등록이 GTK(Pango)에 안 보이는 경우가 있어서,
        # 사용자 글꼴 폴더(~/Library/Fonts)에 없으면 복사해 둔다. 관리자 권한은 필요 없다.
        user_fonts = Path.home() / "Library" / "Fonts"
        try:
            user_fonts.mkdir(parents=True, exist_ok=True)
            for f in font_dir.iterdir():
                if f.suffix.lower() in (".otf", ".ttf", ".ttc") and not (user_fonts / f.name).exists():
                    shutil.copy2(f, user_fonts / f.name)
        except OSError:
            pass
        try:
            ct = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreText.framework/CoreText")
            cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
            cf.CFURLCreateFromFileSystemRepresentation.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool]
            ct.CTFontManagerRegisterFontsForURL.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
            for f in font_dir.iterdir():
                if f.suffix.lower() in (".otf", ".ttf", ".ttc"):
                    b = str(f).encode()
                    url = cf.CFURLCreateFromFileSystemRepresentation(None, b, len(b), False)
                    ct.CTFontManagerRegisterFontsForURL(url, 1, None)  # 1 = 이 프로세스에서만
        except OSError:
            pass
    else:
        lib = ctypes.util.find_library("fontconfig")
        if lib:
            fc = ctypes.cdll.LoadLibrary(lib)
            fc.FcConfigAppFontAddDir.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            fc.FcConfigAppFontAddDir(None, str(font_dir).encode())


AUTO_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{4}(\d{2})?(_\d+)?\.txt$")
HISTORY_INTERVAL = 5 * 60  # 같은 파일은 5분에 한 번만 이전 버전 보관

DEFAULT_CONFIG = {
    "theme": "amber",
    "themes": {
        "amber": {"name": "호박색", "fg": "#FFB000", "bg": "#0B0A08", "dim": "#8A6200", "caret": "#FFD27F", "sel": "#4A3800"},
        "green": {"name": "매트릭스 초록", "fg": "#39FF6A", "bg": "#040A05", "dim": "#1F7A3A", "caret": "#B6FFC8", "sel": "#0F3A1C"},
        "dos": {"name": "도스", "fg": "#E8E8E8", "bg": "#000000", "dim": "#8C8C8C", "caret": "#FFFFFF", "sel": "#3A3A3A"},
        "lumon": {"name": "루먼 청록", "fg": "#A8E6FF", "bg": "#06121A", "dim": "#3F7D94", "caret": "#E6FAFF", "sel": "#10303F"},
        "warm": {"name": "따뜻한 호박", "fg": "#D9A24E", "bg": "#15110B", "dim": "#7A5C2E", "caret": "#F0C88A", "sel": "#3A2C14"},
        "gruvbox": {"name": "그루브박스", "fg": "#EBDBB2", "bg": "#282828", "dim": "#928374", "caret": "#FABD2F", "sel": "#504945"},
        "ink": {"name": "먹색", "fg": "#C9C7BE", "bg": "#1C1C1C", "dim": "#77756E", "caret": "#EDEBE3", "sel": "#3A3A38"},
        "sepia": {"name": "세피아 종이", "fg": "#4A3F35", "bg": "#F1E7D3", "dim": "#9A8B76", "caret": "#2A2018", "sel": "#DDCDB0"},
        "pip": {"name": "핍보이 초록", "fg": "#41FF7A", "bg": "#04140A", "dim": "#1E8A47", "caret": "#C2FFD6", "sel": "#0B3A1D"},
        "chollian": {"name": "천리안", "fg": "#FFFFFF", "bg": "#1B1A4E", "dim": "#A3A6D9", "caret": "#FFFF55", "sel": "#363578"},
        "paper": {"name": "밝은 종이", "fg": "#2A2620", "bg": "#F3EFE6", "dim": "#8C8476", "caret": "#000000", "sel": "#D9D0BE"},
    },
    "font": "'Limgul 12', '림굴12', 'Limgul 13', NanumGothic, Apple SD Gothic Neo, Noto Sans CJK KR, sans-serif",
    "font_size": 24,
    "font_size_step": 12,   # 림굴12는 12px 단위 픽셀 글꼴이라 12의 배수에서 가장 선명함 (실제로는 글꼴에 맞춰 자동)
    "line_spacing": 10,
    "line_spacing_extra": 0.1,      # 줄 간격을 글자 크기의 이만큼 더 (0.1 = 줄 높이 +0.1)
    "keep_words": True,             # 단어 중간에서 줄을 바꾸지 않는다 (띄어쓰기에서만)
    "sc_block_gap": 18,             # 시나리오: 씬 헤딩·지문·대사가 바뀌는 줄 위에 더 띄우는 간격 (0이면 끔)
    "margin": 48,
    "folders": ["생각", "대사", "일기", "밑줄", "시나리오", "트리트먼트"],
    # 폴더마다 새 글 만드는 방식
    #   title : 제목을 먼저 묻는다. 비워두면 날짜(261119)가 이름
    #   lines : 제목·날짜 없이 한 줄짜리 메모. 폴더에 들어가면 내용이 목록으로 보인다
    #   (없음) : 첫 줄이 제목이 된다
    "folder_style": {"생각": "title", "밑줄": "title", "트리트먼트": "title", "대사": "lines", "일기": "date"},
    "autosave_ms": 1500,
    "history_keep": 30,
    "reading_chars_per_min": 500,
    "author": "",
    "typewriter": True,             # 쓰는 줄을 늘 화면 가운데에
    "focus_mode": False,            # 지금 문단만 밝게 (Ctrl+K)
    "daily_goal": 0,                # 하루 목표 글자 수 (0이면 없음)
    "sprint_min": 25,               # 스프린트 길이 (Ctrl+R)
    # 일기 연속 기록: 이 폴더에 하루 min_chars자 이상 쓰면 그날은 "쓴 날".
    # 빠진 날은 한 달에 rests_per_month번까지 '쉼표'로 메워 연속이 끊기지 않는다.
    "streak": {"folder": "일기", "min_chars": 30, "rests_per_month": 2},
    # 배터리 전압 센서 (18650 쉴드는 잔량을 못 알려줘서 INA219 모듈을 셀 쪽에 단다)
    "battery_sensor": {"type": "ina219", "bus": 1, "addr": 64},   # type "none"이면 안 읽음
    "battery_low_pct": 10,          # 이 밑으로 내려가면 경고
    "battery_off_pct": 3,           # 이 밑이면 저장하고 스스로 끈다
    "auto_sleep_min": 15,           # 이 시간(분) 동안 아무 키도 안 누르면 잠자기. 0이면 안 함
    "start_on_home": True,          # 켜면 첫 화면(메인)부터 (Esc/노브로 바로 이어쓰기)
    "lock_on_wake": True,           # 잠금 비밀번호가 있으면 잠자기에서 깰 때도 묻는다 (켤 때는 늘 묻는다)
    # AI 대화 (F12 / Ctrl+J). Ctrl+M으로 엔진을 돌려 가며 고른다 ("on": False인 건 건너뜀).
    # 키는 ~/.config/microjournal/<key> 파일에 (글 폴더 밖이라 백업에 안 올라간다).
    #  kind "openai":    OpenAI 형식 API (Groq, Gemini 무료 등급)
    #  kind "claude":    기기의 Claude Code CLI (Pro 로그인, 추가 비용 없음)
    #  kind "anthropic": Anthropic API (유료)
    "ai_engine": "groq",
    "ai_engines": [
        {"id": "groq", "name": "GPT-OSS 120B", "kind": "openai", "key": "groq_key",
         "url": "https://api.groq.com/openai/v1/chat/completions", "model": "openai/gpt-oss-120b",
         "extra": {"tools": [{"type": "browser_search"}], "tool_choice": "auto", "reasoning_effort": "low"}},
        {"id": "gemini", "name": "Gemini Flash", "kind": "openai", "key": "gemini_key",
         "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
         "model": "gemini-flash-latest"},
        {"id": "nvidia", "name": "DeepSeek V4 Flash", "kind": "openai", "key": "nvidia_key",
         "url": "https://integrate.api.nvidia.com/v1/chat/completions", "model": "deepseek-ai/deepseek-v4-flash"},
        {"id": "claude", "name": "Claude Opus 5.5", "kind": "claude", "model": "opus"},   # 기기에 Claude Code가 없으면 "on": False
        {"id": "claude-sonnet", "name": "Claude Sonnet 5.5", "kind": "claude", "model": "sonnet"},
        {"id": "claude-haiku", "name": "Claude Haiku 5.5", "kind": "claude", "model": "haiku"},
        {"id": "anthropic", "name": "Claude API", "kind": "anthropic", "key": "anthropic_key",
         "model": "claude-sonnet-5-5", "on": False},
    ],
    # 이 폴더의 글에서 F12 → 그 글에 연결된 AI 대화 (Claude(Pro)에서만, 글 전체를 같이 본다)
    "ai_doc_folders": ["시나리오", "트리트먼트"],
    "ai_cc_idle_min": 3,            # AI 화면에 둔 채로 이만큼 안 쓰면 끈다 (나가면 바로 끈다)
    "ai_cc_tools": "WebSearch,WebFetch",   # Claude Code에 허락하는 도구 (비우면 검색도 안 함)
    "ai_max_tokens": 1500,
    "ai_system": "",                # 비우면 기본 말투 (아래 AI_SYSTEM)
    # AI에게 알려 줄 나에 대한 정보 (모든 AI에 같이 간다)
    "ai_profile": "",              # 공개 저장소에 올라가므로 비워 둔다. 기기의 config.json에 저장된 소개글을 쓴다
    # 100만 토큰당 달러 (입력, 출력, 캐시 쓰기, 캐시 읽기) — 이번 달 쓴 돈 어림셈용
    "ai_prices": {"claude-opus-5-5": [4, 20, 5, 0.2], "claude-sonnet-5-5": [2, 10, 2.5, 0.1],
                  "claude-haiku-5-5": [0.1, 0.5, 0.125, 0.01]},
    "ai_krw_per_usd": 1400,
    "sleep_hold_ms": 800,           # 노브(F15)를 이만큼 누르고 떼면 잠자기
    "off_hold_ms": 3000,            # 이만큼 누르고 떼면 전원 끄기
    "scenario_folder": "시나리오",
    "scenario_renumber": True,      # 저장할 때 씬 번호 다시 매기기
    "scenario_normalize": True,     # 저장할 때 표기 통일
    "export_font": "auto",          # 내보내기 글꼴. auto = KoPub돋움 → 나눔고딕 → Apple SD 산돌고딕 → Noto 순
    "export_title_page": True,
    "export_page_numbers": True,
    "backup": {
        "enabled": True,
        "remote": "gdrive:microjournal",   # rclone 리모트:폴더 (gdrive_setup.sh가 만든다)
        "interval_min": 10,                # periodic일 때: 바뀐 게 있으면 최대 이 간격으로 올린다
        "periodic": False,                 # 끌 때만 올린다 (배터리·와이파이 아끼기). True면 쓰는 중에도 주기적으로
        "on_quit": True,                   # 끌 때 한 번 더 올리기 (최대 20초)
        "docx_copies": True,               # 드라이브 docx/ 폴더에 워드 사본도 올리기
        "pull_on_boot": True,              # 켤 때 다른 기기(블랙베리)에서 쓴 글 받아오기 (와이파이 잠깐 켬)
    },
}


# ---------------------------------------------------------------- 저장소
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(default, dict):
            merged = json.loads(json.dumps(default))
            merged.update(data)
            return merged
        return data
    except (OSError, ValueError):
        return json.loads(json.dumps(default))


def _fsync_dir(d):
    """이름 바꾸기(rename)까지 디스크에 확정 — 보드는 commit=600이라 안 하면 정전 시 최대 10분 전 글로 돌아감"""
    try:
        fd = os.open(str(d), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def write_atomic_bytes(path, data):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def safe_title(line, limit=30):
    line = re.sub(r'[\\/:*?"<>|\n\r\t]', " ", line).strip()
    line = re.sub(r"\s+", " ", line)
    return line[:limit].strip()


def unique_path(path):
    if not path.exists():
        return path
    stem, suf, n = path.stem, path.suffix, 2
    while True:
        cand = path.with_name(f"{stem}_{n}{suf}")
        if not cand.exists():
            return cand
        n += 1


_COUNT_CACHE = {}


def file_char_count(path):
    """메뉴용 글자 수. 파일이 안 바뀌었으면 다시 읽지 않는다."""
    try:
        st = path.stat()
    except OSError:
        return 0
    key = str(path)
    hit = _COUNT_CACHE.get(key)
    if hit and hit[0] == (st.st_mtime, st.st_size):
        return hit[1]
    n = count_chars(path.read_text(encoding="utf-8", errors="ignore"))[1]
    _COUNT_CACHE[key] = ((st.st_mtime, st.st_size), n)
    return n


_HEAD_CACHE = {}


def file_head(path, chars=420):
    """미리보기용 본문 앞부분. 앞 4KB만 읽고, 안 바뀐 파일은 다시 읽지 않는다."""
    try:
        st = path.stat()
    except OSError:
        return ""
    key = str(path)
    hit = _HEAD_CACHE.get(key)
    if hit and hit[0] == (st.st_mtime, st.st_size):
        return hit[1]
    with open(path, "rb") as f:
        raw = f.read(4096)
    text = raw.decode("utf-8", errors="ignore").replace("**", "")
    lines = [ln.replace("\t", "  ").rstrip() for ln in text.splitlines()]
    while lines and re.match(r"^(제목|작가|날짜|연락처|버전)\s*:", lines[0]):
        lines.pop(0)                       # 시나리오 머리말은 건너뛴다
    out, blank = [], False
    for ln in lines:
        if not ln.strip():
            if out and not blank:
                out.append("")
            blank = True
            continue
        out.append(ln)
        blank = False
    head = "\n".join(out[:9]).strip()
    head = head if len(head) <= chars else head[:chars - 1] + "…"
    _HEAD_CACHE[key] = ((st.st_mtime, st.st_size), head)
    return head


_PREVIEW_CACHE = {}


def file_preview(path, limit=46):
    """대사 목록용: 파일 내용 앞부분 한 줄."""
    try:
        st = path.stat()
    except OSError:
        return ""
    key = str(path)
    hit = _PREVIEW_CACHE.get(key)
    if hit and hit[0] == (st.st_mtime, st.st_size):
        return hit[1]
    text = path.read_text(encoding="utf-8", errors="ignore").replace("**", "")
    one = " / ".join(ln.strip() for ln in text.splitlines() if ln.strip())
    one = one if len(one) <= limit else one[:limit - 1] + "…"
    _PREVIEW_CACHE[key] = ((st.st_mtime, st.st_size), one)
    return one


def count_chars(text):
    # str.count는 C로 돌아서 정규식보다 수십 배 빠르다
    spaces = sum(text.count(ch) for ch in (" ", "\n", "\t", "\r", "\u3000", "\xa0"))
    return len(text), len(text) - spaces


# ---------------------------------------------------------------- 앱
class PromptLine(Gtk.TextView):
    """Gtk.Entry 흉내를 내는 한 줄 입력칸 (get_text / set_text / set_position)."""

    def __init__(self):
        super().__init__()
        self.set_wrap_mode(Gtk.WrapMode.NONE)
        self.set_accepts_tab(False)
        self.get_buffer().connect("insert-text", self._no_newline)

    @staticmethod
    def _no_newline(buf, it, text, _n):
        if "\n" in text:
            buf.stop_emission_by_name("insert-text")
            clean = text.replace("\n", " ").strip()
            if clean:
                GLib.idle_add(lambda: buf.insert_at_cursor(clean) and False)

    def get_text(self):
        b = self.get_buffer()
        return b.get_text(b.get_start_iter(), b.get_end_iter(), True)

    def set_text(self, text):
        self.get_buffer().set_text(text)

    def set_position(self, _pos=-1):
        b = self.get_buffer()
        b.place_cursor(b.get_end_iter())


class Editor(Gtk.ApplicationWindow):
    INFO_MODES = ["chars", "today", "stopwatch", "reading"]

    def __init__(self, app, fullscreen=False):
        super().__init__(application=app, title="마이크로 저널")
        self.cfg = load_json(CONFIG_PATH, DEFAULT_CONFIG)
        if self.cfg.get("font") in OLD_DEFAULT_FONTS:
            self.cfg["font"] = DEFAULT_CONFIG["font"]
            self.cfg["font_size"] = DEFAULT_CONFIG["font_size"]
            self.cfg["font_size_step"] = DEFAULT_CONFIG["font_size_step"]
            save_json(CONFIG_PATH, self.cfg)
        # AI 엔진 목록은 늘 코드의 기본값을 쓴다 (예전에 저장된 목록이 새 설정을 가리지 않게).
        # 켬/끔("on")만 저장된 걸 따른다. 직접 고친 목록을 쓰려면 config에 "ai_engines_custom": true
        if not self.cfg.get("ai_engines_custom"):
            saved = {e.get("id"): e for e in self.cfg.get("ai_engines") or []}
            fresh = []
            for e in DEFAULT_CONFIG["ai_engines"]:
                e = dict(e)
                if "on" in saved.get(e["id"], {}):
                    e["on"] = saved[e["id"]]["on"]
                elif e["id"].startswith("claude-") and "on" in saved.get("claude", {}):
                    e["on"] = saved["claude"]["on"]        # 새로 생긴 Claude 모델은 Claude 켬/끔을 따른다
                fresh.append(e)
            self.cfg["ai_engines"] = fresh
        if "YUKA" in (self.cfg.get("ai_profile") or ""):      # 잘못 넣었던 첫 소개글은 버린다
            self.cfg["ai_profile"] = ""
            save_json(CONFIG_PATH, self.cfg)
        if not CONFIG_PATH.exists():
            save_json(CONFIG_PATH, self.cfg)
        self.state = load_json(STATE_PATH, {"last_file": None, "cursors": {}, "today": {}, "info_mode": 0, "modes": {}, "locks": {}})
        for name in self.cfg["folders"]:
            (DOCS / name).mkdir(parents=True, exist_ok=True)

        self.current = None          # 현재 파일 Path
        self.dirty = False
        self.save_timer = None
        self.loading = False
        self.last_len = 0
        self.session_start = None    # 스톱워치: 첫 타이핑부터
        self.menu_mode = None        # 메뉴 종류
        self.menu_items = []
        self.prompt_cb = None
        self.pending_delete = None
        self.state.setdefault("modes", {})
        self.state.setdefault("locks", {})
        self.suggest = None          # 자동완성 (넣을 나머지 글자, 종류, 전체)
        self.sc_cache = {"names": {}, "places": {}, "times": {}}
        self.retag_timer = None
        self.stats = None            # (공백 포함, 공백 제외, 쪽수, 씬 수) — 쉴 때만 다시 센다
        self.stats_timer = None
        self.dirty_lines = None      # 다시 칠할 줄 범위 [시작, 끝]
        self.full_retag = True
        self._bat = (0, None)
        # 디스크 쓰기는 따로 도는 일꾼 하나가 순서대로 처리한다.
        # SD카드는 가끔 쓰기에 0.1~0.5초씩 멈추는데, 그동안에도 타이핑은 막히지 않게.
        self.io = ThreadPoolExecutor(max_workers=1)
        self.backup_running = False
        self.backup_dirty = False          # 마지막 백업 뒤로 저장된 게 있는가
        self.last_backup_try = 0
        self.quitting = False
        b = dict(DEFAULT_CONFIG["backup"])
        b.update(self.cfg.get("backup") or {})
        self.cfg["backup"] = b
        GLib.timeout_add_seconds(60, self._backup_tick)
        self._bisync_ver = None            # rclone이 양방향 동기화(bisync)를 되는 버전인가 (처음 쓸 때 확인)
        if not IS_MAC and b.get("enabled") and b.get("pull_on_boot", True):
            GLib.timeout_add_seconds(5, self._boot_pull)

        self._migrate_folder("소설", "트리트먼트")
        try:
            INBOX.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        # 새로 생긴 기본 테마를 예전 설정 파일에도 넣어 준다 (예전 쨍한 천리안 파랑은 진한 인디고로)
        old_ch = (self.cfg["themes"].get("chollian") or {}).get("bg", "").upper()
        if old_ch == "#0000A8":
            self.cfg["themes"]["chollian"] = dict(DEFAULT_CONFIG["themes"]["chollian"])
            save_json(CONFIG_PATH, self.cfg)
        for k, v in DEFAULT_CONFIG["themes"].items():
            if k not in self.cfg["themes"]:
                self.cfg["themes"][k] = dict(v)
                save_json(CONFIG_PATH, self.cfg)
        self.home_mode = "home"
        self.home_sel = 0
        self.home_entries = []
        self.menu_back = None
        self.sleeping = False
        self.sprint = None
        self.last_input = time.time()
        self.f15_down = None
        self._f15_rel_timer = None
        self.wifi = {"ssid": None, "checked": 0}
        # 맥에서 미리 볼 때는 실제 기기 화면 크기(7.84인치, 약 19×6cm)로 띄운다.
        self.ui_scale = (float(self.cfg.get("screen_scale") or 1.0) if fullscreen
                         else (1.0 if "--native" in sys.argv else self._device_scale()))
        sw, sh = (int(x) for x in os.environ.get("MJ_SIZE", "1280x400").split("x"))   # 다른 화면 크기 시안용
        self.set_default_size(round(sw * self.ui_scale), round(sh * self.ui_scale))
        self._build_ui()
        self._apply_style()
        self._install_keys()
        GLib.timeout_add_seconds(1, self._tick)
        if fullscreen:
            GLib.timeout_add(300, self._fit_to_window)

        self._migrate_date_names()
        last = self.state.get("last_file")
        if last and (DOCS / last).exists():
            self.open_file(DOCS / last)
        else:
            self.new_file(self.cfg["folders"][0])
        if self.cfg.get("start_on_home", True):
            if self.prompt_bar.get_reveal_child():
                self.close_prompt()
            self.show_home("home")
        if self.lock_enabled():
            self.show_lock("unlock")
        if fullscreen:
            self.fullscreen()
        if (fullscreen or "--boot" in sys.argv) and self.cfg.get("boot_screen", True):
            self.show_boot()
        GLib.timeout_add_seconds(5, self._splash_refresh)      # 다음 부팅용 그림 (테마가 바뀌었으면)

    # ---------- 부팅 화면: 켤 때 1초 남짓, 점검 목록이 한 줄씩 찍힌다 (아무 키나 누르면 건너뜀). 색은 테마를 따른다.
    def show_boot(self):
        S = self.S
        self._boot_next = self.stack.get_visible_child_name()
        box = getattr(self, "boot_box", None)
        if box is None:
            box = self.boot_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box.add_css_class("mj-home")
            box.add_css_class("mj-boot")
            box.set_focusable(True)
            ov = Gtk.Overlay()
            ov.set_child(box)
            sl = Gtk.DrawingArea()
            sl.set_can_target(False)
            sl.set_draw_func(self._draw_scanlines)
            ov.add_overlay(sl)
            self.stack.add_named(ov, "boot")
        while (c := box.get_first_child()) is not None:
            box.remove(c)
        # 켜자마자 뜬 그림(splash.raw)과 같은 자리: 가운데 로고 세 줄 + 진행 막대 + 그 아래 한 줄 점검
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        col.set_vexpand(True)
        col.set_valign(Gtk.Align.START)
        col.set_margin_top(S(66))
        col.set_spacing(S(2))
        for t in self.LOGO:
            lb = Gtk.Label(label=t)
            lb.add_css_class("mj-boot-logo")
            col.append(lb)
        bar = Gtk.Box()
        bar.add_css_class("mj-boot-bar")
        bar.set_halign(Gtk.Align.CENTER)
        bar.set_size_request(S(320), S(12))
        bar.set_margin_top(S(84))         # 아래에서 그림과 같은 높이로 맞춘다
        self._boot_fill = Gtk.Box()
        self._boot_fill.add_css_class("mj-pbar-fill")
        self._boot_fill.set_size_request(S(120), -1)
        bar.append(self._boot_fill)
        col.append(bar)
        self._boot_msg = Gtk.Label(label="")
        self._boot_msg.add_css_class("mj-pk")
        self._boot_msg.set_margin_top(S(10))
        col.append(self._boot_msg)
        box.append(col)
        self._boot_lines = self._boot_items()
        self._boot_total = len(self._boot_lines)
        self.status_box.set_visible(False)
        self._boot_hid_status = True
        self.stack.set_visible_child_name("boot")
        box.grab_focus()
        GLib.timeout_add(170, self._boot_step)

    def _boot_items(self):
        out = [("저장 공간 확인", "정상"), ("글꼴 불러오기", self.actual_font())]
        try:
            bat = self._battery()
        except Exception:                         # noqa: BLE001
            bat = None
        if bat is not None:
            out.append(("배터리", f"{bat}%"))
        try:
            folder = self._streak_cfg()["folder"]
            files = [f for f in self.files_in(folder) if f.stem != datetime.now().strftime("%y%m%d")]
            if files:
                out.append(("어제의 글", f"{files[0].stem} · {file_char_count(files[0]):,}자"))
            info = self._streak_info()
            out.append(("일기 연속", f"{info['cur']}일"))
        except Exception:                         # noqa: BLE001
            pass
        out.append(("집필을 시작합니다", None))
        return out

    def _boot_step(self):
        if self.stack.get_visible_child_name() != "boot":
            return False
        if not self._boot_lines:
            GLib.timeout_add(450, self._boot_finish)
            return False
        name, val = self._boot_lines.pop(0)
        done = self._boot_total - len(self._boot_lines)
        self._boot_fill.set_size_request(max(1, round(self.S(316) * done / self._boot_total)), -1)
        self._boot_msg.set_text(f"{name} · {val}" if val else name)
        return True

    def _boot_finish(self):
        if self.stack.get_visible_child_name() != "boot":
            return False
        self.status_box.set_visible(True)
        self._boot_hid_status = False
        nxt = getattr(self, "_boot_next", "home") or "home"
        self.stack.set_visible_child_name(nxt)
        self._focus_page() if nxt != "lock" else None
        self._update_status()
        return False

    # ---------- 켜자마자(편집기보다 먼저) 화면에 바로 찍을 그림: 테마 색으로 만들어 두고, 부팅 서비스가 /dev/fb0에 붓는다
    SPLASH_RAW = Path.home() / ".config" / "microjournal" / "splash.raw"
    LOGO = ("script,", "script,", "script.")

    def _splash_refresh(self):
        if IS_MAC:
            return False
        t = self._theme()
        key = json.dumps([t.get("bg"), t.get("fg"), t.get("dim"), t.get("hi"), self.LOGO, 4])
        meta = self.SPLASH_RAW.with_suffix(".key")
        try:
            if self.SPLASH_RAW.exists() and meta.read_text() == key:
                return False
        except OSError:
            pass
        try:
            fb = Path("/sys/class/graphics/fb0")
            w, h = [int(x) for x in (fb / "virtual_size").read_text().strip().split(",")]
            h = min(h, 400) if w == 1280 else h
            bpp = int((fb / "bits_per_pixel").read_text().strip())
            stride = int((fb / "stride").read_text().strip()) if (fb / "stride").exists() else w * bpp // 8
        except (OSError, ValueError):
            return False
        if bpp != 32:
            return False
        flip = Path("/etc/X11/xorg.conf.d/20-mj-rotate.conf").exists()
        data = self._splash_render(w, h, flip, t)
        if data is None:
            return False
        try:
            self.SPLASH_RAW.parent.mkdir(parents=True, exist_ok=True)
            rows = [data[y * w * 4:(y + 1) * w * 4] + b"\0" * (stride - w * 4) for y in range(h)]
            write_atomic_bytes(self.SPLASH_RAW, b"".join(rows))
            meta.write_text(key)
        except OSError:
            pass
        return False

    def _splash_render(self, w, h, flip, t):
        try:
            import cairo
            gi.require_version("PangoCairo", "1.0")
            from gi.repository import PangoCairo
        except (ImportError, ValueError):
            return None

        def rgb(hx):
            hx = hx.lstrip("#")
            return tuple(int(hx[i:i + 2], 16) / 255 for i in (0, 2, 4))
        bg, fg, dim, hi = rgb(t["bg"]), rgb(t["fg"]), rgb(t["dim"]), rgb(t.get("hi", t["fg"]))
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(surf)
        if flip:                                      # 화면이 거꾸로 달려 있으면 그림도 뒤집어서
            cr.translate(w, h)
            cr.rotate(3.14159265)
        cr.set_source_rgb(*bg)
        cr.paint()
        font = self.actual_font()

        fopt = cairo.FontOptions()
        fopt.set_antialias(cairo.ANTIALIAS_NONE)        # 픽셀 글꼴이 번지지 않게
        fopt.set_hint_style(cairo.HINT_STYLE_FULL)

        def text(s_, size, y, col, spacing=0):
            pctx = self.get_pango_context().get_font_map().create_context()   # 편집기와 같은 글꼴 목록 (넣어 둔 림굴 포함)
            PangoCairo.update_context(cr, pctx)
            PangoCairo.context_set_font_options(pctx, fopt)
            lay = Pango.Layout.new(pctx)
            desc = Pango.FontDescription()
            desc.set_family(font)                    # "Limgul 12"를 from_string으로 읽으면 12를 크기로 오해한다
            desc.set_absolute_size(size * Pango.SCALE)
            lay.set_font_description(desc)
            if spacing:
                al = Pango.AttrList()
                al.insert(Pango.attr_letter_spacing_new(spacing * Pango.SCALE))
                lay.set_attributes(al)
            lay.set_text(s_, -1)
            tw, th = lay.get_pixel_size()
            cr.set_source_rgb(*col)
            cr.move_to((w - tw) / 2 + spacing / 2, y)
            PangoCairo.show_layout(cr, lay)
        # 로고: script, / script, / script.  (세 줄, 가운데)
        for k, ln in enumerate(self.LOGO):
            text(ln, 36, 82 + k * 40, hi, 6)
        cr.set_source_rgb(*dim)
        cr.set_line_width(2)
        cr.rectangle(w / 2 - 160, 290, 320, 12)
        cr.stroke()
        cr.set_source_rgb(*hi)
        cr.rectangle(w / 2 - 158, 292, 120, 8)
        cr.fill()
        cr.set_source_rgba(0, 0, 0, 0.22)              # 주사선
        for y in range(2, h, 3):
            cr.rectangle(0, y, w, 1)
        cr.fill()
        surf.flush()
        return bytes(surf.get_data())

    DEVICE_MM = (190.0, 59.4)   # Wisecoco 7.84" 1280×400 화면의 실제 표시 영역 (mm)

    def _fit_to_window(self):
        """전체 화면에서 실제 창 크기를 재서, 기기 기준(1280×400)이 꽉 차게 배율을 맞춘다.
        해상도가 다르게 잡혀도(예: 2560×800) 글자가 쪼그라들거나 잘리지 않는다."""
        if self.cfg.get("screen_scale"):
            return False
        w, h = self.get_width(), self.get_height()
        if w < 200 or h < 100:
            return True                      # 아직 창 크기가 안 정해짐 → 조금 뒤 다시
        sc = min(w / 1280, h / 400)
        sc = max(0.5, int(sc * 2 + 1e-6) / 2)   # 0.5 단위로 내림: 절대 화면 밖으로 안 넘친다
        if abs(sc - self.ui_scale) > 0.01:
            self.ui_scale = sc
            self._apply_style()
            try:
                if hasattr(self, "home_box"):
                    self._render_home()          # 부팅 화면 뒤에 이미 그려 둔 첫 화면도 새 크기로
                if self.stack.get_visible_child_name() == "menu" and self.menu_mode:
                    self.show_menu(*self.menu_mode[:1], back=self.menu_back)
            except Exception:
                pass
        return False

    def _device_scale(self):
        """이 컴퓨터 화면에서 기기 화면과 같은 실제 크기가 되려면 기기 픽셀 1개를 몇 픽셀로 그려야 하나."""
        if self.cfg.get("preview_scale"):
            return float(self.cfg["preview_scale"])   # 직접 정한 값이 있으면 그걸로
        try:
            mon = Gdk.Display.get_default().get_monitors().get_item(0)
            geo = mon.get_geometry()
            px_per_mm = geo.width / mon.get_width_mm()
            if not 2.0 < px_per_mm < 12.0:
                raise ValueError
        except Exception:
            px_per_mm = 4.9    # 맥북 에어 기본 해상도 근처 값
        return round(self.DEVICE_MM[0] * px_per_mm / 1280, 3)

    def S(self, v):
        """기기 기준 픽셀 값을 지금 화면 크기로 바꾼다 (기기에서는 그대로)."""
        return max(1, round(v * self.ui_scale))

    # ---------- UI
    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.add_css_class("mj-root")
        self.set_child(root)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_vhomogeneous(False)      # 다른 화면(AI 등)의 높이 때문에 지금 화면이 밀려 잘리지 않게
        self.stack.set_hhomogeneous(False)
        root.append(self.stack)
        # 글 화면으로 돌아올 때마다 집중 모드를 다시 칠한다 (설정에서 켜고 돌아와도 바로 보이게)
        self.stack.connect("notify::visible-child-name",
                           lambda *_: GLib.idle_add(lambda: (self._apply_focus(), False)[1])
                           if hasattr(self, "tag_unfocus") else None)
        # 글 화면이 보일 때: 숨어 있는 동안 미뤄 둔 '꺾인 낱말 고치기'를 한다 (안 보이면 줄 배치를 알 수 없다)
        self.stack.connect("notify::visible-child-name",
                           lambda *_: GLib.timeout_add(150, self._keep_resume)
                           if getattr(self, "_keep_pending", False) else None)

        # 편집 화면
        self.view = Gtk.TextView()
        click = Gtk.GestureClick()
        click.connect("released", lambda *_a: GLib.idle_add(self._follow_bold))
        self.view.add_controller(click)
        self.view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.view.add_css_class("mj-text")
        self.buffer = self.view.get_buffer()
        self.buffer.set_enable_undo(True)
        self.tag_scene = self.buffer.create_tag("scene", weight=Pango.Weight.BOLD)
        self.tag_name = self.buffer.create_tag("name", weight=Pango.Weight.BOLD)
        self.tag_dialogue = self.buffer.create_tag("dialogue")
        self.tag_meta = self.buffer.create_tag("meta")
        self.tag_bold = self.buffer.create_tag("bold", weight=Pango.Weight.BOLD)
        self.tag_note = self.buffer.create_tag("note", style=Pango.Style.ITALIC)
        self.tag_spell = self.buffer.create_tag("spell", underline=Pango.Underline.ERROR)
        # 단어 안에서는 줄을 안 바꾼다 (한글은 원래 글자마다 바꿀 수 있어서 '잘살/든지'처럼 잘린다)
        self.tag_keep = self.buffer.create_tag("keepword")
        # GtkTextView(4.6~4.14)는 태그의 allow-breaks를 줄 배치에 반영하지 않는다 (직접 확인: 붙여도 똑같이 꺾임).
        # 효과는 없고 줄 배치만 열 배 넘게 무거워져 타자가 밀렸다 → 끈다.
        self._keep_ok = False
        if self._keep_ok:
            self.tag_keep.set_property("allow-breaks", False)
        self._keep_timer = None
        self.tag_gap = self.buffer.create_tag("gap")       # 시나리오: 종류가 바뀌는 줄 위 여백
        self.tag_unfocus = self.buffer.create_tag("unfocus")   # 마지막에 만들어야 색이 다른 태그를 이긴다
        self._view_idle = None
        self.bold_mode = False
        self.bold_undo = None
        self.buffer.connect("mark-set", self._on_mark_set)
        self.sc_busy = False
        self.buffer.connect("insert-text", self._before_insert_text)
        self.buffer.connect_after("delete-range", self._on_delete_range)
        self.buffer.connect_after("insert-text", self._on_insert_text)
        self.buffer.connect("changed", self._on_changed)
        # 맥 한글 입력기 버그 대응: 조합 중인 글자를 추적
        self.preedit = ""
        self.view.connect("preedit-changed", self._on_preedit)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(self.view)
        self.scroll = scroll
        self.stack.add_named(scroll, "editor")

        # 메뉴 화면
        menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        menu_box.add_css_class("mj-menu")
        self.menu_title = Gtk.Label(xalign=0)
        self.menu_title.add_css_class("mj-menu-title")
        menu_box.append(self.menu_title)
        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("mj-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.BROWSE)
        self.listbox.connect("row-activated", self._on_menu_activate)
        self.listbox.connect("row-selected", self._on_menu_select)
        mscroll = Gtk.ScrolledWindow()
        mscroll.set_vexpand(True)
        mscroll.set_hexpand(True)
        mscroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        mscroll.set_child(self.listbox)
        self.menu_scroll = mscroll
        body = Gtk.Box()
        body.set_vexpand(True)
        body.append(mscroll)
        # 폴더 목록 오른쪽 미리보기 (생각·일기·밑줄…)
        self.pv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.pv_box.add_css_class("mj-preview")
        self.pv_box.set_hexpand(True)
        pv_head = Gtk.Box()
        self.pv_title = Gtk.Label(xalign=0)
        self.pv_title.add_css_class("mj-pv-title")
        self.pv_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.pv_title.set_hexpand(True)
        self.pv_meta = Gtk.Label(xalign=1)
        self.pv_meta.add_css_class("mj-dim")
        pv_head.append(self.pv_title)
        pv_head.append(self.pv_meta)
        self.pv_body = Gtk.Label(xalign=0, yalign=0)
        self.pv_body.add_css_class("mj-pv-body")
        self.pv_body.set_wrap(True)
        self.pv_body.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.pv_body.set_lines(7)
        self.pv_body.set_ellipsize(Pango.EllipsizeMode.END)
        pv_clip = Gtk.ScrolledWindow()          # 길면 잘라서 보여준다 (아래 안내 줄을 밀어내지 않게)
        pv_clip.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.EXTERNAL)
        pv_clip.set_vexpand(True)
        pv_clip.set_propagate_natural_height(False)
        pv_clip.set_child(self.pv_body)
        self.pv_box.append(pv_head)
        self.pv_box.append(pv_clip)
        self.pv_box.set_visible(False)
        body.append(self.pv_box)
        menu_box.append(body)
        self.pv_timer = None
        self.menu_hint = Gtk.Label(xalign=0)
        self.menu_hint.add_css_class("mj-dim")
        menu_box.append(self.menu_hint)
        self.stack.add_named(menu_box, "menu")

        # 첫 화면 (Esc)
        self.home_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.home_box.add_css_class("mj-home")
        self.home_box.set_focusable(True)
        home_ov = Gtk.Overlay()
        home_ov.set_child(self.home_box)
        self.scanlines = Gtk.DrawingArea()          # 핍보이 같은 주사선 (클릭은 통과)
        self.scanlines.set_can_target(False)
        self.scanlines.set_can_focus(False)
        self.scanlines.set_draw_func(self._draw_scanlines)
        home_ov.add_overlay(self.scanlines)
        self.stack.add_named(home_ov, "home")

        # 단축키 도움말 (F1)
        self.help_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.help_box.add_css_class("mj-home")
        self.stack.add_named(self.help_box, "help")

        self._build_ai()
        self._build_lock()

        # 잠자기 화면 (기기에서는 화면 신호도 끈다)
        sleep_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        sleep_box.add_css_class("mj-sleep")
        sleep_box.set_vexpand(True)              # 잠잘 땐 아무것도 그리지 않는다 (까만 화면)
        self.stack.add_named(sleep_box, "sleep")

        # 입력 줄 (찾기, 이름 바꾸기, 새 폴더)
        self.prompt_bar = Gtk.Revealer()
        pbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        pbox.add_css_class("mj-prompt")
        self.prompt_label = Gtk.Label(xalign=0)
        self.prompt_label.add_css_class("mj-prompt-label")
        # 한 줄짜리 TextView. Gtk.Entry는 맥 한글 입력에서 글자가 사라지는 문제가 있어서
        # 본문과 같은 위젯을 써서 같은 보정을 받는다.
        self.prompt_entry = PromptLine()
        self.prompt_entry.set_hexpand(True)
        self.prompt_entry.add_css_class("mj-prompt-line")
        self.entry_preedit = ""
        self.prompt_entry.connect("preedit-changed", self._on_entry_preedit)
        pbox.append(self.prompt_label)
        pbox.append(self.prompt_entry)
        self.prompt_bar.set_child(pbox)
        root.append(self.prompt_bar)

        # 상태 줄
        # 핍보이식 칸 나눈 상태줄: [글 이름] [정보] [……빈 칸……] [배터리 %] [날짜 시간]
        status = Gtk.Box(spacing=6)
        status.add_css_class("mj-status")
        self.st_left = Gtk.Label(xalign=0)
        self.st_left.set_ellipsize(Pango.EllipsizeMode.END)
        self.st_left.set_max_width_chars(48)
        self.st_left.add_css_class("mj-seg")
        self.st_info = Gtk.Label()
        self.st_info.add_css_class("mj-seg")
        st_gap = Gtk.Label()
        st_gap.set_hexpand(True)
        st_gap.add_css_class("mj-seg")
        self.st_clock = Gtk.Label()
        self.st_clock.add_css_class("mj-seg")
        self.st_bat = Gtk.DrawingArea()          # 픽셀 배터리: 네 칸
        self.st_bat.set_valign(Gtk.Align.CENTER)
        self.st_bat.set_draw_func(self._draw_battery)
        self.st_bat_pct = Gtk.Label()
        self.st_bat_box = Gtk.Box(spacing=8)
        self.st_bat_box.add_css_class("mj-seg")
        self.st_bat_box.append(self.st_bat)
        self.st_bat_box.append(self.st_bat_pct)
        self.st_bat_box.set_visible(False)
        # 스프린트(포모도로) 칸: 남은 시간 막대 + 남은 시간 + 그동안 쓴 글자 (어느 화면에서나 보인다)
        self.st_sprint = Gtk.DrawingArea()
        self.st_sprint.set_valign(Gtk.Align.CENTER)
        self.st_sprint.set_draw_func(self._draw_sprint)
        self.st_sprint_lbl = Gtk.Label()
        self.st_sprint_box = Gtk.Box(spacing=8)
        self.st_sprint_box.add_css_class("mj-seg")
        self.st_sprint_box.append(self.st_sprint)
        self.st_sprint_box.append(self.st_sprint_lbl)
        self.st_sprint_box.set_visible(False)
        self.st_keys = Gtk.Box(spacing=6)            # 첫 화면·설정·도움말의 키 안내 칸
        self.st_keys.set_visible(False)
        self.st_keys_right = Gtk.Box(spacing=6)
        self.st_keys_right.set_visible(False)
        for w in (self.st_keys, self.st_left, self.st_info, st_gap, self.st_keys_right, self.st_sprint_box,
                  self.st_bat_box, self.st_clock):
            status.append(w)
        root.append(status)
        self.status_box = status

    BG_STEPS = [-0.6, -0.3, 0.0, 0.05, 0.1, 0.16]       # 배경 밝기: 어둡게2 · 어둡게1 · 기본 · 밝게1~3

    @staticmethod
    def _mix(a, b, k):
        a, b = a.lstrip("#"), b.lstrip("#")
        return "#%02X%02X%02X" % tuple(round(int(a[i:i + 2], 16) * (1 - k) + int(b[i:i + 2], 16) * k) for i in (0, 2, 4))

    def _theme(self):
        """지금 테마 색.
        글자 밝기(color_level): 글자색을 이만큼 어둡게 (화면이 밝아서 눈부실 때).
        배경 밝기(bg_level): 어두운 테마는 검정 ↔ 글자색 쪽으로, 밝은 종이 테마는 글자색 ↔ 흰색 쪽으로."""
        base = self.cfg["themes"].get(self.cfg["theme"]) or list(self.cfg["themes"].values())[0]
        light = base.get("bg", "#000000").lower() > "#888888"
        out = dict(base)
        bl = float(self.cfg.get("bg_level", 0.0))
        if bl:
            if light:
                tgt = "#FFFFFF" if bl > 0 else base["fg"]
            else:
                tgt = base["fg"] if bl > 0 else "#000000"
            k = abs(bl) * (0.5 if light and bl < 0 else 1.0)
            out["bg"] = self._mix(base["bg"], tgt, k)
            if "sel" in base:
                out["sel"] = self._mix(base["sel"], tgt, k)
        k = float(self.cfg.get("color_level", 0.62))     # 이 화면은 보통 모니터보다 밝아서 기본을 낮게
        if k >= 0.999 or light:                           # 밝은 종이 테마는 글자색을 안 건드린다
            out["hi"] = base.get("hi", base["fg"])
            return out

        def dim(h, kk):
            h = h.lstrip("#")
            r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
            return "#%02X%02X%02X" % (round(r * kk), round(g * kk), round(b * kk))
        for key in ("fg", "dim", "caret"):
            if key in out:
                out[key] = dim(base[key], k)
        if "sel" in out and not bl:
            out["sel"] = dim(base["sel"], k)
        # 세 단계: hi(고른 것·제목) > fg(본문) > dim(보조). hi는 본문보다 한 단계 밝게.
        out["hi"] = dim(base["fg"], min(1.0, k + 0.2))
        return out

    def _bg_label(self):
        v = float(self.cfg.get("bg_level", 0.0))
        i = min(range(len(self.BG_STEPS)), key=lambda j: abs(self.BG_STEPS[j] - v))
        return ["어둡게 2", "어둡게 1", "기본", "밝게 1", "밝게 2", "밝게 3"][i]

    def _px(self, size):
        """픽셀 글꼴이면 가장 선명한 크기(글꼴 단위의 배수)로 맞춘다. 작은 글씨도 2배 밑으로는 안 내린다."""
        st = getattr(self, "_px_step", None)
        if not st:
            return size
        return max(2, round(size / st)) * st

    def _apply_style(self):
        c = self.cfg
        try:
            self._px_step = PIXEL_FONT_STEP.get(self.actual_font())
        except Exception:
            self._px_step = None
        S = self.S
        t = self._theme()
        m = S(c["margin"])
        fs = S(c["font_size"])
        small = S(self._px(max(12, c["font_size"] - 6)))
        self.view.set_left_margin(m)
        self.view.set_right_margin(m)
        self.view.set_top_margin(S(20))
        self.view.set_bottom_margin(S(40))
        gap = S(c["line_spacing"]) + round(S(c["font_size"]) * c.get("line_spacing_extra", 0.1))
        self.view.set_pixels_inside_wrap(gap)
        self.view.set_pixels_below_lines(gap)
        # AI 대화도 같은 비율로 (글자가 작으니 그 크기에 맞춰서)
        ai_fs = S(max(16, c["font_size"] - 4))
        ai_gap = round(S(c["line_spacing"]) * ai_fs / max(1, S(c["font_size"]))) + round(ai_fs * c.get("line_spacing_extra", 0.1))
        for v in (self.ai_view, self.ai_input):
            v.set_pixels_inside_wrap(ai_gap)
            v.set_pixels_below_lines(ai_gap)
        css = f"""
        .mj-root, .mj-root * {{ font-family: {c['font']}; }}
        .mj-root {{ background: {t['bg']}; color: {t['fg']}; }}
        .mj-text, .mj-text text {{ background: {t['bg']}; color: {t['fg']};
            font-size: {fs}px; caret-color: {t['caret']}; }}
        .mj-text text selection {{ background: {t['sel']}; color: {t['fg']}; }}
        scrollbar {{ opacity: 0; }}
        .mj-status {{ padding: {S(4)}px {m}px {S(8)}px {m}px; color: {t['fg']}; font-size: {small}px;
            background: {t['bg']}; }}
        .mj-status .mj-seg, .mj-status .mj-seg label {{ font-size: {small}px; color: {t['fg']}; }}
        .mj-menu {{ padding: {S(16)}px {m}px {S(8)}px {m}px; background: {t['bg']}; }}
        .mj-menu-title {{ color: {t['fg']}; font-size: {fs}px; font-weight: bold; margin-bottom: {S(8)}px; }}
        .mj-list, .mj-list row {{ background: {t['bg']}; color: {t['fg']}; font-size: {S(self._px(c['font_size'] - 2))}px; }}
        .mj-list row {{ padding: {S(2)}px {S(8)}px; min-height: 0; }}
        .mj-list row:selected {{ background: {t['fg']}; color: {t['bg']}; }}
        .mj-dim {{ color: {t['dim']}; font-size: {small}px; }}
        .mj-prompt {{ padding: {S(14)}px {m}px {S(18)}px {m}px; background: {t['bg']}; color: {t['fg']}; border-top: 2px solid {t['fg']}; }}
        .mj-prompt-label {{ color: {t['fg']}; font-size: {fs}px; font-weight: bold; }}
        .mj-prompt-line, .mj-prompt-line text {{ background: {t['bg']}; color: {t['fg']}; font-size: {fs}px;
            caret-color: {t['caret']}; }}
        .mj-prompt-line {{ border: 2px solid {t['fg']}; padding: {S(6)}px {S(10)}px; }}
        .mj-home {{ padding: {S(16)}px {m}px {S(8)}px {m}px; background: {t['bg']}; }}
        .mj-bar {{ border: 2px solid {t['fg']}; padding: {S(12)}px {S(20)}px; font-size: {fs}px; }}
        .mj-bar.sel {{ background: {t['fg']}; color: {t['bg']}; }}
        .mj-bar.sel label {{ color: {t['bg']}; }}
        .mj-tile {{ border: 2px solid {t['dim']}; padding: {S(14)}px {S(14)}px; }}
        .mj-tile.sel {{ background: {t['fg']}; border-color: {t['fg']}; }}
        .mj-tile.sel label {{ color: {t['bg']}; }}
        .mj-tile-name {{ font-size: {fs}px; font-weight: bold; }}
        .mj-tile-sub {{ font-size: {S(self._px(18))}px; color: {t['dim']}; }}
        .mj-home-title {{ font-size: {fs}px; font-weight: bold; }}
        .mj-boot-logo {{ font-size: {S(self._px(36))}px; color: {t['hi']}; letter-spacing: {S(6)}px; }}
        .mj-boot-bar {{ border: 2px solid {t['dim']}; padding: 2px; }}
        {'' if not c.get('pip_glow') else '.mj-pip label { text-shadow: 0 0 %dpx alpha(%s, %s); }' % (S(6), t['fg'], c.get('pip_glow'))}
        .mj-pip .sel label, .mj-pip label.mj-chip.on {{ text-shadow: none; }}
        .mj-tabbar {{ min-height: {S(38)}px; margin-bottom: {S(12)}px; }}
        .mj-tab.cur {{ color: {t['fg']}; }}
        .mj-tab {{ padding: {S(4)}px {S(14)}px {S(6)}px {S(14)}px; border-bottom: 2px solid {t['fg']};
            color: {t['dim']}; font-size: {S(self._px(c['font_size']))}px; }}
        .mj-tab.on {{ color: {t['hi']}; border: 2px solid {t['hi']}; border-bottom-color: transparent; }}
        .mj-tabline {{ border-bottom: 2px solid {t['fg']}; }}
        .mj-brand {{ font-size: {S(self._px(18))}px; letter-spacing: {S(2)}px; color: {t['fg']}; padding-bottom: {S(8)}px; }}
        .mj-prow {{ padding: {S(2)}px {S(12)}px; min-height: {S(28)}px; font-size: {S(self._px(c['font_size']))}px; }}
        .mj-prow.sel {{ background: {t['hi']}; }}
        .mj-prow.sel label {{ color: {t['bg']}; }}
        .mj-arrow {{ font-size: {S(self._px(18))}px; color: {t['hi']}; min-width: {S(26)}px; }}
        .mj-pk {{ font-size: {S(self._px(18))}px; color: {t['dim']}; }}
        .mj-pbig {{ font-size: {S(self._px(c['font_size'] + 12))}px; color: {t['hi']}; }}
        .mj-pkv {{ font-size: {S(self._px(20))}px; padding: {S(2)}px 0; border-bottom: 1px solid alpha({t['fg']}, 0.25); }}
        .mj-pkv .k {{ color: {t['dim']}; }}
        .mj-pdesc {{ font-size: {S(self._px(20))}px; }}
        .mj-pbar {{ min-height: {S(10)}px; background: alpha({t['fg']}, 0.16); }}
        .mj-pbar-fill {{ min-height: {S(10)}px; background: {t['hi']}; }}
        .mj-seg {{ background: alpha({t['fg']}, 0.16); padding: {S(2)}px {S(14)}px; font-size: {S(self._px(20))}px; min-height: {S(28)}px; }}
        .mj-chip {{ border: 1px solid alpha({t['fg']}, 0.5); padding: {S(2)}px {S(10)}px; font-size: {S(self._px(20))}px; }}
        .mj-chip.on {{ background: {t['fg']}; }}
        label.mj-chip.on {{ color: {t['bg']}; }}
        .mj-sleep {{ background: #000000; }}
        .mj-preview {{ border-left: 1px solid {t['dim']}; padding: 0 0 0 {S(28)}px; margin-left: {S(20)}px; }}
        .mj-pv-title {{ font-size: {S(self._px(c['font_size'] - 2))}px; font-weight: bold; }}
        .mj-pv-body {{ font-size: {S(self._px(c['font_size'] - 5))}px; margin-top: {S(8)}px; }}
        .mj-help-row {{ font-size: {S(self._px(c['font_size'] - 8))}px; padding: {S(1)}px 0; }}
        .mj-srow {{ padding: {S(5)}px {S(10)}px; font-size: {S(self._px(c['font_size'] - 4))}px; }}
        .mj-srow.sel {{ background: {t['fg']}; }}
        .mj-srow.sel label {{ color: {t['bg']}; }}
        .mj-home-row {{ font-size: {S(self._px(20))}px; color: {t['dim']}; }}
        .mj-streak {{ font-size: {S(self._px(24))}px; font-weight: bold; color: {t['fg']}; }}
        .mj-ai {{ padding: {S(10)}px {m}px {S(4)}px {m}px; background: {t['bg']}; }}
        .mj-ai-root {{ background: {t['bg']}; }}
        .mj-ai-side {{ background: {t['bg']}; padding: {S(14)}px {S(12)}px {S(8)}px {m}px;
            border-right: 2px solid {t['fg']}; }}
        .mj-ai-side-head {{ padding: 0 {S(8)}px {S(8)}px {S(8)}px; color: {t['dim']}; }}
        .mj-ai-side list {{ background: transparent; }}
        .mj-ai-side row {{ padding: {S(2)}px {S(8)}px; border-radius: 0; color: {t['fg']}; background: transparent; }}
        .mj-ai-side row:selected {{ background: alpha({t['fg']}, 0.16); color: {t['fg']}; }}
        .mj-ai-side.active row:selected {{ background: {t['hi']}; color: {t['bg']}; }}
        .mj-ai-side.active row:selected label {{ color: {t['bg']}; }}
        .mj-ai-side row .mj-ai-when {{ font-size: {S(self._px(13))}px; opacity: 0.6; }}
        .mj-ai-side row label {{ font-size: {S(self._px(max(14, c['font_size'] - 8)))}px; }}
        .mj-ai-log, .mj-ai-log text {{ background: {t['bg']}; color: {t['fg']}; font-size: {S(self._px(max(16, c['font_size'] - 4)))}px; }}
        .mj-ai-input, .mj-ai-input text {{ background: {t['bg']}; color: {t['fg']}; caret-color: {t['caret']};
            font-size: {S(self._px(max(16, c['font_size'] - 4)))}px; }}
        .mj-ai-input {{ padding: {S(6)}px {S(10)}px; margin-top: {S(6)}px; border-radius: 0;
            border: 2px solid {t['fg']}; }}
        .mj-ty {{ padding: {S(10)}px {m}px {S(4)}px {m}px; background: {t['bg']}; }}
        .mj-ty-target {{ font-size: {S(self._px(c['font_size'] + 2))}px; color: {t['fg']}; padding: {S(4)}px 0; }}
        .mj-ty-input, .mj-ty-input text {{ background: {t['bg']}; color: {t['fg']}; caret-color: {t['caret']};
            font-size: {S(self._px(c['font_size'] + 2))}px; }}
        .mj-ty-input {{ border-bottom: 2px solid {t['fg']}; padding: {S(2)}px 0 {S(6)}px 0; margin-bottom: {S(10)}px; }}
        .mj-ty-after {{ color: {t['dim']}; font-size: {S(self._px(c['font_size'] - 2))}px; }}
        .mj-ty-key {{ border: 1px solid alpha({t['fg']}, 0.35); color: {t['dim']}; font-size: {S(self._px(15))}px;
            padding: {S(2)}px 0; min-height: {S(30)}px; }}
        .mj-ty-key.next {{ background: {t['hi']}; color: {t['bg']}; border-color: {t['hi']}; }}
        .mj-ty-key.shift {{ background: alpha({t['hi']}, 0.45); color: {t['bg']}; }}
        .mj-ty-key.weak {{ border-color: {t['fg']}; color: {t['fg']}; }}
        """
        self._style_tags(t)
        if getattr(self, "current", None) is not None and hasattr(self, "tag_keep"):
            GLib.idle_add(lambda: self._keep_words_all() and False)    # 글자 크기가 바뀌면 꺾이는 자리도 바뀐다
        if hasattr(self, "_view_idle"):
            self._schedule_view()
        if not hasattr(self, "css"):
            self.css = Gtk.CssProvider()
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), self.css, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        try:
            self.css.load_from_string(css)   # GTK 4.12+
        except AttributeError:
            try:
                self.css.load_from_data(css, -1)          # GTK 4.10~4.11
            except TypeError:
                self.css.load_from_data(css.encode())     # GTK 4.6 (우분투 22.04)

    # ---------- 키
    def _install_keys(self):
        ctl = Gtk.EventControllerKey()
        ctl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        ctl.connect("key-pressed", self._on_key)
        ctl.connect("key-released", self._on_key_release)
        self.add_controller(ctl)

    def _f15_hold_check(self, stamp, stage):
        """아직 누르고 있으면 단계를 올리고 안내만 한다. 실제 동작은 손을 뗄 때."""
        if self.f15_down == stamp:
            self._f15_stage = stage
            if stage == 1:
                self.flash("떼면 잠자기 · 계속 누르면 전원 끄기", 3)
            else:
                self.flash("떼면 전원이 꺼져", 30)
        return False

    def _on_key_release(self, _ctl, keyval, _code, _mods):
        if key_name(keyval) != "F15" or self.f15_down is None:
            return
        if self._f15_rel_timer:
            GLib.source_remove(self._f15_rel_timer)
        self._f15_rel_timer = GLib.timeout_add(90, self._f15_release_final)

    def _f15_release_final(self):
        self._f15_rel_timer = None
        down, self.f15_down = self.f15_down, None
        stage, self._f15_stage = getattr(self, "_f15_stage", 0), 0
        if down is not None and down != "slept" and stage == 2:
            self.power_off()
        elif down is not None and down != "slept" and stage == 1:
            self.flash("", 0)
            self.sleep_device()
        elif down is not None and down != "slept":
            self._knob_press = True
            try:
                self._on_key(None, Gdk.KEY_Escape, 0, 0)   # 짧게 누름 = Esc와 같다
            finally:
                self._knob_press = False
        return False

    # ---------- 잠금 화면 (켤 때 · 잠자기에서 깰 때 비밀번호)
    # 비밀번호는 소금+PBKDF2 해시로만 ~/.config/microjournal/lock 에 둔다 (글 폴더 밖).
    # 잊어버리면: SSH로 들어가서 rm ~/.config/microjournal/lock
    # 한글 자판 상태에서 쳐도 같은 비밀번호가 되게 자모는 영문 자리로 바꾸고, 영문은 소문자로 맞춘다.
    LOCK_PATH = Path.home() / ".config" / "microjournal" / "lock"
    LOCK_ITER = 120000

    def _build_lock(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=self.S(14))
        box.add_css_class("mj-home")
        box.set_valign(Gtk.Align.CENTER)
        box.set_vexpand(True)
        box.set_focusable(True)
        self.lock_title = Gtk.Label()
        self.lock_title.add_css_class("mj-home-title")
        self.lock_dots = Gtk.Label()
        self.lock_dots.add_css_class("mj-streak")
        self.lock_msg = Gtk.Label()
        self.lock_msg.add_css_class("mj-dim")
        for w in (self.lock_title, self.lock_dots, self.lock_msg):
            box.append(w)
        self.lock_box = box
        self.stack.add_named(box, "lock")
        self.lock_buf = ""
        self.lock_mode = None
        self.lock_after = "editor"
        self.lock_fails = 0
        self.lock_until = 0

    def lock_enabled(self):
        return self.LOCK_PATH.exists()

    def _lock_hash(self, pw, salt):
        import hashlib
        return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, self.LOCK_ITER).hex()

    def _lock_check(self, pw):
        try:
            d = json.loads(self.LOCK_PATH.read_text())
            import hmac
            return hmac.compare_digest(self._lock_hash(pw, bytes.fromhex(d["salt"])), d["hash"])
        except (OSError, ValueError, KeyError):
            return True                 # 잠금 파일이 깨졌으면 잠그지 않는다 (기기를 못 쓰게 되는 것보다 낫다)

    def _lock_save(self, pw):
        salt = os.urandom(16)
        self.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.LOCK_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"salt": salt.hex(), "hash": self._lock_hash(pw, salt)}))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.LOCK_PATH)

    def show_lock(self, mode="unlock", after=None):
        page = self.stack.get_visible_child_name()
        if mode == "unlock":
            if page == "lock" and self.lock_mode == "unlock":
                return
            self.lock_after = after or (page if page not in ("lock", "sleep", "help") else "editor")
        if self.prompt_bar.get_reveal_child():
            self.close_prompt()
        self.lock_mode = mode
        self.lock_buf = ""
        self._lock_render()
        self.stack.set_visible_child_name("lock")
        self.status_box.set_visible(False)     # 파일 이름도 안 보이게
        self.lock_box.grab_focus()

    def _lock_render(self, msg=""):
        title = {"unlock": "비밀번호", "set1": "새 비밀번호", "set2": "한 번 더"}.get(self.lock_mode, "")
        self.lock_title.set_text(title)
        self.lock_dots.set_text("●" * len(self.lock_buf) if self.lock_buf else "·")
        if not msg:
            msg = {"unlock": "치고 Enter", "set1": "치고 Enter · 비우고 Enter = 잠금 끄기 · Esc 취소",
                   "set2": "같은 걸 한 번 더 · Esc 취소"}.get(self.lock_mode, "")
        self.lock_msg.set_text(msg)

    def _lock_char(self, name, keyval):
        if name.startswith("Hangul"):
            return self.HANGUL_LATIN.get(name)
        u = Gdk.keyval_to_unicode(keyval)
        ch = chr(u) if u else ""
        return ch.lower() if ch and ch.isprintable() and ch != " " else None

    def _lock_key(self, name, keyval):
        mode = self.lock_mode
        if name in ("Return", "KP_Enter"):
            pw, self.lock_buf = self.lock_buf, ""
            if mode == "unlock":
                if time.time() < self.lock_until:
                    self._lock_render(f"{int(self.lock_until - time.time()) + 1}초 뒤에 다시")
                elif self._lock_check(pw):
                    self.lock_fails = 0
                    self._lock_leave()
                else:
                    self.lock_fails += 1
                    if self.lock_fails >= 5:
                        self.lock_until = time.time() + 30
                        self.lock_fails = 0
                        self._lock_render("다섯 번 틀렸어 · 30초 뒤에 다시")
                    else:
                        self._lock_render("틀렸어")
            elif mode == "set1":
                if not pw:
                    try:
                        self.LOCK_PATH.unlink()
                    except OSError:
                        pass
                    self.flash("잠금을 껐어", 2)
                    self._lock_leave(settings=True)
                else:
                    self._lock_pending = pw
                    self.lock_mode = "set2"
                    self._lock_render()
            elif mode == "set2":
                if pw == getattr(self, "_lock_pending", None):
                    self._lock_save(pw)
                    self.flash("잠금을 켰어 · 켤 때와 깰 때 물어봐", 3)
                    self._lock_leave(settings=True)
                else:
                    self.lock_mode = "set1"
                    self._lock_render("서로 달라 · 처음부터")
                self._lock_pending = None
            return True
        if name == "BackSpace":
            self.lock_buf = self.lock_buf[:-1]
        elif name == "Escape":
            if mode in ("set1", "set2"):
                self._lock_leave(settings=True)
                return True
            self.lock_buf = ""
        else:
            ch = self._lock_char(name, keyval)
            if ch and len(self.lock_buf) < 64:
                self.lock_buf += ch
        self._lock_render(self.lock_msg.get_text() if mode == "unlock" and self.lock_buf else "")
        return True

    def _lock_leave(self, settings=False):
        self.lock_mode = None
        self.status_box.set_visible(True)
        if settings:
            self.show_home("settings")
            return
        back = self.lock_after if self.lock_after in ("editor", "home", "menu", "ai") else "editor"
        self.stack.set_visible_child_name(back)
        if back == "home":
            self._render_home()
            self.home_box.grab_focus()
        elif back == "menu":
            self.listbox.grab_focus()
        elif back == "ai":
            self.ai_input.grab_focus()
        else:
            self.view.grab_focus()

    # ---------- AI 대화 (Anthropic API, F12 / Ctrl+J로 어디서든 오간다)
    AI_DIR = DOCS / "AI"
    AI_KEY_DIR = Path.home() / ".config" / "microjournal"
    AI_URL = "https://api.anthropic.com/v1/messages"
    AI_SYSTEM = ("너는 작은 글쓰기 기계(마이크로 저널) 안에 있는 대화 상대야. 한국어로 친구처럼 편하게 반말로, 솔직하게 말해. "
                 "답은 짧게: 보통 1~3문장, 묻는 것만 답하고 서론·맺음말·요약·되묻기는 하지 마. "
                 "길게 해 달라고 할 때만 길게. 마크다운 기호(#, **, 표)는 쓰지 말고 평문으로, 목록이 꼭 필요하면 '- '만 써. "
                 "사실을 확인할 수 없으면 모른다고 짧게 말해. "
                 "이 기기에는 브라우저가 없어서 링크를 열 수 없으니, 검색했더라도 출처·URL·링크·참고 목록은 절대 붙이지 말고 내용만 말해.")

    MEMORY_RULE = ("\n\n[기억 노트] 대화방이 바뀌어도 이어서 알아야 할 새 사실(정한 것, 작업 진행 상황, 취향, 사람·작품 정보)이 "
                   "나오면 답 맨 끝에 한 줄로 [기억: 짧은 문장] 을 붙여. 이미 아래 기억에 있거나 그때만 쓸 잡담이면 붙이지 마. "
                   "사용자가 무언가를 잊으라고 하면 [잊기: 핵심 낱말] 을 붙여. 이 표시는 화면에 안 보이니 따로 언급하지 마.")

    @property
    def MEMORY_PATH(self):
        return self.AI_DIR / "기억" / "AI 기억.txt"

    def _ai_memory(self):
        try:
            return self.MEMORY_PATH.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _ai_system(self, claude=False):
        base = self.cfg.get("ai_system") or self.AI_SYSTEM
        prof = (self.cfg.get("ai_profile") or "").strip()
        out = base + ("\n\n[사용자 정보 — 필요할 때만 참고하고 굳이 언급하지 마]\n" + prof if prof else "")
        if claude and self.cfg.get("ai_memory", True):          # 기억 노트는 Claude에게만
            mem = self._ai_memory()
            out += self.MEMORY_RULE + ("\n[지금까지의 기억]\n" + mem if mem else "")
        return out

    def _ai_memory_apply(self, text):
        """답 끝의 [기억: …] / [잊기: …] 를 떼어 기억 파일에 반영하고, 화면에 보일 글만 돌려준다."""
        adds = [m.strip() for m in re.findall(r"\[기억:\s*([^\]\n]+)\]", text)]
        drops = [m.strip() for m in re.findall(r"\[잊기:\s*([^\]\n]+)\]", text)]
        clean = re.sub(r"[ \t]*\[(?:기억|잊기):[^\]\n]*\][ \t]*", "", text).rstrip()
        if not adds and not drops:
            return text
        lines = [ln for ln in self._ai_memory().splitlines() if ln.strip()]
        for d in drops:
            lines = [ln for ln in lines if d not in ln]
        stamp = datetime.now().strftime("%m-%d")
        for a in adds:
            if not any(a in ln for ln in lines):
                lines.append(f"- {stamp} {a}")
        cap = self.cfg.get("ai_memory_chars", 1500)              # 넘치면 오래된 줄부터 뺀다
        while lines and len("\n".join(lines)) > cap:
            lines.pop(0)
        try:
            self.MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(self.MEMORY_PATH, "\n".join(lines) + ("\n" if lines else ""))
        except OSError:
            pass
        if adds:
            self.flash("기억함 · " + adds[-1][:40], 3)
        elif drops:
            self.flash("잊음 · " + drops[-1][:40], 3)
        return clean

    def _build_ai(self):
        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        root.add_css_class("mj-ai-root")
        # 왼쪽: 새 대화 + 최근 대화 목록
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        side.add_css_class("mj-ai-side")
        side.set_size_request(self.S(300), -1)
        head = Gtk.Label(label="대화", xalign=0)
        head.add_css_class("mj-dim")
        head.add_css_class("mj-ai-side-head")
        side.append(head)
        self.ai_side_head = head
        self.ai_side = Gtk.ListBox()
        self.ai_side.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.ai_side.set_can_focus(False)
        self.ai_side.connect("row-activated", lambda _lb, row: (
            self._ai_attach_toggle(row.get_index()) if self.ai_attaching else self._ai_side_open(row.get_index())))
        ssc = Gtk.ScrolledWindow()
        ssc.set_vexpand(True)
        ssc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        ssc.set_child(self.ai_side)
        side.append(ssc)
        self.ai_side_box = side
        side.set_visible(False)                 # 목록은 ←(Ctrl+O)로 열 때만 보인다
        root.append(side)
        # 오른쪽: 대화
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_hexpand(True)
        box.add_css_class("mj-ai")
        self.ai_title = Gtk.Label(xalign=0)
        self.ai_title.add_css_class("mj-dim")
        self.ai_title.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(self.ai_title)
        self.ai_view = Gtk.TextView()
        self.ai_view.set_editable(False)
        self.ai_view.set_cursor_visible(False)
        self.ai_view.set_can_focus(False)
        self.ai_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.ai_view.add_css_class("mj-ai-log")
        self.ai_buf = self.ai_view.get_buffer()
        self.ai_tag_me = self.ai_buf.create_tag("ai-me")
        self.ai_tag_head = self.ai_buf.create_tag("ai-head")           # 「 AI 」 반전 칸
        self.ai_tag_head_me = self.ai_buf.create_tag("ai-head-me")     # 「 나 」 흐린 칸
        self.ai_tag_keep = self.ai_buf.create_tag("ai-keep")
        if self._keep_ok:
            self.ai_tag_keep.set_property("allow-breaks", False)
        self.ai_scroll = Gtk.ScrolledWindow()
        self.ai_scroll.set_vexpand(True)
        self.ai_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.ai_scroll.set_child(self.ai_view)
        box.append(self.ai_scroll)
        self.ai_input = Gtk.TextView()
        self.ai_input.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.ai_input.set_accepts_tab(False)
        self.ai_input.add_css_class("mj-ai-input")
        self.ai_preedit = ""
        self.ai_input.connect("preedit-changed", lambda _v, t: setattr(self, "ai_preedit", t or ""))
        self.ai_attach_label = Gtk.Label(xalign=0)      # 첨부한 글 이름들 (입력칸 위)
        self.ai_attach_label.add_css_class("mj-dim")
        self.ai_attach_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.ai_attach_label.set_visible(False)
        box.append(self.ai_attach_label)
        box.append(self.ai_input)
        self.ai_hint = Gtk.Label(xalign=0)
        self.ai_hint.add_css_class("mj-dim")
        self.ai_hint.set_ellipsize(Pango.EllipsizeMode.END)
        self.ai_hint.set_visible(False)            # 키 안내는 맨 아래 상태줄 칸에
        box.append(self.ai_hint)
        root.append(box)
        self.stack.add_named(root, "ai")
        self._build_typing()
        self.ai_list = []
        self.ai_list_sel = 0
        self.ai_listing = False
        self.ai_attaching = False
        self.ai_attach = []                 # 다음 메시지에 붙일 글 (Path)
        self.ai_attach_files = []
        self.ai_turns = []          # [("me"|"ai", 글)]
        self.ai_busy = False
        self._cc = None
        self._cc_oneshot = False
        self._cc_turn = 0
        self._cc_heard = False
        self._cc_ok_once = False
        self._cc_pending = ""
        self.ai_loaded = False

    def toggle_ai(self):
        page = self.stack.get_visible_child_name()
        view, pre = self._linux_target()
        if view is not None and pre:
            self._linux_commit(view, pre)          # 조합 중이던 글자를 잃지 않게
        if page == "ai":
            self._ai_leave()
            return
        if self.prompt_bar.get_reveal_child():
            self.close_prompt()
        if page == "editor":
            self.save()
        self.ai_from = page
        if page == "editor" and self._ai_doc_eligible():
            if self._ai_claude_ready():
                self._ai_open_doc_chat()
                return
            self.flash("글 연결 AI는 Claude(Pro)에서만 돼 — 일반 대화로 열게", 3)
        if (self.state.get("ai") or {}).get("doc") and not self.ai_busy:
            # 글 연결 대화 말고, 마지막 일반 대화로
            last = self.state.get("ai_last_general")
            if last and Path(last).exists():
                self._ai_switch(Path(last))
            else:
                self._ai_new(quiet=True)
        if not self.ai_loaded:
            self._ai_load()
        self._ai_render()
        self._ai_side_refresh()
        self.stack.set_visible_child_name("ai")
        self.ai_input.grab_focus()
        if not self.ai_busy:
            self._ai_list_open()                # 들어오면 목록부터 (Enter로 대화에 들어가면 목록은 숨는다)
        if self._ai_engine().get("kind") == "claude":
            self._cc_start()                    # 질문을 치는 동안 미리 띄워 둔다

    def _ai_leave(self):
        # Claude Code는 AI 화면에 있을 때만 켜 둔다 (배터리). 답을 받는 중이면 끝나고 끈다.
        if self.ai_busy:
            self._cc_stop_after = True
        else:
            self._cc_stop_bg()
        if getattr(self, "ai_attaching", False):
            self._ai_attach_close()
        if getattr(self, "ai_listing", False):
            self._ai_list_close()
        back = getattr(self, "ai_from", "editor")
        back = back if back in ("editor", "home", "menu") else "editor"
        self.stack.set_visible_child_name(back)
        if back == "home":
            self._render_home()
            self.home_box.grab_focus()
        elif back == "menu":
            self.listbox.grab_focus()
        else:
            self.view.grab_focus()

    def _ai_text(self):
        b = self.ai_input.get_buffer()
        return b.get_text(b.get_start_iter(), b.get_end_iter(), True)

    def _ai_cycle_engine(self):
        if self.ai_busy:
            return
        old = self._ai_engine()
        doc = bool((self.state.get("ai") or {}).get("doc"))
        if doc:                                     # 글 연결 대화: Claude 모델끼리만 (Opus → Sonnet → Haiku)
            ids = [e["id"] for e in self.cfg.get("ai_engines", []) if e.get("on", True) and e.get("kind") == "claude"]
            key = "ai_doc_engine"
        else:
            ids = [e["id"] for e in self.cfg.get("ai_engines", []) if e.get("on", True)]
            key = "ai_engine"
        if not ids:
            return
        cur = old.get("id")
        self.cfg[key] = ids[(ids.index(cur) + 1) % len(ids)] if cur in ids else ids[0]
        save_json(CONFIG_PATH, self.cfg)
        eng = self._ai_engine()
        if old.get("kind") == "claude" and eng.get("model") != old.get("model"):
            self._cc_stop_bg()                      # 모델이 바뀌면 새 모델로 다시 띄운다 (대화는 이어진다)
        if eng.get("kind") == "claude":
            GLib.timeout_add(300, lambda: self._cc_start() and False)
        else:
            self._cc_stop()                 # 안 쓰는 Claude Code는 내린다
        self._ai_render_title()
        self.flash(f"AI: {eng.get('name')}", 2)

    def _ai_key(self, name, ctrl, shift):
        if ctrl and name in ("m", "M"):
            self._ai_cycle_engine()
            return True
        if self.ai_attaching:
            return self._ai_attach_key(name, ctrl)
        if ctrl and name in ("f", "F") and not getattr(self, "ai_listing", False):
            self._ai_attach_open()
            return True
        if getattr(self, "ai_listing", False):
            return self._ai_list_key(name, ctrl)
        if (ctrl and name in ("o", "O", "l", "L")) or (name == "Left" and not self._ai_text()):
            self._ai_list_open()
            return True
        if name == "Escape":
            self._ai_leave()
            return True
        if name in ("Return", "KP_Enter") and not ctrl:
            if shift:
                return self._linux_insert("\n") if not IS_MAC else False
            self._ai_send()
            return True
        if ctrl and name in ("n", "N"):
            self._ai_new()
            return True
        empty = not self._ai_text().strip()
        adj = self.ai_scroll.get_vadjustment()
        step = None
        if name in ("Page_Up", "F13"):
            step = -adj.get_page_size() * 0.8
        elif name in ("Page_Down", "F14"):
            step = adj.get_page_size() * 0.8
        elif name == "Up" and empty:
            step = -self.S(60)
        elif name == "Down" and empty:
            step = self.S(60)
        if step is not None:
            adj.set_value(max(0, min(adj.get_upper() - adj.get_page_size(), adj.get_value() + step)))
            return True
        return False

    def _ai_engine(self):
        engines = self.cfg.get("ai_engines") or []
        if (getattr(self, "state", None) or {}).get("ai", {}).get("doc"):   # 글 연결 대화는 Claude 중에서 (고른 모델)
            ccs = [e for e in engines if e.get("kind") == "claude" and e.get("on", True)]
            cc = next((e for e in ccs if e["id"] == self.cfg.get("ai_doc_engine", "claude")), ccs[0] if ccs else None)
            if cc:
                return cc
        for e in engines:
            if e.get("id") == self.cfg.get("ai_engine"):
                return e
        return engines[0] if engines else {"id": "claude", "name": "Claude(Pro)", "kind": "claude"}

    def _ai_model_name(self):
        return self._ai_engine().get("name", "")

    def _ai_render_title(self):
        st = self.state.get("ai") or {}
        name = Path(st["file"]).stem if st.get("file") else "새 대화"
        won = round(self.state.get("ai_cost", {}).get(date.today().strftime("%Y-%m"), 0)
                    * self.cfg.get("ai_krw_per_usd", 1400))
        if st.get("doc"):
            name = f"「{st['doc'].partition('/')[2]}」 연결"
        self.ai_title.set_text(f"{name} · {self._ai_model_name()}")
        if getattr(self, "ai_listing", False):
            self._ai_set_keys(["↑↓ 고르기", "Enter 열기", "Del 휴지통", "Ctrl+M AI", "Esc 나가기"])
        else:
            self._ai_set_keys(["Enter 보내기", "← 목록", "Ctrl+N 새 대화", "Ctrl+M AI", "Esc 나가기"])

    def _ai_render(self):
        t = self._theme()
        self.ai_tag_me.set_property("foreground", t["dim"])
        self.ai_tag_head.set_property("foreground", t["bg"])
        self.ai_tag_head.set_property("background", t["hi"])
        self.ai_tag_head_me.set_property("foreground", t["bg"])
        self.ai_tag_head_me.set_property("background", t["dim"])
        b = self.ai_buf
        b.set_text("")
        if not self.ai_turns:
            b.insert_with_tags(b.get_end_iter(), "무엇이든 물어봐. 대화는 AI 폴더에 저장돼.", self.ai_tag_me)
        for i, (role, txt) in enumerate(self.ai_turns):
            if i:
                b.insert(b.get_end_iter(), "\n\n")
            if role == "me":
                b.insert_with_tags(b.get_end_iter(), " 나 ", self.ai_tag_head_me)
                b.insert(b.get_end_iter(), "  ")
                b.insert_with_tags(b.get_end_iter(), txt, self.ai_tag_me)
            else:
                b.insert_with_tags(b.get_end_iter(), " AI ", self.ai_tag_head)
                b.insert(b.get_end_iter(), "  ")
                b.insert(b.get_end_iter(), txt or "…")
        self._ai_keep_tail(whole=True)
        self._ai_render_title()
        GLib.idle_add(self._ai_scroll_end)

    def _ai_scroll_end(self):
        adj = self.ai_scroll.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False

    # 저장: AI/날짜 시각.txt — 백업에도 같이 올라간다
    def _ai_new(self, quiet=False):
        self.AI_DIR.mkdir(parents=True, exist_ok=True)
        path = self.AI_DIR / f"{datetime.now():%Y-%m-%d %H%M}.txt"
        n = 2
        while path.exists():
            path = self.AI_DIR / f"{datetime.now():%Y-%m-%d %H%M} ({n}).txt"
            n += 1
        self._cc_stop()                        # 새 대화 = 새 Claude Code 세션
        cur = self.state.get("ai") or {}
        if cur.get("file") and cur.get("session"):       # 하던 대화의 세션은 기억해 둔다
            self.state.setdefault("ai_sessions", {})[cur["file"]] = {
                k: cur[k] for k in ("session", "started", "doc", "doc_hash", "cc_upto") if k in cur}
        self.state["ai"] = {"file": str(path), "session": str(uuid.uuid4()), "started": False}
        self.state["ai_last_general"] = str(path)
        save_json(STATE_PATH, self.state)
        self.ai_turns = []
        self.ai_loaded = True
        if not quiet:
            self._ai_render()
            self._ai_side_refresh()
            self.flash("새 대화", 1)

    def _ai_save(self):
        st = self.state.get("ai") or {}
        if not st.get("file"):
            return
        out = []
        for role, txt in self.ai_turns:
            out.append(("## 나\n" if role == "me" else "## AI\n") + txt.strip() + "\n")
        try:
            Path(st["file"]).parent.mkdir(parents=True, exist_ok=True)
            Path(st["file"]).write_text("\n".join(out), encoding="utf-8")
        except OSError:
            pass

    # ---------- 글에 연결된 AI 대화 (시나리오·트리트먼트 → F12)
    def _ai_doc_eligible(self):
        return bool(self.current) and self.current.parent.name in (self.cfg.get("ai_doc_folders") or [])

    def _ai_claude_ready(self):
        eng = next((e for e in self.cfg.get("ai_engines", []) if e.get("kind") == "claude"), None)
        return bool(eng and eng.get("on", True) and self._cc_exe())

    def _ai_doc_rel(self, path=None):
        p = Path(path or self.current)
        return f"{p.parent.name}/{p.stem}"

    def _ai_open_doc_chat(self):
        rel = self._ai_doc_rel()
        links = self.state.setdefault("ai_doc_chats", {})
        path = Path(links[rel]) if links.get(rel) else None
        if path is None or (not path.exists() and path.parent != self.AI_DIR):
            self.AI_DIR.mkdir(parents=True, exist_ok=True)
            path = self.AI_DIR / f"연결 · {self.current.stem}.txt"
            n = 2
            while path.exists() and str(path) not in links.values():
                path = self.AI_DIR / f"연결 · {self.current.stem} ({n}).txt"
                n += 1
            links[rel] = str(path)
        if self.ai_listing:
            self._ai_list_close()
        prev_general = self.state.get("ai_last_general")
        if (self.state.get("ai") or {}).get("file") != str(path):
            self._ai_switch(path)
        self.state["ai_last_general"] = prev_general
        self.state["ai"]["doc"] = rel
        save_json(STATE_PATH, self.state)
        self.ai_loaded = True
        self._ai_render()
        self._ai_side_refresh()
        self.stack.set_visible_child_name("ai")
        self.ai_input.grab_focus()
        self._cc_start()

    def _ai_doc_payload(self, question):
        """글 연결 대화: 글을 미리 보내지 않는다. 어디 있는지만 알려 주고,
        글에 대한 질문일 때만 Claude가 직접 읽게 한다 (Read 도구, 글 폴더 안만)."""
        st = self.state.get("ai") or {}
        rel = st.get("doc")
        folder, _, stem = rel.partition("/")
        path = DOCS / folder / f"{stem}.txt"
        line = ""
        if self.current and self._ai_doc_rel() == rel:
            b = self.view.get_buffer()
            it = b.get_iter_at_mark(b.get_insert())
            ls = it.copy()
            ls.set_line_offset(0)
            le = it.copy()
            if not le.ends_line():
                le.forward_to_line_end()
            line = b.get_text(ls, le, True).strip()[:160]
        note = (f"[참고 — 사용자는 「{stem}」({folder})을 쓰다가 왔어. 파일: {path}\n"
                "글에 대한 질문일 때만 이 파일을 Read로 읽어(물을 때마다 다시 읽어서 최신 내용을 봐). "
                "글과 상관없는 질문이면 읽지 말고 글 얘기도 꺼내지 마.")
        if line:
            note += f"\n커서가 있는 줄: {line}"
        return note + "]\n\n" + question

    # ---------- 글 첨부 (Ctrl+F) — 내 글을 골라 다음 메시지에 붙인다 (Claude에서만)
    def _ai_doc_files(self):
        out = []
        for p in DOCS.rglob("*.txt"):
            rel = p.relative_to(DOCS)
            if rel.parts[0] == "AI" or any(x.startswith(".") for x in rel.parts):
                continue
            out.append(p)
        return sorted(out, key=lambda p: p.stat().st_mtime, reverse=True)[:300]

    def _ai_attach_open(self):
        if self.ai_busy:
            self.flash("답이 끝나면 첨부할 수 있어", 1)
            return
        if self._ai_engine().get("kind") != "claude":
            self.flash("글 첨부는 Claude에서만 돼 (Ctrl+M으로 바꾸기)", 3)
            return
        self.ai_attaching = True
        self.ai_attach_files = self._ai_doc_files()
        self.ai_attach_sel = 0
        self.ai_side_head.set_text("첨부할 글 — Enter 넣기/빼기 · Esc 끝")
        self.ai_side_box.set_visible(True)
        self.ai_side_box.add_css_class("active")
        self.ai_input.set_sensitive(False)
        self._ai_attach_render()
        self._ai_set_keys(["↑↓ 고르기", "Enter 넣기/빼기", "Esc 다 골랐어"])

    def _ai_attach_render(self):
        lb = self.ai_side
        while (row := lb.get_row_at_index(0)) is not None:
            lb.remove(row)
        if not self.ai_attach_files:
            row = Gtk.ListBoxRow()
            row.set_child(Gtk.Label(label="글이 없어", xalign=0))
            lb.append(row)
        for p in self.ai_attach_files:
            row = Gtk.ListBoxRow()
            hb = Gtk.Box(spacing=self.S(8))
            mark = "✓ " if p in self.ai_attach else "   "
            lab = Gtk.Label(label=mark + p.stem, xalign=0)
            lab.set_hexpand(True)
            lab.set_ellipsize(Pango.EllipsizeMode.END)
            hb.append(lab)
            w = Gtk.Label(label=p.parent.name)
            w.add_css_class("mj-ai-when")
            hb.append(w)
            row.set_child(hb)
            lb.append(row)
        row = lb.get_row_at_index(self.ai_attach_sel)
        if row is not None:
            lb.select_row(row)
            GLib.idle_add(lambda: (row.grab_focus() if self.ai_attaching else None, False)[1])

    def _ai_attach_toggle(self, i):
        if 0 <= i < len(self.ai_attach_files):
            p = self.ai_attach_files[i]
            if p in self.ai_attach:
                self.ai_attach.remove(p)
            else:
                self.ai_attach.append(p)
            self.ai_attach_sel = i
            self._ai_attach_render()
            self._ai_attach_show()

    def _ai_attach_show(self):
        if self.ai_attach:
            self.ai_attach_label.set_text("첨부: " + ", ".join(p.stem for p in self.ai_attach)
                                          + "   (Ctrl+F에서 빼기)")
        self.ai_attach_label.set_visible(bool(self.ai_attach))

    def _ai_attach_key(self, name, ctrl):
        n = max(1, len(self.ai_attach_files))
        if name in ("Up", "F13", "Page_Up"):
            self.ai_attach_sel = (self.ai_attach_sel - 1) % n
        elif name in ("Down", "F14", "Page_Down"):
            self.ai_attach_sel = (self.ai_attach_sel + 1) % n
        elif name in ("Return", "KP_Enter", "space"):
            self._ai_attach_toggle(self.ai_attach_sel)
            return True
        elif name in ("Escape", "Right", "F12") or (ctrl and name in ("f", "F")):
            self._ai_attach_close()
            return True
        self._ai_attach_render()
        return True

    def _ai_attach_close(self):
        self.ai_attaching = False
        self.ai_side_head.set_text("대화")
        self.ai_side_box.remove_css_class("active")
        self.ai_side_box.set_visible(False)
        self.ai_input.set_sensitive(True)
        self.ai_input.grab_focus()
        self._ai_side_refresh()
        self._ai_render_title()
        self._ai_attach_show()

    def _ai_attach_payload(self):
        parts = []
        for p in self.ai_attach:
            try:
                txt = p.read_text(encoding="utf-8")
            except OSError:
                continue
            parts.append(f"[첨부한 글 「{p.stem}」 ({p.parent.name})]\n{txt}\n[첨부 끝]")
        return parts

    # ---------- 대화 목록 (주제별로 따로 — 첫 질문이 제목이 된다)
    def _ai_files(self):
        if not self.AI_DIR.exists():
            return []
        return sorted(self.AI_DIR.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)

    @staticmethod
    def _ai_title_from(text):
        t = re.sub(r"[\\/:*?\"<>|\n\r\t]+", " ", text).strip()
        t = re.sub(r"\s+", " ", t)
        return (t[:24].rstrip() + "…") if len(t) > 24 else (t or "대화")

    def _ai_rename_by_first(self, text):
        """첫 질문을 보내면 '날짜 시각.txt' → '날짜 첫질문.txt'로 이름을 바꾼다."""
        st = self.state.get("ai") or {}
        old = Path(st.get("file") or "")
        if not st.get("file"):
            return
        base = f"{datetime.now():%m-%d} {self._ai_title_from(text)}"
        new = self.AI_DIR / f"{base}.txt"
        n = 2
        while new.exists() and new != old:
            new = self.AI_DIR / f"{base} ({n}).txt"
            n += 1
        try:
            if old.exists():
                old.rename(new)
        except OSError:
            return
        sess = self.state.setdefault("ai_sessions", {})
        if str(old) in sess:
            sess[str(new)] = sess.pop(str(old))
        st["file"] = str(new)
        save_json(STATE_PATH, self.state)

    def _ai_side_refresh(self):
        """왼쪽 목록을 다시 그린다 (맨 위 '+ 새 대화', 그 아래 최근 대화)."""
        lb = self.ai_side
        while (row := lb.get_row_at_index(0)) is not None:
            lb.remove(row)
        self.ai_list = self._ai_files()

        def add(title, when=None):
            row = Gtk.ListBoxRow()
            hb = Gtk.Box(spacing=self.S(8))
            lab = Gtk.Label(label=title, xalign=0)
            lab.set_hexpand(True)
            lab.set_ellipsize(Pango.EllipsizeMode.END)
            hb.append(lab)
            if when:
                w = Gtk.Label(label=when)
                w.add_css_class("mj-ai-when")
                hb.append(w)
            row.set_child(hb)
            lb.append(row)
        add("+ 새 대화")
        today = date.today()
        for p in self.ai_list:
            t = datetime.fromtimestamp(p.stat().st_mtime)
            when = t.strftime("%H:%M") if t.date() == today else t.strftime("%m/%d")
            add(re.sub(r"^\d{2}-\d{2} ", "", p.stem), when)
        self._ai_side_select()

    def _ai_side_select(self):
        if self.ai_listing:
            i = self.ai_list_sel
        else:
            cur = (self.state.get("ai") or {}).get("file")
            i = next((k + 1 for k, p in enumerate(self.ai_list) if str(p) == cur), 0)
        row = self.ai_side.get_row_at_index(i)
        if row is not None:
            self.ai_side.select_row(row)
            GLib.idle_add(lambda: (row.grab_focus() if self.ai_listing else None, False)[1])

    def _ai_list_open(self):
        """목록으로 들어가기 (Ctrl+O, 또는 입력칸이 비었을 때 ←)"""
        if self.ai_busy:
            self.flash("답이 끝나면 옮길 수 있어", 1)
            return
        self.ai_listing = True
        self.ai_side_box.set_visible(True)
        cur = (self.state.get("ai") or {}).get("file")
        self.ai_list_sel = next((k + 1 for k, p in enumerate(self.ai_list) if str(p) == cur), 0)
        self.ai_side_box.add_css_class("active")
        self.ai_input.set_sensitive(False)
        self._ai_side_select()
        self._ai_render_title()

    def _ai_list_key(self, name, ctrl):
        n = len(self.ai_list) + 1                 # '+ 새 대화' 포함
        if name in ("Up", "F13", "Page_Up"):
            self.ai_list_sel = (self.ai_list_sel - 1) % n
        elif name in ("Down", "F14", "Page_Down"):
            self.ai_list_sel = (self.ai_list_sel + 1) % n
        elif name in ("Return", "KP_Enter"):
            i = self.ai_list_sel
            self._ai_list_close()
            self._ai_side_open(i)
            return True
        elif ctrl and name in ("n", "N"):
            self._ai_list_close()
            self._ai_side_open(0)
            return True
        elif name == "Delete" and self.ai_list_sel > 0:
            if time.time() - getattr(self, "_ai_del_armed", 0) > 3:
                self._ai_del_armed = time.time()
                self.flash("한 번 더 Delete를 누르면 휴지통으로", 3)
                return True
            self._ai_del_armed = 0
            p = self.ai_list[self.ai_list_sel - 1]
            try:
                TRASH.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), str(TRASH / f"AI {p.name}"))
            except OSError:
                pass
            if str(p) == (self.state.get("ai") or {}).get("file"):
                self.state["ai"] = {}
                self.ai_turns = []
                save_json(STATE_PATH, self.state)
                self._ai_render()
            self._ai_side_refresh()
            self.ai_list_sel = min(self.ai_list_sel, len(self.ai_list))
        elif name == "Escape":                    # 목록이 AI 첫 화면 → Esc는 원래 화면으로
            self._ai_leave()
            return True
        elif name in ("Right", "F12") or (ctrl and name in ("o", "O", "l", "L")):
            self._ai_list_close()
            self._ai_side_select()
            return True
        self._ai_side_select()
        return True

    def _ai_list_close(self):
        self.ai_listing = False
        self.ai_side_box.set_visible(False)       # 대화에 들어가면 목록은 숨긴다
        self.ai_side_box.remove_css_class("active")
        self.ai_input.set_sensitive(True)
        self.ai_input.grab_focus()
        self._ai_render_title()

    def _ai_side_open(self, i):
        if self.ai_busy:
            self.flash("답이 끝나면 옮길 수 있어", 1)
            return
        if self.ai_listing:
            self._ai_list_close()
        if i <= 0:
            self._ai_new()
        elif i - 1 < len(self.ai_list):
            self._ai_switch(self.ai_list[i - 1])
        self._ai_side_select()
        self.ai_input.grab_focus()

    def _ai_switch(self, path):
        cur = self.state.get("ai") or {}
        sess = self.state.setdefault("ai_sessions", {})
        if cur.get("file") and cur.get("session"):
            sess[cur["file"]] = {k: cur[k] for k in ("session", "started", "doc", "doc_hash", "cc_upto") if k in cur}
        self._cc_stop()
        keep = sess.get(str(path)) or {"session": str(uuid.uuid4()), "started": False}
        self.state["ai"] = {"file": str(path), **keep}
        if not keep.get("doc"):
            self.state["ai_last_general"] = str(path)
        save_json(STATE_PATH, self.state)
        self._ai_load()
        self._ai_render()
        if self._ai_engine().get("kind") == "claude":
            self._cc_start()

    def _ai_load(self):
        self.ai_loaded = True
        self.ai_turns = []
        st = self.state.get("ai") or {}
        p = Path(st.get("file") or "")
        if not st.get("file") or not p.exists():
            return
        role, buf = None, []
        for line in p.read_text(encoding="utf-8").splitlines():
            if line in ("## 나", "## AI"):
                if role:
                    self.ai_turns.append((role, "\n".join(buf).strip()))
                role, buf = ("me" if line == "## 나" else "ai"), []
            else:
                buf.append(line)
        if role:
            self.ai_turns.append((role, "\n".join(buf).strip()))

    def _ai_key_value(self, engine=None):
        engine = engine or self._ai_engine()
        if not engine.get("key"):
            return None
        try:
            return (self.AI_KEY_DIR / engine["key"]).read_text().strip() or None
        except OSError:
            return None

    def _ai_send(self):
        if self.ai_busy:
            self.flash("아직 답하는 중이야", 1)
            return
        pending = self.ai_preedit
        b = self.ai_input.get_buffer()
        before = b.get_char_count()
        self.ai_input.reset_im_context()
        if pending and b.get_char_count() == before:
            b.insert_at_cursor(pending)
        self.ai_preedit = ""
        text = self._ai_text().strip()
        if not text:
            return
        eng = self._ai_engine()
        cc = eng.get("kind") == "claude"
        if self.ai_attach and not cc:
            self.flash("글 첨부는 Claude에서만 돼 (Ctrl+M으로 바꾸기)", 3)
            return
        if (self.state.get("ai") or {}).get("doc") and not cc:
            self.flash("글 연결 대화는 Claude(Pro)에서만 돼", 3)
            return
        key = None if cc else self._ai_key_value(eng)
        if cc and not self._cc_exe():
            self.flash("Claude Code가 설치 안 됐어 (설명서 AI쪽 참고)", 6)
            return
        if not cc and not key:
            self.flash(f"{eng.get('name')} 키가 없어 — ~/.config/microjournal/{eng.get('key')} 에 넣어줘", 6)
            return
        b.set_text("")
        if not (self.state.get("ai") or {}).get("file"):
            self._ai_new(quiet=True)
        if not self.ai_turns and not (self.state.get("ai") or {}).get("doc"):
            self._ai_rename_by_first(text)
        attach_parts = self._ai_attach_payload() if self.ai_attach else []
        # Claude 세션이 모르는 앞 대화(다른 AI와 나눈 것)를 같이 보낸다 → 모델을 바꿔도 대화가 이어진다
        st_ai = self.state.get("ai") or {}
        upto = int(st_ai.get("cc_upto", len(self.ai_turns) if st_ai.get("started") else 0) or 0)   # 예전 대화: 이미 아는 걸로
        missed = [t for t in self.ai_turns[upto:] if t[1].strip() and not t[1].startswith("(오류")] if cc else []
        shown = text
        if self.ai_attach:
            shown = "[첨부: " + ", ".join(p.stem for p in self.ai_attach) + "]\n" + text
            self.ai_attach = []
            self._ai_attach_show()
        self.ai_turns.append(("me", shown))
        self._ai_save()
        self._ai_side_refresh()
        msgs = self._ai_messages()
        self.ai_turns.append(("ai", ""))
        self.ai_busy = True
        self._ai_render()
        self._ai_save()
        if cc:
            body = self._ai_doc_payload(text) if (self.state.get("ai") or {}).get("doc") else text
            if attach_parts:
                body = "\n\n".join(attach_parts + [body])
            if missed:
                lines = [("나: " if r == "me" else "AI: ") + t for r, t in missed]
                ctx = "\n".join(lines)[-4000:]
                body = f"[이 대화에서 앞서 다른 AI와 나눈 내용 — 이어서 참고만 해]\n{ctx}\n[여기까지]\n\n{body}"
            self.state.setdefault("ai", {})["cc_upto"] = len(self.ai_turns)
            save_json(STATE_PATH, self.state)
            self._cc_send(body)
            return
        threading.Thread(target=self._ai_worker, args=(eng, key, msgs), daemon=True).start()

    def _ai_messages(self):
        """API로 보낼 대화 (오류만 담긴 답은 뺀다). 마지막 내 말에 캐시 표시 → 다음 차례엔 앞부분이 싸진다."""
        msgs = []
        for role, txt in self.ai_turns:
            if not txt.strip() or (role == "ai" and txt.startswith("(오류")):
                continue
            r = "user" if role == "me" else "assistant"
            if msgs and msgs[-1]["role"] == r:
                msgs[-1]["content"][0]["text"] += "\n\n" + txt
            else:
                msgs.append({"role": r, "content": [{"type": "text", "text": txt}]})
        # 오래된 대화는 뺀다: 최근 것만 글자 수 한도(ai_history_chars) 안에서 보낸다 (토큰 아끼기)
        budget = self.cfg.get("ai_history_chars", 6000)
        total = 0
        keep = []
        for m in reversed(msgs):
            n = sum(len(c["text"]) for c in m["content"])
            if keep and total + n > budget:
                break
            keep.append(m)
            total += n
        msgs = list(reversed(keep))
        while msgs and msgs[0]["role"] != "user":
            msgs.pop(0)
        if msgs:
            msgs[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        return msgs

    def _ai_request(self, engine, key, msgs):
        """스트리밍 요청. 글 조각을 하나씩 내놓고, 마지막에 ("usage", dict)."""
        if engine.get("kind") == "openai":
            yield from self._oa_request(engine, key, msgs)
            return
        import urllib.request
        body = {"model": engine.get("model", "claude-sonnet-5-5"), "max_tokens": self.cfg.get("ai_max_tokens", 1500), "stream": True,
                "system": self._ai_system(claude=True), "messages": msgs}
        req = urllib.request.Request(self.AI_URL, data=json.dumps(body).encode(), method="POST", headers={
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json",
            "User-Agent": "microjournal/1.0"})
        usage = {}
        with urllib.request.urlopen(req, timeout=90) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:])
                except ValueError:
                    continue
                t = ev.get("type")
                if t == "message_start":
                    usage.update((ev.get("message") or {}).get("usage") or {})
                elif t == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
                    yield ("text", ev["delta"]["text"])
                elif t == "message_delta":
                    usage.update(ev.get("usage") or {})
                elif t == "error":
                    raise RuntimeError((ev.get("error") or {}).get("message", "알 수 없는 오류"))
        yield ("usage", usage)

    def _oa_request(self, engine, key, msgs):
        """OpenAI 형식 스트리밍 (Groq, Gemini). 검색 같은 도구는 서버 쪽에서 돈다."""
        import urllib.request
        conv = [{"role": "system", "content": self._ai_system()}]
        conv += [{"role": m["role"], "content": "".join(c["text"] for c in m["content"])} for m in msgs]
        body = {"model": engine["model"], "messages": conv, "stream": True,
                "max_tokens": self.cfg.get("ai_max_tokens", 1500)}
        body.update(engine.get("extra") or {})
        req = urllib.request.Request(engine["url"], data=json.dumps(body).encode(), method="POST", headers={
            "Authorization": f"Bearer {key}", "content-type": "application/json",
            # 파이썬 기본 이름(Python-urllib)은 Cloudflare가 막아서 403이 난다
            "User-Agent": "microjournal/1.0", "Accept": "text/event-stream"})
        think = False                   # <think>…</think> 생각 과정은 화면에 안 낸다
        with urllib.request.urlopen(req, timeout=120) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    ev = json.loads(data)
                except ValueError:
                    continue
                if ev.get("error"):
                    raise RuntimeError(ev["error"].get("message", "알 수 없는 오류"))
                for ch in ev.get("choices") or []:
                    txt = (ch.get("delta") or {}).get("content") or ""
                    out = ""
                    while txt:
                        if think:
                            i = txt.find("</think>")
                            if i < 0:
                                txt = ""
                            else:
                                think, txt = False, txt[i + 8:].lstrip("\n")
                        else:
                            i = txt.find("<think>")
                            if i < 0:
                                out, txt = out + txt, ""
                            else:
                                out, think, txt = out + txt[:i], True, txt[i + 7:]
                    if out:
                        yield ("text", out)
        yield ("usage", {})

    def _ai_worker(self, engine, key, msgs):
        import urllib.error
        err, usage = None, {}
        model = engine.get("model") if engine.get("kind") == "anthropic" else None
        try:
            for kind, val in self._ai_request(engine, key, msgs):
                if kind == "text":
                    GLib.idle_add(self._ai_chunk, val)
                else:
                    usage = val
        except urllib.error.HTTPError as e:
            try:
                raw = e.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
            try:
                detail = json.loads(raw)["error"]["message"]
            except Exception:
                detail = raw.strip().splitlines()[0][:120] if raw.strip() else ""
            err = {401: "API 키가 틀렸어", 429: "한도에 걸렸어. 잠시 뒤에 (Ctrl+M으로 다른 AI)",
                   503: "서버가 붐벼. 잠시 뒤에", 529: "서버가 붐벼. 잠시 뒤에"}.get(e.code)
            if not err:
                err = f"HTTP {e.code}" + (f" · {detail}" if detail else "")
                if "credit" in err.lower() or "billing" in err.lower():
                    err = "크레딧이 없어 (Console에서 충전)"
        except urllib.error.URLError:
            err = "인터넷 연결이 안 돼 (와이파이 확인)"
        except Exception as e:      # noqa: BLE001 — 스레드에서 죽지 않게
            err = str(e) or type(e).__name__
        GLib.idle_add(self._ai_done, model, usage, err)

    def _ai_chunk(self, text):
        if not self.ai_turns or self.ai_turns[-1][0] != "ai":
            return False
        role, cur = self.ai_turns[-1]
        b = self.ai_buf
        if not cur:      # "…" 자리 표시를 지운다
            end = b.get_end_iter()
            st = end.copy()
            st.backward_char()
            if b.get_text(st, end, True) == "…":
                b.delete(st, end)
        self.ai_turns[-1] = (role, cur + text)
        b.insert(b.get_end_iter(), text)
        self._ai_keep_tail()                       # 지금 쓰고 있는 문단만 다시
        adj = self.ai_scroll.get_vadjustment()
        if adj.get_upper() - adj.get_page_size() - adj.get_value() < self.S(120):
            GLib.idle_add(self._ai_scroll_end)     # 맨 아래를 보고 있을 때만 따라간다
        return False

    @staticmethod
    def _ai_strip_sources(text):
        """기기에선 링크를 못 여니까 출처 목록·URL은 지운다."""
        lines = text.split("\n")
        for i, ln in enumerate(lines):
            if re.match(r"^\s*(\*\*)?(sources?|출처|참고(\s*자료)?|references?)(\*\*)?\s*[:：]?\s*(\*\*)?\s*$", ln, re.I):
                lines = lines[:i]
                break
        text = "\n".join(lines)
        text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1", text)      # [글](주소) → 글
        text = re.sub(r"\(?<?https?://[^\s)>]+>?\)?", "", text)              # 맨 주소
        text = re.sub(r"[ \t]+\n", "\n", text)
        return text.strip()

    def _ai_done(self, model, usage, err):
        self.ai_busy = False
        if getattr(self, "_cc_stop_after", False) and self.stack.get_visible_child_name() != "ai":
            self._cc_stop_after = False
            GLib.idle_add(lambda: self._cc_stop_bg() and False)
        if self.ai_turns and self.ai_turns[-1][0] == "ai":
            role, cur = self.ai_turns[-1]
            cur = self._ai_strip_sources(cur)
            if self._ai_engine().get("kind") in ("claude", "anthropic") and cur:
                cur = self._ai_memory_apply(cur)
            if err:
                cur = (cur + "\n\n" if cur else "") + f"(오류: {err})"
            self.ai_turns[-1] = (role, cur)
        if usage:
            pr = (self.cfg.get("ai_prices") or {}).get(model)
            if pr:
                usd = (usage.get("input_tokens", 0) * pr[0] + usage.get("output_tokens", 0) * pr[1]
                       + usage.get("cache_creation_input_tokens", 0) * pr[2]
                       + usage.get("cache_read_input_tokens", 0) * pr[3]) / 1e6
                costs = self.state.setdefault("ai_cost", {})
                mon = date.today().strftime("%Y-%m")
                costs[mon] = round(costs.get(mon, 0) + usd, 6)
                save_json(STATE_PATH, self.state)
        self._ai_save()
        self._ai_render()
        self._ai_side_refresh()
        return False

    # ---------- Claude Code CLI 쪽 (Pro 로그인, 추가 비용 없음)
    # 한 번 띄운 claude 프로세스로 대화를 이어 간다 (--input-format stream-json).
    # 도구는 전부 끄고(--tools ""), 짧은 대화용 지시문으로 바꾸고, 낮은 우선순위로 돌린다.
    # 안 쓰면(ai_cc_idle_min) 꺼서 메모리를 돌려준다. 잘 안 되면 메시지마다 한 번씩 부르는 방식으로 내려간다.
    CC_DIR = HOME / ".ai-cc"            # 빈 작업 폴더 (프로젝트 설정·CLAUDE.md를 읽지 않게)

    @staticmethod
    def _cc_exe():
        exe = shutil.which("claude")
        if exe:
            return exe
        cand = Path.home() / ".local" / "bin" / "claude"
        return str(cand) if cand.exists() else None

    def _cc_tools(self):
        tools = [t for t in self.cfg.get("ai_cc_tools", "WebSearch,WebFetch").split(",") if t]
        if "Read" not in tools:
            tools.append("Read")                 # 글 연결·첨부 글을 필요할 때만 읽는다
        return tools

    def _cc_args(self, persistent):
        st = self.state.get("ai") or {}
        cmd = [self._cc_exe(), "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
               # 쓸 수 있는 도구는 웹 검색·웹 읽기뿐 (파일·명령 실행은 없음)
               "--tools", ",".join(self._cc_tools()),
               "--allowedTools", *[t for t in self._cc_tools() if t != "Read"],
               "--add-dir", str(DOCS),             # Read는 글 폴더 안에서만 (그 밖은 허락이 없어 막힌다)
               "--disallowedTools", "mcp__*",
               "--strict-mcp-config", "--disable-slash-commands",
               "--system-prompt", self._ai_system(claude=True)]
        if persistent:
            cmd += ["--input-format", "stream-json"]
        model = self._ai_engine().get("model") if self._ai_engine().get("kind") == "claude" else ""
        if model:
            cmd += ["--model", model]
        cmd += (["--resume", st["session"]] if st.get("started") else ["--session-id", st["session"]])
        return cmd

    def _cc_popen(self, persistent):
        self.CC_DIR.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
        with open(HOME / "ai-cc.log", "ab") as log:
            return subprocess.Popen(self._cc_args(persistent), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=log, cwd=str(self.CC_DIR), env=env,
                                    preexec_fn=(lambda: os.nice(10)) if not IS_MAC else None)

    def _cc_alive(self):
        p = getattr(self, "_cc", None)
        return p is not None and p.poll() is None

    def _cc_start(self):
        if getattr(self, "_cc_oneshot", False) or self._cc_alive() or not self._cc_exe():
            return
        st = self.state.get("ai") or {}
        if not st.get("session"):
            if not st.get("file"):
                self._ai_new(quiet=True)
            else:
                st["session"], st["started"] = str(uuid.uuid4()), False
                save_json(STATE_PATH, self.state)
        try:
            self._cc = self._cc_popen(True)
        except OSError:
            self._cc = None
            return
        self._cc_used = time.time()
        threading.Thread(target=self._cc_reader, args=(self._cc,), daemon=True).start()
        if not getattr(self, "_cc_idle_timer", None):
            self._cc_idle_timer = GLib.timeout_add_seconds(60, self._cc_idle_check)

    def _cc_stop(self):
        p = getattr(self, "_cc", None)
        self._cc = None
        if p is not None and p.poll() is None:
            try:
                p.stdin.close()             # 입력을 닫으면 스스로 끝낸다
                p.wait(timeout=3)
            except Exception:               # noqa: BLE001
                p.terminate()

    def _cc_stop_bg(self):
        """화면을 멈추지 않게 뒤에서 끈다."""
        if getattr(self, "_cc", None) is None:
            return
        p, self._cc = self._cc, None

        def work():
            try:
                p.stdin.close()
                p.wait(timeout=3)
            except Exception:               # noqa: BLE001
                try:
                    p.terminate()
                except Exception:           # noqa: BLE001
                    pass
        threading.Thread(target=work, daemon=True).start()

    def _cc_idle_check(self):
        if not self._cc_alive():
            self._cc_idle_timer = None
            return False
        idle = time.time() - getattr(self, "_cc_used", 0)
        if not self.ai_busy and idle > self.cfg.get("ai_cc_idle_min", 5) * 60:
            self._cc_stop()
            self._cc_idle_timer = None
            return False
        return True

    def _cc_send(self, text):
        self._cc_used = time.time()
        if getattr(self, "_cc_oneshot", False):
            threading.Thread(target=self._cc_oneshot_run, args=(text,), daemon=True).start()
            return
        self._cc_start()
        line = json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]},
                           "parent_tool_use_id": None}, ensure_ascii=False) + "\n"
        self._cc_pending = text
        self._cc_heard = False
        try:
            self._cc.stdin.write(line.encode("utf-8"))
            self._cc.stdin.flush()
        except (OSError, AttributeError, ValueError):
            self._cc_fallback(text)
            return
        self._cc_turn += 1
        GLib.timeout_add_seconds(60, self._cc_watchdog, self._cc_turn)

    def _cc_watchdog(self, turn):
        """1분 동안 아무 반응이 없으면 (형식이 안 맞아 멈춘 것) 메시지마다 부르는 방식으로."""
        if turn == self._cc_turn and self.ai_busy and not self._cc_heard and not self._cc_oneshot:
            self._cc_fallback(self._cc_pending)
        return False

    def _cc_fallback(self, text):
        """한 번 띄워 두는 방식이 안 되면 메시지마다 부르는 방식으로 바꾼다."""
        self._cc_stop()
        self._cc_oneshot = True
        threading.Thread(target=self._cc_oneshot_run, args=(text,), daemon=True).start()

    def _cc_parse(self, ev):
        """stream-json 한 줄 → ("text", 조각) / ("done", 오류 또는 None) / None"""
        t = ev.get("type")
        if t == "stream_event":
            e = ev.get("event") or {}
            if e.get("type") == "content_block_delta" and (e.get("delta") or {}).get("type") == "text_delta":
                return ("text", e["delta"]["text"])
            cb = e.get("content_block") or {}
            if e.get("type") == "content_block_start" and cb.get("type") in ("tool_use", "server_tool_use"):
                return ("tool", cb.get("name", ""))
        elif t == "result":
            if ev.get("is_error") or ev.get("subtype", "success") != "success":
                msg = ev.get("result") or ev.get("subtype") or "알 수 없는 오류"
                if "login" in str(msg).lower() or "auth" in str(msg).lower():
                    msg = "로그인이 필요해 — 보드에서 claude auth login"
                return ("done", str(msg))
            return ("done", None)
        return None

    def _cc_reader(self, proc):
        got_result = False
        for raw in proc.stdout:
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            self._cc_heard = True
            r = self._cc_parse(ev)
            if not r:
                continue
            if r[0] == "text":
                GLib.idle_add(self._ai_chunk, r[1])
            elif r[0] == "tool":
                GLib.idle_add(self._cc_tool_note, r[1])
            else:
                got_result = True
                if r[1] and not self._cc_ok_once:   # 처음부터 실패 → 메시지마다 부르는 방식으로 한 번 더
                    GLib.idle_add(self._cc_retry_oneshot)
                    break
                self._cc_ok_once = self._cc_ok_once or not r[1]
                GLib.idle_add(self._cc_turn_done, r[1])
        proc.wait()
        if self.ai_busy and not got_result:     # 답하기 전에 꺼짐 → 메시지마다 부르는 방식으로 다시
            GLib.idle_add(self._cc_died, proc.returncode)

    def _cc_tool_note(self, name):
        self.flash({"WebSearch": "검색 중…", "WebFetch": "웹 페이지 읽는 중…"}.get(name, "찾아보는 중…"), 8)
        return False

    def _cc_retry_oneshot(self):
        if self.ai_busy and not self._cc_oneshot:
            self._cc_fallback(self._cc_pending)
        return False

    def _cc_died(self, code):
        if not self.ai_busy:
            return False
        text = getattr(self, "_cc_pending", "")
        if text and not getattr(self, "_cc_oneshot", False):
            self._cc_fallback(text)
        else:
            self._ai_done(None, {}, f"Claude Code가 꺼졌어 (코드 {code}) — ~/microjournal/ai-cc.log 확인")
        return False

    def _cc_oneshot_run(self, text):
        err, got = None, False
        try:
            p = self._cc_popen(False)
            p.stdin.write(text.encode("utf-8"))
            p.stdin.close()
            for raw in p.stdout:
                try:
                    ev = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                r = self._cc_parse(ev)
                if r and r[0] == "text":
                    GLib.idle_add(self._ai_chunk, r[1])
                elif r and r[0] == "tool":
                    GLib.idle_add(self._cc_tool_note, r[1])
                elif r:
                    got, err = True, r[1]
            p.wait()
            if not got:
                err = f"Claude Code가 꺼졌어 (코드 {p.returncode}) — ~/microjournal/ai-cc.log 확인"
        except OSError as e:
            err = f"Claude Code를 못 켰어: {e}"
        GLib.idle_add(self._cc_turn_done, err)

    def _cc_turn_done(self, err):
        pend = getattr(self, "_ai_doc_pending", None)
        self._ai_doc_pending = None
        if pend and not err:
            try:
                pend[0].parent.mkdir(parents=True, exist_ok=True)
                pend[0].write_text(pend[1], encoding="utf-8")
            except OSError:
                pass
        if not err:
            st = self.state.get("ai") or {}
            if not st.get("started"):
                st["started"] = True
                save_json(STATE_PATH, self.state)
        self._cc_used = time.time()
        self._ai_done(None, {}, err)
        return False

    # ---------- 잠자기
    POWER_HELPER = "/usr/local/bin/mj-power"

    def sleep_device(self):
        if self.sleeping:
            return
        if not getattr(self, "ai_busy", False):
            self._cc_stop()
        self.save()
        self._flush_io()
        if self.prompt_bar.get_reveal_child():
            self.close_prompt()
        self.sleep_from = self.stack.get_visible_child_name()
        self.sleeping = True
        self.stack.set_visible_child_name("sleep")
        self.status_box.set_visible(False)     # 상태 줄도 숨겨서 바로 까맣게
        if self.backup_dirty and self.cfg["backup"].get("enabled") and self.cfg["backup"].get("periodic"):
            self.backup()                  # 와이파이 끄기 전에 올려 둔다
        self._sleep_wait = 0
        GLib.timeout_add(500, self._sleep_hw)

    def _sleep_hw(self):
        if not self.sleeping:
            return False
        if self.backup_running and self._sleep_wait < 60:   # 최대 30초 기다림
            self._sleep_wait += 1
            return True
        if not IS_MAC:
            self._spawn(["xset", "dpms", "force", "off"])
            if os.path.exists(self.POWER_HELPER):
                self._spawn(["sudo", "-n", self.POWER_HELPER, "sleep"])
        return False

    def wake(self):
        self.sleeping = False
        self.status_box.set_visible(True)
        if not IS_MAC:
            self._spawn(["xset", "dpms", "force", "on"])
            if os.path.exists(self.POWER_HELPER):
                self._spawn(["sudo", "-n", self.POWER_HELPER, "wake"])
            self.wifi["checked"] = 0
        back = getattr(self, "sleep_from", "editor")
        was_locked = back == "lock"
        if was_locked:
            back = self.lock_after
        if self.lock_enabled() and (was_locked or self.cfg.get("lock_on_wake", True)):
            self.show_lock("unlock", after=back if back in ("editor", "home", "menu", "ai") else "editor")
            return
        self.stack.set_visible_child_name(back if back in ("editor", "home", "menu", "ai") else "editor")
        if back == "home":
            self._render_home()
            self.home_box.grab_focus()
        elif back == "menu":
            self.listbox.grab_focus()
        elif back == "ai":
            self.ai_input.grab_focus()
        else:
            self.view.grab_focus()
        self.flash("다시 왔어", 1)

    @staticmethod
    def _spawn(cmd):
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def _on_preedit(self, _view, text):
        self.preedit = text or ""

    def _on_entry_preedit(self, _text, text):
        self.entry_preedit = text or ""

    LINUX_NAV = {"Left", "Right", "Up", "Down", "Home", "End", "Page_Up", "Page_Down", "ISO_Left_Tab",
                 "KP_Left", "KP_Right", "KP_Up", "KP_Down", "KP_Home", "KP_End"}
    COMMIT_KEYS = {"Return", "KP_Enter", "Tab", "ISO_Left_Tab", "space", "Left", "Right", "Up", "Down",
                   "Home", "End", "Page_Up", "Page_Down", "F13", "F14"}

    def _commit_preedit_if_needed(self, keyval, name):
        """macOS GTK에서 한글 조합 중에 문장부호·숫자·스페이스·Enter를 치면
        조합 중이던 마지막 글자가 사라지는 문제를 막는다.
        조합 중인 글자를 먼저 확정해서 넣은 뒤 키를 그대로 흘려보낸다."""
        if not IS_MAC:
            return
        in_view = bool(self.preedit) and self.view.has_focus()
        in_entry = bool(self.entry_preedit) and self.prompt_bar.get_reveal_child()
        if not (in_view or in_entry):
            return
        ch = chr(Gdk.keyval_to_unicode(keyval)) if Gdk.keyval_to_unicode(keyval) else ""
        # 한글 자모 키(ㄱ, ㅏ …)와 영문자는 조합에 쓰이므로 건드리지 않는다.
        # 확정이 필요한 건 ASCII 문장부호·숫자와 Enter·스페이스·방향키뿐.
        is_punct = bool(ch) and ch.isascii() and ch.isprintable() and not ch.isalpha() and ch != " "
        if name not in self.COMMIT_KEYS and not is_punct:
            return
        if in_entry and not in_view:
            # 입력 줄(제목·찾기·이름 바꾸기)에서도 똑같이 확정
            e = self.prompt_entry
            pending = self.entry_preedit
            buf = e.get_buffer()
            before = buf.get_char_count()
            e.reset_im_context()
            self.entry_preedit = ""
            if buf.get_char_count() == before:
                buf.insert_at_cursor(pending)
            return
        pending = self.preedit
        before = self.buffer.get_char_count()
        self.view.reset_im_context()          # 입력기가 스스로 확정하면 그대로 둔다
        self.preedit = ""
        if self.buffer.get_char_count() == before:
            self.buffer.insert_at_cursor(pending)  # 확정 없이 버려졌으면 직접 넣는다

    # 리눅스(IBus 한글 + GTK 4.6, 우분투 22.04)에서는 입력기가 조합을 끝낸 뒤 넘겨주는 키
    # (백스페이스·Delete·스페이스)가 가끔 사라진다. 이 키들은 입력기를 거치지 않고 직접 처리한다.
    def _linux_target(self):
        """지금 글자가 들어가는 칸 (TextView, 조합 중인 글자). 없으면 (None, "")."""
        if self.prompt_bar.get_reveal_child():
            v = self.prompt_entry
            return (v, self.entry_preedit) if v.has_focus() else (None, "")
        if self.stack.get_visible_child_name() == "editor" and self.view.has_focus():
            return self.view, self.preedit
        if self.stack.get_visible_child_name() == "ai" and self.ai_input.has_focus():
            return self.ai_input, self.ai_preedit
        if self.stack.get_visible_child_name() == "typing" and self.ty_input.has_focus():
            return self.ty_input, self.ty_preedit
        return None, ""

    def _linux_commit(self, view, pending):
        """조합 중인 글자를 확정한다 (입력기가 버리면 직접 넣는다)."""
        buf = view.get_buffer()
        before = buf.get_char_count()
        view.reset_im_context()
        if view is self.view:
            self.preedit = ""
        elif view is getattr(self, "ai_input", None):
            self.ai_preedit = ""
        elif view is getattr(self, "ty_input", None):
            self.ty_preedit = ""
        else:
            self.entry_preedit = ""
        if buf.get_char_count() == before:
            buf.insert_interactive_at_cursor(pending, -1, view.get_editable())

    def _linux_move(self, view, name, ctrl, shift):
        """글 화면의 방향키·Home·End·PgUp/Dn을 입력기를 거치지 않고 직접 처리한다."""
        M = Gtk.MovementStep
        table = {"Left": (M.VISUAL_POSITIONS, -1), "Right": (M.VISUAL_POSITIONS, 1),
                 "Up": (M.DISPLAY_LINES, -1), "Down": (M.DISPLAY_LINES, 1),
                 "Home": (M.DISPLAY_LINE_ENDS, -1), "End": (M.DISPLAY_LINE_ENDS, 1),
                 "Page_Up": (M.PAGES, -1), "Page_Down": (M.PAGES, 1)}
        if name not in table:
            return False
        step, n = table[name]
        if ctrl:
            step = {M.VISUAL_POSITIONS: M.WORDS, M.DISPLAY_LINES: M.PARAGRAPHS,
                    M.DISPLAY_LINE_ENDS: M.BUFFER_ENDS}.get(step, step)
        view.emit("move-cursor", step, n, shift)
        return True

    def _linux_delete(self, name):
        if IS_MAC:
            return False
        view, pre = self._linux_target()
        if view is None or pre:
            return False                      # 조합 중이면 입력기가 자모를 지운다
        buf = view.get_buffer()
        ed = view.get_editable()
        if buf.get_has_selection():
            buf.delete_selection(True, ed)
        else:
            a = buf.get_iter_at_mark(buf.get_insert())
            b = a.copy()
            ok = b.backward_cursor_position() if name == "BackSpace" else b.forward_cursor_position()
            if ok:
                buf.begin_user_action()
                buf.delete_interactive(b, a, ed)
                buf.end_user_action()
        view.scroll_mark_onscreen(buf.get_insert())
        return True

    def _linux_space(self):
        return self._linux_insert(" ")

    def _linux_insert(self, ch):
        """조합 중인 글자를 확정하고 ch를 직접 넣는다 (스페이스·숫자·문장부호).
        한글 자판에서 이런 키를 입력기에 맡기면 조합 뒤에 넘겨주다가 가끔 사라진다."""
        if IS_MAC:
            return False
        view, pre = self._linux_target()
        if view is None:
            return False
        buf = view.get_buffer()
        ed = view.get_editable()
        buf.begin_user_action()
        if pre:
            self._linux_commit(view, pre)
        if buf.get_has_selection():
            buf.delete_selection(True, ed)
        buf.insert_interactive_at_cursor(ch, -1, ed)
        buf.end_user_action()
        view.scroll_mark_onscreen(buf.get_insert())
        return True

    @staticmethod
    def _plain_symbol(keyval):
        """한글 조합에 안 쓰이는 ASCII 문장부호·숫자면 그 글자, 아니면 ''."""
        u = Gdk.keyval_to_unicode(keyval)
        ch = chr(u) if u else ""
        if ch and ch.isascii() and ch.isprintable() and not ch.isalpha() and ch != " ":
            return ch
        return ""

    # 한글 자판 상태에서 Ctrl+키를 누르면 'ㅠ'(Hangul_YU)처럼 한글 이름으로 들어온다 → 같은 자리 영문으로 바꾼다
    HANGUL_LATIN = {
        "Hangul_Pieub": "q", "Hangul_SsangPieub": "q", "Hangul_Jieuj": "w", "Hangul_SsangJieuj": "w",
        "Hangul_Dikeud": "e", "Hangul_SsangDikeud": "e", "Hangul_Kiyeog": "r", "Hangul_SsangKiyeog": "r",
        "Hangul_Sios": "t", "Hangul_SsangSios": "t", "Hangul_YO": "y", "Hangul_YEO": "u", "Hangul_YA": "i",
        "Hangul_AE": "o", "Hangul_YAE": "o", "Hangul_E": "p", "Hangul_YE": "p",
        "Hangul_Mieum": "a", "Hangul_Nieun": "s", "Hangul_Ieung": "d", "Hangul_Rieul": "f",
        "Hangul_Hieuh": "g", "Hangul_O": "h", "Hangul_EO": "j", "Hangul_A": "k", "Hangul_I": "l",
        "Hangul_Khieuq": "z", "Hangul_Tieut": "x", "Hangul_Cieuc": "c", "Hangul_Phieuf": "v",
        "Hangul_YU": "b", "Hangul_U": "n", "Hangul_EU": "m"}

    def _on_key(self, _ctl, keyval, _code, mods):
        ctrl = bool(mods & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(mods & Gdk.ModifierType.SHIFT_MASK)
        name = key_name(keyval)
        if ctrl and name.startswith("Hangul"):
            name = self.HANGUL_LATIN.get(name, name)
        self.last_input = time.time()
        if not name and self.f15_down is not None:
            return True     # 노브를 누르고 있는 동안 들어오는 이름 없는 반복 키
        if name in self.NAV_KEYS:
            GLib.idle_add(self._follow_bold)      # 키가 처리되어 커서가 옮겨진 뒤에 본다
        if name == "F15":
            # 노브 누르기: 짧게 = Esc, 길게(0.8초) = 잠자기, 아주 길게(3초) = 전원 끄기 — 뗄 때 판단.
            # X는 누르고 있으면 '뗌+누름'을 반복해서 보내므로(자동 반복) 짧은 틈은 계속 누름으로 본다.
            if self._f15_rel_timer:
                GLib.source_remove(self._f15_rel_timer)
                self._f15_rel_timer = None
            if self.f15_down is None:
                if self.sleeping:
                    self.f15_down = "slept"     # 깨우기만 하고, 떼도 메뉴가 열리지 않게
                    self.wake()
                    return True
                self.f15_down = time.time()
                self._f15_stage = 0
                GLib.timeout_add(self.cfg.get("sleep_hold_ms", 800), self._f15_hold_check, self.f15_down, 1)
                GLib.timeout_add(self.cfg.get("off_hold_ms", 3000), self._f15_hold_check, self.f15_down, 2)
            return True
        if self.sleeping:
            self.wake()
            return True
        if self.stack.get_visible_child_name() == "boot":
            self._boot_finish()
            return True
        if self.stack.get_visible_child_name() == "lock":
            return self._lock_key(name, keyval)
        if self.stack.get_visible_child_name() == "help" and name in ("Left", "Right"):
            self.show_help(getattr(self, "help_tab", 0) + (1 if name == "Right" else -1))
            return True
        if self.stack.get_visible_child_name() == "help":
            back = getattr(self, "help_from", "editor")
            self.stack.set_visible_child_name(back)
            if back == "editor":
                self.view.grab_focus()
            elif back == "home":
                self.home_box.grab_focus()
            else:
                self.listbox.grab_focus()
            return True
        if name == "F12" or (ctrl and name in ("j", "J")):
            self.toggle_ai()
            return True
        if ctrl and not shift and name in ("r", "R") and not self.sleeping and \
                self.stack.get_visible_child_name() not in ("lock", "sleep", "boot"):
            self.toggle_sprint()                   # 스프린트는 어느 화면에서나 켜고 끈다
            return True
        if ctrl and name in ("g", "G") and not self.sleeping and self.stack.get_visible_child_name() not in ("lock", "sleep"):
            self.quick_memo()
            return True
        in_home_now = self.stack.get_visible_child_name() == "home" and getattr(self, "home_mode", "home") == "home"
        if name == "F1" or (ctrl and name in ("slash", "question", "h", "H", "Hangul_O")) or (
                in_home_now and not ctrl and name in ("question", "h", "H", "Hangul_O")):
            # 단축키 보기: 첫 화면에서는 H 하나, 어디서나 Ctrl+H (노브 키보드는 ?가 Shift를 같이 눌러야 해서 불편했다)
            self.show_help()
            return True
        if not ctrl:
            self._commit_preedit_if_needed(keyval, name)
        if not ctrl and name in ("BackSpace", "Delete") and self._linux_delete(name):
            return True
        if not IS_MAC and name in self.LINUX_NAV:
            view, pre = self._linux_target()
            if view is not None and pre:
                self._linux_commit(view, pre)   # 조합 중인 글자를 먼저 확정하고 커서를 옮긴다 (글자가 사라지지 않게)
            if view is self.view and self._linux_move(self.view, name, ctrl, shift):
                return True                   # 방향키도 직접 옮긴다 (입력기가 방향키를 삼키는 경우가 있어서)
            if (view is getattr(self, "ai_input", None) and self._ai_text()
                    and name in ("Left", "Right", "Home", "End") and self._linux_move(view, name, ctrl, shift)):
                return True
        if not ctrl and not shift and name == "space" and self._linux_space():
            return True                       # Shift+Space는 한/영 전환이라 입력기에 맡긴다
        if not ctrl and not (mods & Gdk.ModifierType.ALT_MASK):
            sym = self._plain_symbol(keyval)
            if sym and self._linux_insert(sym):
                return True                   # 숫자·문장부호도 직접 넣는다 (한글 상태에서 사라지는 문제)
        if (not ctrl and name in ("Return", "KP_Enter") and not self.prompt_bar.get_reveal_child()
                and self._linux_target()[0] is self.view and self._linux_insert("\n")):
            return True                       # 엔터도 같은 이유로 직접 줄을 바꾼다
        if (not ctrl and not shift and name == "Tab" and not self.prompt_bar.get_reveal_child()
                and self._linux_target()[0] is self.view and self._linux_insert("\t")):
            return True                       # 탭도 직접 (시나리오: 인물명 뒤 탭 → 대사 칸)
        if self.stack.get_visible_child_name() == "ai":
            return self._ai_key(name, ctrl, shift)
        if self.stack.get_visible_child_name() == "typing":
            return self._ty_key(name, ctrl, shift)

        # 입력 줄이 열려 있으면 Esc만 가로챈다
        if self.prompt_bar.get_reveal_child():
            if name == "Escape":
                self.close_prompt()
                return True
            if name in ("Return", "KP_Enter") and self.prompt_entry.has_focus():
                self._on_prompt_activate(self.prompt_entry)
                return True
            if name in ("Tab", "ISO_Left_Tab"):
                return True
            return False

        in_menu = self.stack.get_visible_child_name() == "menu"
        in_home = self.stack.get_visible_child_name() == "home"

        if in_home and not ctrl:
            return self._home_key(name)
        if name in ("Escape", "F15") or (ctrl and not shift and name in ("o", "O")):
            if in_home:
                self.close_home()
            elif in_menu and self.menu_back in ("home", "settings"):
                self.show_home(self.menu_back)
            elif in_menu:
                self.close_menu()
            else:
                self.show_home()
            return True
        if name == "F16" or (ctrl and name in ("i", "I")):
            self.state["info_mode"] = (self.state.get("info_mode", 0) + 1) % (len(self.INFO_MODES) + 1)
            self._update_status()
            return True
        if ctrl and shift and name in ("f", "F"):
            # 모든 글에서 찾기는 폴더·목록 화면에서도 된다
            self.open_prompt("모든 글에서 찾기", "", self._global_search)
            return True
        if in_menu:
            if name in ("Delete", "BackSpace"):
                self._menu_delete()
                return True
            if name == "F2":
                self._menu_rename()
                return True
            if name in ("m", "M") and self.menu_mode and self.menu_mode[0] == "folder":
                it = self._selected_item()
                if it and it[1] == "open":
                    self.show_menu("moveto", it[2], back=self.menu_back)
                return True
            return False

        if name == "F13":
            self.move_scene(-1) if self.is_scenario() else self.move_paragraph(-1)
            return True
        if name == "F14":
            self.move_scene(1) if self.is_scenario() else self.move_paragraph(1)
            return True
        if not ctrl and self.is_scenario() and self.view.has_focus():
            # Tab은 가로채지 않는다. 입력기(IME)를 거쳐 평소처럼 들어온 뒤 _on_insert_text에서 바꿔친다.
            if name == "ISO_Left_Tab":
                return self.sc_shift_tab()
        if not ctrl:
            return False
        if shift and name in ("n", "N"):
            self.new_scenario()
            return True
        if name in ("n", "N"):
            self.new_file(self.current_folder())
            return True
        if name in ("m", "M"):
            self.toggle_mode()
            return True
        if name in ("l", "L"):
            self.show_menu("scenes")
            return True
        if name in ("e", "E"):
            self.show_menu("export")
            return True
        if shift and name in ("v", "V") and self.is_scenario():
            self.sc_extension("(V.O.)")
            return True
        if shift and name in ("o", "O") and self.is_scenario():
            self.sc_extension("(O.S.)")
            return True
        if shift and name in ("f", "F"):
            self.open_prompt("모든 글에서 찾기", "", self._global_search)
            return True
        if name in ("d", "D"):
            self.show_menu("pickline")
            return True
        if name in ("f", "F"):
            self.open_prompt("찾기", "", self._find)
            return True
        if name in ("equal", "plus", "KP_Add"):
            self.cfg["font_size"] = min(52, self.cfg["font_size"] + self._font_step())
            self._apply_style(); save_json(CONFIG_PATH, self.cfg)
            return True
        if name in ("minus", "KP_Subtract"):
            self.cfg["font_size"] = max(12, self.cfg["font_size"] - self._font_step())
            self._apply_style(); save_json(CONFIG_PATH, self.cfg)
            return True
        if name in ("t", "T"):
            self.cycle_theme()
            return True
        if shift and name in ("p", "P"):
            self.spell_add_word()
            return True
        if name in ("p", "P"):
            self.spell_check()
            return True
        if name in ("k", "K"):
            self.toggle_focus()
            return True
        if name in ("r", "R"):
            self.toggle_sprint()
            return True
        if not shift and name in ("z", "Z") and self.bold_undo:
            self.undo_bold()
            return True
        if name in ("y", "Y") or (shift and name in ("z", "Z")):
            if self.buffer.get_can_redo():
                self.buffer.redo()
            return True
        if name in ("s", "S"):
            self.save()
            return True
        if name in ("q", "Q"):
            self.quit_with_backup()
            return True
        if shift and name in ("b", "B"):
            self.save()
            self.backup(manual=True)
            return True
        if name in ("b", "B"):
            self.toggle_bold()
            return True
        if name.isdigit() and name != "0":
            idx = int(name) - 1
            if idx < len(self.cfg["folders"]):
                self.open_folder(self.cfg["folders"][idx])
            return True
        return False

    # ---------- 파일
    def current_folder(self):
        if self.current:
            return self.current.parent.name
        return self.cfg["folders"][0]

    def rel(self, path):
        return str(path.relative_to(DOCS))

    def folder_style(self, folder):
        # 예전 설정 파일에 없는 폴더는 기본값을 쓴다 (예: 트리트먼트)
        styles = {**DEFAULT_CONFIG["folder_style"], **(self.cfg.get("folder_style") or {})}
        return styles.get(folder, "")

    def new_file(self, folder):
        if folder == self.cfg.get("scenario_folder", "시나리오"):
            self.new_scenario()
            return
        self.save()
        style = self.folder_style(folder)
        if style == "title":
            if self.stack.get_visible_child_name() == "menu":
                self.close_menu()
            today = datetime.now().strftime("%y%m%d")
            self.open_prompt(f"새 글 · {folder} · 제목 (비워두면 {today})", "",
                             lambda title: self._create_file(folder, safe_title(title) or today))
            return
        if style == "date":
            # 일기: 파일 이름은 날짜만 (261127.txt). 오늘 것이 있으면 새로 만들지 않고 이어 쓴다.
            today = DOCS / folder / (datetime.now().strftime("%y%m%d") + ".txt")
            if today.exists():
                if self.stack.get_visible_child_name() == "menu":
                    self.close_menu()
                self.open_file(today)
                self.buffer.place_cursor(self.buffer.get_end_iter())
                self.view.scroll_to_mark(self.buffer.get_insert(), 0.1, False, 0, 0)
                self.flash(f"오늘 일기 이어 쓰기 · {today.stem}")
                return
            self._create_file(folder, today.stem)
            return
        if style == "lines":
            # 이름은 안 보이니 겹치지만 않게
            self._create_file(folder, datetime.now().strftime("%y%m%d-%H%M%S"), quiet=True)
            return
        self._create_file(folder, datetime.now().strftime("%Y-%m-%d_%H%M%S"))

    def _migrate_date_names(self):
        """날짜 폴더(일기)의 예전 이름 '261127 첫 문장.txt' · '2026-11-27_161528.txt' → '261127.txt' (한 번만)."""
        if self.state.get("date_names_v1"):
            return
        pat1 = re.compile(r"^(\d{6}) .+$")
        pat2 = re.compile(r"^20(\d{2})-(\d{2})-(\d{2})_\d{4,6}(_\d+)?$")
        for folder in self.cfg.get("folders", []):
            if self.folder_style(folder) != "date":
                continue
            for f in sorted((DOCS / folder).glob("*.txt")) if (DOCS / folder).is_dir() else []:
                m1, m2 = pat1.match(f.stem), pat2.match(f.stem)
                stem = m1.group(1) if m1 else ("".join(m2.groups()[:3]) if m2 else None)
                if not stem:
                    continue
                new = unique_path(f.with_name(stem + ".txt"))
                old_rel = f"{folder}/{f.name}"
                self._rename_job(f, new, HISTORY / old_rel, HISTORY / folder / new.name)
                new_rel = f"{folder}/{new.name}"
                for key in ("cursors", "modes", "locks"):
                    d = self.state.get(key, {})
                    if old_rel in d:
                        d[new_rel] = d.pop(old_rel)
                if self.state.get("last_file") == old_rel:
                    self.state["last_file"] = new_rel
        self.state["date_names_v1"] = True
        save_json(STATE_PATH, self.state)

    def _create_file(self, folder, stem, quiet=False):
        (DOCS / folder).mkdir(parents=True, exist_ok=True)
        path = unique_path(DOCS / folder / f"{stem}.txt")
        write_atomic(path, "")
        self.open_file(path)
        self.flash(f"새 대사" if quiet else f"새 글 · {folder} / {path.stem}")

    def open_file(self, path):
        self.save()
        self._flush_io()
        self._drop_if_empty(path)
        self._remember_cursor()
        self.loading = True
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            text = ""
        self.buffer.begin_irreversible_action()
        self._set_buffer_text(text)
        self.buffer.end_irreversible_action()
        self.bold_mode = False
        self.loading = False
        self.current = path
        self.dirty = False
        self.stats = None
        self.full_retag = True
        self.state["last_file"] = self.rel(path)
        save_json(STATE_PATH, self.state)
        off = self.state["cursors"].get(self.rel(path), len(text))
        it = self.buffer.get_iter_at_offset(min(off, self.buffer.get_char_count()))
        self.buffer.place_cursor(it)
        self.close_menu()
        self._refresh_cache()
        self.retag()
        GLib.idle_add(lambda: self.view.scroll_to_mark(self.buffer.get_insert(), 0.2, False, 0, 0) and False)
        self._schedule_view()
        self._update_status()

    def open_folder(self, folder):
        if self.folder_style(folder) == "lines":
            self.show_menu("folder", folder)   # 대사는 목록부터 보여준다
            return
        files = self.files_in(folder)
        if files:
            self.open_file(files[0])
        else:
            self.new_file(folder)

    @staticmethod
    def _short_when(ts):
        t = datetime.fromtimestamp(ts)
        today = date.today()
        if t.date() == today:
            return t.strftime("%H:%M")
        if (today - t.date()).days == 1:
            return "어제"
        return t.strftime("%m.%d") if t.year == today.year else t.strftime("%y.%m.%d")

    def _show_preview(self, idx):
        self.pv_timer = None
        if not self.pv_box.get_visible() or idx >= len(self.menu_items):
            return False
        _label, action, target = self.menu_items[idx]
        if action == "restore":
            self._show_snapshot(target)
            return False
        if action != "open":
            self.pv_title.set_text("새 글")
            self.pv_meta.set_text("")
            self.pv_body.set_text("Enter를 누르면 이 폴더에 새 글을 시작해.")
            return False
        st = target.stat()
        self.pv_title.set_text(target.stem)
        when = datetime.fromtimestamp(st.st_mtime).strftime("%m.%d %H:%M")
        self.pv_meta.set_text(f"{when} · {file_char_count(target):,}자")
        self.pv_body.set_text(file_head(target) or "(빈 글)")
        return False

    def _show_snapshot(self, snap):
        """이전 버전 목록: 고른 버전의 글을 오른쪽에 보여준다 (읽기만)."""
        try:
            text = snap.read_text(encoding="utf-8").replace("**", "")
        except OSError:
            text = ""
        when = datetime.strptime(snap.stem, "%Y%m%d-%H%M%S").strftime("%m.%d %H:%M")
        self.pv_title.set_text(f"{when} 버전")
        n = len(re.sub(r"\s", "", text))
        self.pv_meta.set_text(f"{n:,}자")
        self.pv_body.set_text(text.strip()[:1500] or "(빈 글)")

    IMPORT_EXT = (".docx", ".hwpx", ".txt", ".md", ".fountain", ".hwp")

    def _inbox_files(self):
        if not INBOX.exists():
            return []
        return [p for p in INBOX.rglob("*") if p.is_file() and p.suffix.lower() in self.IMPORT_EXT
                and "완료" not in p.relative_to(INBOX).parts and not p.name.startswith((".", "~$"))]

    def import_inbox(self):
        """가져오기 폴더의 원고를 바꿔서 넣는다. 하위 폴더 이름 = 넣을 폴더 (없으면 시나리오/생각)."""
        import mj_import as IM
        files = self._inbox_files()
        if not files:
            INBOX.mkdir(parents=True, exist_ok=True)
            self.flash(f"가져올 게 없어 · {INBOX} 에 docx·hwpx·txt를 넣어줘", 6)
            return
        self.save()
        self._flush_io()
        done, failed, last = [], [], None
        for f in files:
            rel = f.relative_to(INBOX)
            folder = rel.parts[0] if len(rel.parts) > 1 else None
            try:
                dest, _text, scen = IM.import_file(str(f), DOCS, folder)
            except Exception as ex:  # noqa: BLE001  (한 파일이 안 돼도 나머지는 계속)
                failed.append(f"{f.name}: {ex}")
                continue
            if scen:
                self.state["modes"][self.rel(dest)] = "scenario"
            if dest.parent.name not in self.cfg["folders"]:
                self.cfg["folders"].append(dest.parent.name)
                save_json(CONFIG_PATH, self.cfg)
            moved = unique_path(INBOX / "완료" / f.name)
            moved.parent.mkdir(parents=True, exist_ok=True)
            f.rename(moved)
            done.append(dest)
            last = dest
        save_json(STATE_PATH, self.state)
        msg = f"{len(done)}개 가져옴" + (" · " + ", ".join(f"{d.parent.name}/{d.stem}" for d in done[:3]) if done else "")
        if failed:
            msg += f" · {len(failed)}개 실패 ({failed[0][:50]})"
        if self.stack.get_visible_child_name() == "home":
            self._render_home()
        self.flash(msg, 8)
        return last

    def _move_file(self, path, folder):
        self.save()
        self._flush_io()
        dst = unique_path(DOCS / folder / path.name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        old_rel = self.rel(path)
        try:
            path.rename(dst)
            hs = HISTORY / old_rel
            if hs.exists():
                (HISTORY / self.rel(dst)).parent.mkdir(parents=True, exist_ok=True)
                hs.rename(HISTORY / self.rel(dst))
        except OSError as ex:
            self.flash(f"옮기기 실패: {ex}", 5)
            return
        for key in ("cursors", "modes", "locks"):
            d = self.state.get(key, {})
            if old_rel in d:
                d[self.rel(dst)] = d.pop(old_rel)
        if self.current == path:
            self.current = dst
            self.state["last_file"] = self.rel(dst)
            self._refresh_cache()
            self.full_retag = True
            self.retag()
        save_json(STATE_PATH, self.state)
        src_folder = path.parent.name
        if self.menu_back == "settings":
            self.show_home("settings")
        else:
            self.show_menu("folder", src_folder, back=self.menu_back)
        self.flash(f"옮김 → {folder}/{dst.stem}", 3)

    def _global_search(self, query):
        q = query.strip()
        if not q:
            return
        self.save()
        self._flush_io()
        ql, results = q.lower(), []
        files = [p for p in DOCS.rglob("*.txt")
                 if not any(part.startswith(".") for part in p.relative_to(DOCS).parts)]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files:
            try:
                raw = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            plain = "\n".join(SC.strip_bold(ln) for ln in raw.split("\n"))   # 화면과 같은 글자 위치
            low, start, hits = plain.lower(), 0, 0
            while hits < 3 and len(results) < 100:
                i = low.find(ql, start)
                if i < 0:
                    break
                a = max(0, i - 14)
                snip = plain[a:i + len(q) + 22].replace("\n", " ").replace("\t", " ")
                results.append((p, i, ("…" if a else "") + snip + "…"))
                start, hits = i + len(q), hits + 1
            if len(results) >= 100:
                break
        self.show_menu("search", (q, results))

    def _drop_if_empty(self, next_path=None):
        """아무것도 안 쓰고 떠난 빈 글은 남기지 않는다."""
        cur = self.current
        if not cur or cur == next_path or self._text().strip():
            return
        try:
            if cur.exists() and cur.stat().st_size == 0:
                cur.unlink()
        except OSError:
            return
        rel = self.rel(cur)
        self.state["cursors"].pop(rel, None)
        self.state["modes"].pop(rel, None)
        self.current = None

    def files_in(self, folder):
        d = DOCS / folder
        files = [p for p in d.glob("*.txt") if p.is_file()]
        return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)

    def _remember_cursor(self):
        if self.current:
            off = self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_offset()
            self.state["cursors"][self.rel(self.current)] = off

    def _on_changed(self, _buf):
        if self.loading:
            return
        self.dirty = True
        if self.session_start is None:
            self.session_start = time.time()
        if self.save_timer:
            GLib.source_remove(self.save_timer)
        self.save_timer = GLib.timeout_add(self.cfg["autosave_ms"], self._autosave)
        if self._keep_ok:                           # 타자를 멈췄을 때 한 번만 (치는 동안엔 아무것도 안 한다)
            if self._keep_timer:
                GLib.source_remove(self._keep_timer)
            self._keep_timer = GLib.timeout_add(700, self._keep_timeout)
        if self.is_scenario():
            if self.retag_timer:
                GLib.source_remove(self.retag_timer)
            self.retag_timer = GLib.timeout_add(250, self._retag_timeout)
            self._update_suggest()
        self._schedule_stats()
        self._schedule_view()
        self._update_status()

    def _autosave(self):
        self.save_timer = None
        self.save()
        return False

    def _text(self):
        """화면에 보이는 그대로의 글 (굵게 표시 ** 없음)."""
        s, e = self.buffer.get_bounds()
        return self.buffer.get_text(s, e, True)

    def _serialized(self):
        """파일에 쓸 글: 굵은 부분을 **…** 로 감싼다 (줄마다 따로 닫는다)."""
        it = self.buffer.get_start_iter()
        out = []
        while True:
            nxt = it.copy()
            if not nxt.forward_to_tag_toggle(self.tag_bold):
                nxt = self.buffer.get_end_iter()
            seg = self.buffer.get_text(it, nxt, True)
            if it.has_tag(self.tag_bold) and seg:
                seg = "\n".join(f"**{ln}**" if ln else "" for ln in seg.split("\n"))
            out.append(seg)
            if nxt.is_end():
                break
            it = nxt
        return "".join(out)

    def _set_buffer_text(self, text):
        """파일 글을 버퍼에 넣는다: **…** 는 기호를 빼고 굵게 칠한다."""
        self._keep_need_all = True                  # 다음 retag 때 낱말 지키기를 글 전체에 (불러올 때 한 번만)
        if "**" not in text:
            self.buffer.set_text(text)
            return
        lines = text.split("\n")
        plain, spans, off = [], [], 0
        for ln in lines:
            pieces = []
            for seg, b in SC.split_bold(ln):
                if b:
                    spans.append((off, off + len(seg)))
                pieces.append(seg)
                off += len(seg)
            plain.append("".join(pieces))
            off += 1
        self.buffer.set_text("\n".join(plain))
        for a, b in spans:
            self.buffer.apply_tag(self.tag_bold, self.buffer.get_iter_at_offset(a), self.buffer.get_iter_at_offset(b))

    def save(self):
        if not self.current or not self.dirty:
            return
        if self.is_scenario() and not self.preedit:
            self._sc_normalize_buffer()
        text = self._text()
        data = self._serialized()
        if self.is_scenario():
            self._refresh_cache_from(text)
        try:
            self.io.submit(self._write_job, self.current, data)
        except RuntimeError:          # 끄는 중이라 일꾼이 이미 멈췄으면 그 자리에서 쓴다
            self._write_job(self.current, data)
        self.dirty = False
        self._maybe_rename_from_title(text)
        self._remember_cursor()
        save_json(STATE_PATH, self.state)
        self.backup_dirty = True
        self._update_status()

    def _write_job(self, path, text):
        try:
            self._snapshot_if_due(path)
            write_atomic(path, text)
        except OSError as ex:
            GLib.idle_add(lambda: self.flash(f"저장 실패: {ex}", 8) and False)

    def _flush_io(self):
        """밀린 디스크 쓰기가 끝날 때까지 기다린다 (파일을 열거나 옮기기 전에)."""
        try:  # noqa
            self.io.submit(lambda: None).result(timeout=10)
        except Exception:
            pass

    def _maybe_rename_from_title(self, text):
        """자동 이름(날짜_시간) 파일은 첫 줄을 다 쓰면 그 제목으로 이름을 바꾼다.
        시나리오는 '제목:' 줄을 고치면 (그 줄에서 벗어났을 때) 파일 이름도 따라 바뀐다."""
        if "\n" not in text:
            return
        first = text.split("\n", 1)[0]
        m = SC.META_RE.match(first)
        is_title = bool(m and m.group(1) == "제목")
        if self.folder_style(self.current.parent.name) in ("title", "lines", "date"):
            return   # 제목을 따로 받는 폴더는 첫 줄로 이름을 바꾸지 않는다
        if not AUTO_NAME_RE.match(self.current.name) and not (is_title and self.is_scenario()):
            return
        if is_title:
            title = safe_title(m.group(2))
            if len(title) < 1:
                return
            if self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_line() == 0:
                return   # 아직 제목 줄을 쓰는 중
            stem = re.sub(r" \(\d+\)$", "", self.current.stem)
            if stem == title:
                return
            new = unique_path(self.current.with_name(f"{title}.txt"))
        else:
            title = safe_title(first, 20)
            if len(title) < 2:
                return
            stamp = datetime.fromtimestamp(self.current.stat().st_ctime).strftime("%y%m%d")
            new = unique_path(self.current.with_name(f"{stamp} {title}.txt"))
        old_rel = self.rel(self.current)
        try:
            self.io.submit(self._rename_job, self.current, new, HISTORY / old_rel, HISTORY / self.rel(new))
        except RuntimeError:
            self._rename_job(self.current, new, HISTORY / old_rel, HISTORY / self.rel(new))
        self.state["cursors"].pop(old_rel, None)
        if old_rel in self.state["modes"]:
            self.state["modes"][self.rel(new)] = self.state["modes"].pop(old_rel)
        self.current = new
        self.state["last_file"] = self.rel(new)

    @staticmethod
    def _rename_job(old, new, hist_old, hist_new):
        try:
            old.rename(new)
        except OSError:
            return
        if hist_old.exists():
            try:
                if hist_new.exists():   # 같은 이름의 예전 기록이 있으면 합친다
                    shutil.copytree(hist_old, hist_new, dirs_exist_ok=True)
                    shutil.rmtree(hist_old, ignore_errors=True)
                else:
                    hist_old.rename(hist_new)
            except OSError:
                pass

    def _snapshot_if_due(self, path):
        if not path.exists() or path.stat().st_size == 0:
            return
        hdir = HISTORY / self.rel(path)
        hdir.mkdir(parents=True, exist_ok=True)
        snaps = sorted(hdir.glob("*.txt"))
        if snaps and time.time() - snaps[-1].stat().st_mtime < HISTORY_INTERVAL:
            return
        shutil.copy2(path, hdir / (datetime.now().strftime("%Y%m%d-%H%M%S") + ".txt"))
        for old in snaps[: max(0, len(snaps) + 1 - self.cfg["history_keep"])]:
            old.unlink(missing_ok=True)

    # ---------- 이동
    def move_paragraph(self, direction):
        it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        text = self._text()
        off = it.get_offset()
        if direction > 0:
            m = re.compile(r"\n\s*\n(?=\S)").search(text, off)
            target = m.end() if m else len(text)
        else:
            starts = [m.end() for m in re.finditer(r"\n\s*\n(?=\S)", text[: max(0, off - 1)])]
            target = starts[-1] if starts else 0
        self.buffer.place_cursor(self.buffer.get_iter_at_offset(target))
        self.view.scroll_to_mark(self.buffer.get_insert(), 0.1, True, 0, 0.3)

    # ---------- 찾기
    def _find(self, query):
        if not query:
            return
        start = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        flags = Gtk.TextSearchFlags.CASE_INSENSITIVE
        found = start.forward_search(query, flags, None)
        if not found:
            found = self.buffer.get_start_iter().forward_search(query, flags, None)
            if found:
                self.flash("처음부터 다시 찾음")
        if found:
            a, b = found
            self.buffer.select_range(b, a)
            self.view.scroll_to_iter(a, 0.1, True, 0, 0.3)
            self.open_prompt("찾기", query, self._find)   # Enter로 다음 찾기
        else:
            self.flash(f"‘{query}’ 없음")

    # ---------- 입력 줄
    def open_prompt(self, label, text, cb):
        self.prompt_cb = cb
        self.prompt_label.set_text(label)
        self.prompt_entry.set_text(text)
        self.prompt_bar.set_reveal_child(True)
        self.prompt_entry.grab_focus()
        self.prompt_entry.set_position(-1)

    def _focus_page(self):
        page = self.stack.get_visible_child_name()
        if page == "menu":
            self.listbox.grab_focus()
        elif page == "home":
            self.home_box.grab_focus()
        elif page == "ai":
            self.ai_input.grab_focus()
        else:
            self.view.grab_focus()

    def close_prompt(self):
        self.prompt_bar.set_reveal_child(False)
        self.prompt_cb = None
        self._focus_page()

    def _on_prompt_activate(self, entry):
        cb, text = self.prompt_cb, entry.get_text().strip()
        self.prompt_bar.set_reveal_child(False)
        self.prompt_cb = None
        self._focus_page()
        if cb:
            cb(text)

    # ---------- 맞춤법 (Ctrl+P) — 누를 때만 hunspell을 잠깐 띄워 검사하고 바로 끝낸다 (평소엔 아무것도 안 돈다)
    SPELL_DICT = Path.home() / ".config" / "microjournal" / "spell_words.txt"     # 내가 추가한 낱말

    def spell_check(self):
        if self.stack.get_visible_child_name() != "editor" or not self.current:
            return
        if getattr(self, "_spell_hits", None) and self._spell_text == self._text():
            self._spell_next()                     # 이미 검사했고 글이 그대로면 다음 오타로
            return
        exe = shutil.which("hunspell")
        if not exe or not any(Path(d, "ko_KR.dic").exists() for d in ("/usr/share/hunspell", "/usr/share/myspell")):
            self.flash("맞춤법 사전이 없어 · 보드에서: sudo apt install hunspell hunspell-ko", 8)
            return
        text = self._text()
        self.flash("맞춤법 보는 중…", 20)
        skip = set()
        if self.is_scenario():                      # 인물 이름은 오타로 안 친다
            for ln in text.split("\n"):
                if "\t" in ln:
                    skip.add(re.sub(r"\(.*?\)", "", ln.split("\t", 1)[0]).strip())

        def work():
            words, err = set(), None
            try:
                self.SPELL_DICT.parent.mkdir(parents=True, exist_ok=True)
                self.SPELL_DICT.touch(exist_ok=True)
                r = subprocess.run([exe, "-d", "ko_KR", "-i", "utf-8", "-p", str(self.SPELL_DICT), "-l"],
                                   input=text, capture_output=True, text=True, timeout=60)
                words = {w.strip() for w in r.stdout.splitlines() if w.strip()}
            except (OSError, subprocess.TimeoutExpired) as ex:
                err = str(ex)
            GLib.idle_add(done, words, err)

        def done(words, err):
            if err:
                self.flash(f"맞춤법 검사 실패: {err[:50]}", 5)
                return False
            words = {w for w in words if len(w) >= 2 and re.search(r"[가-힣]", w) and w not in skip
                     and not any(w.startswith(n) for n in skip if n)}
            self._spell_mark(words, text)
            return False
        threading.Thread(target=work, daemon=True).start()

    def _spell_mark(self, words, text):
        s, e = self.buffer.get_bounds()
        self.buffer.remove_tag(self.tag_spell, s, e)
        hits = []
        if words:
            pat = re.compile(r"(?<![가-힣A-Za-z0-9])(" + "|".join(sorted(map(re.escape, words), key=len, reverse=True))
                             + r")(?![가-힣A-Za-z0-9])")
            for m in pat.finditer(text):
                a = self.buffer.get_iter_at_offset(m.start())
                z = self.buffer.get_iter_at_offset(m.end())
                self.buffer.apply_tag(self.tag_spell, a, z)
                hits.append(m.start())
        self._spell_hits, self._spell_text, self._spell_idx = hits, text, -1
        if not hits:
            self.flash("오타 후보 없음", 3)
            return
        self.flash(f"오타 후보 {len(hits)}곳 · Ctrl+P 다음 · Ctrl+Shift+P 사전에 추가", 6)
        self._spell_next()

    def _spell_next(self):
        hits = self._spell_hits
        cur = self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_offset()
        nxt = next((h for h in hits if h > cur), hits[0])
        it = self.buffer.get_iter_at_offset(nxt)
        self.buffer.place_cursor(it)
        self.view.scroll_to_mark(self.buffer.get_insert(), 0.2, False, 0, 0)
        self.flash(f"오타 후보 {hits.index(nxt) + 1}/{len(hits)} · Ctrl+P 다음 · Ctrl+Shift+P 사전에 추가", 6)

    def spell_add_word(self):
        """커서가 놓인 밑줄 낱말을 내 사전에 넣고 밑줄을 지운다 (이름·신조어용)."""
        it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        if not it.has_tag(self.tag_spell):
            self.flash("밑줄 친 낱말 위에서 눌러줘", 3)
            return
        a, z = it.copy(), it.copy()
        if not a.starts_tag(self.tag_spell):
            a.backward_to_tag_toggle(self.tag_spell)
        z.forward_to_tag_toggle(self.tag_spell)
        word = self.buffer.get_text(a, z, True).strip()
        if not word:
            return
        try:
            self.SPELL_DICT.parent.mkdir(parents=True, exist_ok=True)
            with open(self.SPELL_DICT, "a", encoding="utf-8") as f:
                f.write(word + "\n")
        except OSError:
            pass
        text = self._text()
        for m in re.finditer(re.escape(word), text):
            self.buffer.remove_tag(self.tag_spell, self.buffer.get_iter_at_offset(m.start()),
                                   self.buffer.get_iter_at_offset(m.end()))
        self._spell_hits = [h for h in self._spell_hits if text[h:h + len(word)] != word]
        self.flash(f"사전에 넣음 · {word}", 3)

    # ---------- 어디서든 메모 한 줄 (Ctrl+G) → 생각 폴더의 「빠른 메모」에 쌓인다
    def quick_memo(self):
        if self.prompt_bar.get_reveal_child():
            return
        folder = self.cfg.get("memo_folder", "생각")
        self.open_prompt(f"메모 한 줄 → {folder}", "", self._quick_memo_save)

    def _quick_memo_save(self, text):
        if not text:
            return
        folder = self.cfg.get("memo_folder", "생각")
        path = DOCS / folder / "빠른 메모.txt"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            old = path.read_text(encoding="utf-8") if path.exists() else ""
            if old and not old.endswith("\n"):
                old += "\n"
            write_atomic(path, old + f"{datetime.now():%m-%d %H:%M}  {text}\n")
        except OSError as ex:
            self.flash(f"메모 저장 실패: {ex}", 5)
            return
        if self.current == path:                   # 그 파일을 열어 둔 채면 화면도 새로
            self.open_file(path)
        self.backup_dirty = True
        self.flash(f"메모함 · {folder}/빠른 메모", 3)

    # ---------- 메뉴
    def show_menu(self, mode, arg=None, back=None):
        if mode == "main":
            self.show_home("settings")
            return
        self.save()
        self._flush_io()
        if self.stack.get_visible_child_name() == "home":
            back = "settings" if self.home_mode == "settings" else "home"
        if back is not None or self.stack.get_visible_child_name() != "menu":
            self.menu_back = back
        self.menu_mode = (mode, arg)
        self.pending_delete = None
        items = []   # (라벨, 동작, 대상)
        folders = self.cfg["folders"]
        if mode == "main":
            title = "설정"
            if self.current:
                items.append((f"―― 이 글 · {self.current.stem} ――", None, None))
                if self.is_scenario():
                    items.append(("   씬 목록 · 등장인물   Ctrl+L", "scenes", None))
                items.append(("   내보내기 (PDF · 워드)   Ctrl+E", "export", None))
                mode_lbl = "시나리오 모드 끄기" if self.is_scenario() else "시나리오 모드로 쓰기"
                items.append((f"   {mode_lbl}   Ctrl+M", "togglemode", None))
                items.append(("   이전 버전 보기", "history", None))
            items.append(("―― 연결 ――", None, None))
            items.append((f"   와이파이  ({self.wifi_label()})", "wifi", None))
            items.append((f"   구글 드라이브에 지금 올리기  ({self.backup_label()})   Ctrl+Shift+B", "backup", None))
            items.append(("―― 기기 ――", None, None))
            mins = self.cfg.get("auto_sleep_min", 15)
            items.append((f"   지금 잠자기  (노브 길게 누르기 · {mins}분 동안 안 쓰면 자동)" if mins
                          else "   지금 잠자기  (노브 길게 누르기)", "sleep", None))
            items.append(("―― 화면 ――", None, None))
            theme = self.cfg["themes"][self.cfg["theme"]]["name"]
            items.append((f"   테마  {theme}   Ctrl+T", "theme", None))
            items.append((f"   글꼴  {self.actual_font()}", "fonts", None))
            items.append((f"   글자 크기  {self.cfg['font_size']}px   (Ctrl + / Ctrl -)", None, None))
            items.append(("―― 정리 ――", None, None))
            items.append(("   ＋ 새 폴더 만들기", "newfolder", None))
            items.append(("   휴지통", "trash", None))
            hint = "↑↓ 고르기 · Enter 열기 · Esc 뒤로"
        elif mode == "wifi":
            title = "와이파이"
            if IS_MAC:
                items.append(("맥에서는 시스템 설정에서 연결해. 이 메뉴는 기기에서 쓰는 거야.", None, None))
            elif not shutil.which("nmcli"):
                items.append(("NetworkManager(nmcli)가 없어. 설치 스크립트를 먼저 돌려줘.", None, None))
            elif arg is None:
                items.append(("주변 와이파이 찾는 중…", None, None))
                threading.Thread(target=self._wifi_scan, daemon=True).start()
            else:
                on = arg.get("radio", True)
                items.append((f"   와이파이 {'끄기 (배터리 아끼기)' if on else '켜기'}", "wifi_radio", not on))
                if on and not arg["nets"]:
                    items.append(("잡히는 와이파이가 없어", None, None))
                for net in arg["nets"]:
                    bars = "▂▄▆█"[:max(1, min(4, net["signal"] // 25 + 1))]
                    lock = "  잠금" if net["secure"] else ""
                    mark = "▸ " if net["active"] else "   "
                    items.append((f"{mark}{net['ssid']}   {bars} {net['signal']}{lock}", "wifi_join", net))
            hint = "Enter 연결 · Esc 뒤로"
        elif mode == "folder":
            title = f"{arg}"
            style = self.folder_style(arg)
            if style == "lines":
                items.append(("＋ 새 대사", "new", arg))
                for p in self.files_in(arg):
                    pv = file_preview(p)
                    if pv:
                        items.append((f"  {pv}", "open", p))
                hint = "Enter 고치기 · Delete 휴지통으로 · Esc 닫기"
            else:
                items.append(("＋ 새 글", "new", arg))
                for p in self.files_in(arg):
                    items.append((f"{p.stem}    {self._short_when(p.stat().st_mtime)}", "open", p))
                hint = "Enter 열기 · F2 이름 · M 옮기기 · Delete 휴지통 · Esc 닫기"
        elif mode == "history":
            title = f"이전 버전 · {self.current.stem if self.current else ''}"
            hdir = HISTORY / self.rel(self.current) if self.current else None
            snaps = sorted(hdir.glob("*.txt"), reverse=True) if hdir and hdir.exists() else []
            if not snaps:
                items.append(("보관된 이전 버전이 없음 (5분마다 자동 보관)", None, None))
            for s in snaps:
                t = datetime.strptime(s.stem, "%Y%m%d-%H%M%S").strftime("%Y.%m.%d %H:%M")
                n = file_char_count(s)
                items.append((f"{t}  ·  {n:,}자", "restore", s))
            hint = "Enter 이 버전으로 되돌리기 (지금 내용도 보관됨) · Esc 닫기"
        elif mode == "fonts" and arg is None and self._font_cache is None:
            title = "글꼴 · 한글이 되는 글꼴만"
            items.append(("글꼴 찾는 중… (처음 한 번만 조금 걸려)", None, None))
            hint = "Esc 뒤로"
            threading.Thread(target=self._scan_fonts_bg, daemon=True).start()
        elif mode == "fonts":
            title = "글꼴 · 한글이 되는 글꼴만"
            self.font_before = self.cfg["font"]
            cur = self.actual_font()
            fams = list(self._font_cache or [])
            fams.sort(key=lambda f: (f != cur, f.lower()))
            for f in fams:
                items.append((("▸ " if f == cur else "   ") + f, "font", f))
            if not fams:
                items.append(("한글 글꼴을 찾지 못함", None, None))
            hint = "↑↓ 고르면 바로 미리보기 · Enter 이 글꼴로 · Esc 원래대로"
        elif mode == "pickline":
            title = "대사 꺼내 쓰기"
            folders = [f for f in self.cfg["folders"] if self.folder_style(f) == "lines"]
            for f in folders:
                for p in self.files_in(f):
                    pv = file_preview(p, 60)
                    if pv:
                        items.append((f"  {pv}", "insertline", p))
            if not items:
                items.append(("대사 폴더가 비어 있어", None, None))
            hint = "Enter 지금 줄에 넣기 · Esc 닫기"
        elif mode == "moveto":
            title = f"옮기기 · {arg.stem}"
            for f in self.cfg["folders"]:
                if f != arg.parent.name:
                    items.append((f"   {f}", "moveto", (arg, f)))
            hint = "Enter 이 폴더로 옮기기 · Esc 취소"
        elif mode == "search":
            q, results = arg
            title = f"‘{q}’ · {len(results)}곳" + (" (100곳까지)" if len(results) >= 100 else "")
            for path, off, snip in results:
                where = path.parent.name if self.folder_style(path.parent.name) == "lines" else f"{path.parent.name}/{path.stem}"
                items.append((f"{where}  ·  {snip}", "gopos", (path, off, len(q))))
            if not results:
                items.append(("못 찾았어", None, None))
            hint = "Enter 그 자리로 · Esc 닫기"
        elif mode == "scenes":
            text = self._text()
            title = f"씬 목록 · {self.current.stem if self.current else ''}"
            sc = SC.scenes(text)
            if not sc:
                items.append(("씬이 없음. 빈 줄에서 Tab을 누르면 씬 헤딩이 생겨", None, None))
            lines_all = text.split("\n")
            for idx, (line_no, n, head) in enumerate(sc):
                stop = sc[idx + 1][0] if idx + 1 < len(sc) else len(lines_all)
                memo = next((SC.note_text(ln) for ln in lines_all[line_no + 1:stop] if SC.is_note(ln)), "")
                items.append((f"S#{n}  {head}" + (f"   — {memo}" if memo else ""), "goline", line_no))
            chars = SC.characters(text)
            if chars:
                items.append(("―― 등장인물 (대사 수 · 첫 등장) ――", None, None))
                first_line = {n: ln for ln, n, _ in sc}
                for nm, (cnt, first) in sorted(chars.items(), key=lambda kv: -kv[1][0]):
                    items.append((f"   {nm}   대사 {cnt} · S#{first}", "goline", first_line.get(first, 0)))
            hint = "Enter 그 씬으로 · Esc 닫기"
        elif mode == "export":
            title = "내보내기"
            kind = "시나리오" if self.is_scenario() else "일반 글"
            font = self.export_font()
            items.append((f"PDF로 내보내기  ({kind})", "export_pdf", None))
            items.append((f"워드(.docx)로 내보내기  ({kind})", "export_docx", None))
            if self.is_scenario():
                items.append((f"   표지  {'넣음' if self.cfg['export_title_page'] else '안 넣음'}", "toggle_title", None))
            items.append((f"   쪽 번호  {'넣음' if self.cfg['export_page_numbers'] else '안 넣음'}", "toggle_pnum", None))
            items.append((f"   내보내기 글꼴: {font}  (config.json의 export_font)", None, None))
            hint = f"저장 위치: {EXPORTS} · Esc 닫기"
        elif mode == "pilsa":
            title = "필사할 글 고르기"
            (DOCS / "필사").mkdir(parents=True, exist_ok=True)
            docs = [p for p in DOCS.rglob("*.txt") if not any(part.startswith(".") for part in p.relative_to(DOCS).parts)]
            docs.sort(key=lambda p: (p.parent.name != "필사", -p.stat().st_mtime))
            marks = self.state.setdefault("typing", {}).setdefault("pilsa", {})
            if not docs:
                items.append(("글이 없어 · 「필사」 폴더에 옮겨 칠 글을 넣어 줘", None, None))
            for p in docs[:200]:
                rel = str(p.relative_to(DOCS))
                try:
                    size = max(1, len(p.read_text(encoding="utf-8")))
                except OSError:
                    continue
                pct = min(100, marks.get(rel, 0) * 100 // size)
                items.append((f"{p.parent.name} / {p.stem}    {pct}%" if pct else f"{p.parent.name} / {p.stem}", "pilsa_open", p))
            hint = "Enter 시작 (전에 친 곳부터) · 블랙베리 앱의 「필사」 폴더에 붙여 넣으면 동기화로 여기 나와 · Esc 뒤로"
        elif mode == "keymap":
            title = "키보드 배열"
            vils = sorted(KEYMAPS.glob("*.vil"), key=lambda p: p.stat().st_mtime, reverse=True) if KEYMAPS.exists() else []
            if not vils:
                items.append(("배열 파일이 없어 · 소프트웨어 업데이트를 하면 받아 와", None, None))
            cur = self.state.get("keymap")
            for p in vils:
                mark = "▸ " if p.stem == cur else "   "
                items.append((f"{mark}{p.stem}    {self._short_when(p.stat().st_mtime)}", "keymap_apply", p))
            hint = f"Enter 키보드에 쓰기 · 파일 위치: {KEYMAPS} · Esc 뒤로"
        elif mode == "trash":
            title = "휴지통"
            files = sorted(TRASH.glob("*/*.txt"), key=lambda p: p.stat().st_mtime, reverse=True) if TRASH.exists() else []
            if not files:
                items.append(("비어 있음", None, None))
            for p in files:
                items.append((f"{p.parent.name} / {p.stem}", "untrash", p))
            hint = "Enter 되살리기 · Esc 닫기"
        else:
            return
        self._fill_menu(title, items, hint)

    def _fill_menu(self, title, items, hint):
        mode = self.menu_mode[0] if self.menu_mode else ""
        show_pv = (mode == "folder" and self.folder_style(self.menu_mode[1]) != "lines") or mode == "history"
        self.pv_box.set_visible(show_pv)
        self.pv_body.set_lines(9 if mode == "history" else 7)
        self.menu_scroll.set_hexpand(not show_pv)
        self.menu_scroll.set_size_request(self.S(400) if show_pv else -1, -1)
        if show_pv and mode == "folder":
            title = f"{title}   {sum(1 for it in items if it[1] == 'open')}편"
        if self.menu_back in ("home", "settings"):
            hint = hint.replace("Esc 닫기", "Esc 뒤로")
        self.menu_title.set_text(title)
        self.menu_hint.set_text(hint)
        self.menu_items = items
        while (row := self.listbox.get_row_at_index(0)) is not None:
            self.listbox.remove(row)
        first = None
        for label, action, _ in items:
            lab = Gtk.Label(label=label, xalign=0)
            lab.set_ellipsize(Pango.EllipsizeMode.END)
            row = Gtk.ListBoxRow()
            row.set_child(lab)
            if action is None:
                row.set_selectable(False)
                row.set_activatable(False)
                lab.add_css_class("mj-dim")
            elif first is None:
                first = row
            self.listbox.append(row)
        self.stack.set_visible_child_name("menu")
        if first:
            self.listbox.select_row(first)
            first.grab_focus()
        self._update_status()

    def close_menu(self):
        if getattr(self, "font_before", None) and self.menu_mode and self.menu_mode[0] == "fonts":
            self.cfg["font"] = self.font_before
            self._apply_style()
        self.font_before = None
        if self.stack.get_visible_child_name() == "menu":
            self.stack.set_visible_child_name("editor")
        self.view.grab_focus()

    def _selected_item(self):
        row = self.listbox.get_selected_row()
        if not row:
            return None
        return self.menu_items[row.get_index()]

    def _on_menu_activate(self, _lb, row):
        _label, action, target = self.menu_items[row.get_index()]
        self._do_action(action, target)

    def _do_action(self, action, target=None):
        if action == "new":
            self.new_file(target)
        elif action == "folder":
            self.show_menu("folder", target)
        elif action == "open":
            self.open_file(target)
        elif action == "newfolder":
            self.open_prompt("새 폴더 이름", "", self._create_folder)
        elif action == "history":
            self.show_menu("history")
        elif action == "trash":
            self.show_menu("trash")
        elif action == "lock":
            self.show_lock("set1")
        elif action == "theme":
            self.cycle_theme()
            self.show_menu("main")
        elif action == "fontsize":
            step = self._font_step()
            sizes = [step * k for k in range(1, 5)] if step >= 10 else list(range(18, 40, step))
            cur = self.cfg["font_size"]
            bigger = [z for z in sizes if z > cur]
            self.cfg["font_size"] = bigger[0] if bigger else sizes[0]
            save_json(CONFIG_PATH, self.cfg)
            self._apply_style()
            self.show_menu("main")
        elif action == "insertline":
            text = target.read_text(encoding="utf-8", errors="ignore").replace("**", "")
            text = " ".join(ln.strip() for ln in text.splitlines() if ln.strip())
            self.close_menu()
            self.buffer.insert_at_cursor(text)
            self.flash("대사 넣음", 1)
        elif action == "moveto":
            self._move_file(*target)
        elif action == "movecur":
            if self.current:
                self.show_menu("moveto", self.current, back="settings")
        elif action == "gopos":
            path, off, ln = target
            self.open_file(path)
            bi = self.buffer.get_iter_at_offset
            self.buffer.select_range(bi(off + ln), bi(off))
            self.view.scroll_to_iter(bi(off), 0.1, True, 0, 0.4)
        elif action in ("streakmin", "streakrest"):
            sc = self._streak_cfg()
            key, opts = ("min_chars", [1, 30, 100, 300]) if action == "streakmin" else ("rests_per_month", [0, 1, 2, 3])
            sc[key] = opts[(opts.index(sc[key]) + 1) % len(opts)] if sc[key] in opts else opts[1]
            self.cfg["streak"] = sc
            save_json(CONFIG_PATH, self.cfg)
            self.show_menu("main")
        elif action == "goal":
            opts = [0, 500, 1000, 2000, 3000, 5000]
            cur = self.cfg.get("daily_goal", 0)
            self.cfg["daily_goal"] = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else 0
            save_json(CONFIG_PATH, self.cfg)
            self.show_menu("main")
        elif action == "sprintlen":
            opts = [10, 15, 25, 45, 60]
            cur = self.cfg.get("sprint_min", 25)
            self.cfg["sprint_min"] = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else 25
            save_json(CONFIG_PATH, self.cfg)
            self.show_menu("main")
        elif action == "sprint":
            self.close_home()
            self.toggle_sprint()
        elif action == "typewriter":
            self.toggle_typewriter()
            self.show_menu("main")
        elif action == "bglevel":
            steps = self.BG_STEPS
            cur = float(self.cfg.get("bg_level", 0.0))
            nxt = next((x for x in steps if x > cur + 0.001), steps[0])
            self.cfg["bg_level"] = nxt
            save_json(CONFIG_PATH, self.cfg)
            self._apply_style()
            GLib.timeout_add_seconds(2, self._splash_refresh)
            self.show_menu("main")
        elif action == "colorlevel":
            steps = [0.45, 0.52, 0.62, 0.72, 0.85, 1.0]
            cur = float(self.cfg.get("color_level", 0.62))
            nxt = next((x for x in steps if x > cur + 0.005), steps[0])
            self.cfg["color_level"] = nxt
            save_json(CONFIG_PATH, self.cfg)
            self._apply_style()
            GLib.timeout_add_seconds(2, self._splash_refresh)
            self.show_menu("main")
        elif action == "smartpunct":
            self.cfg["smart_punct"] = not self.cfg.get("smart_punct", True)
            save_json(CONFIG_PATH, self.cfg)
            self.flash("문장부호 자동 " + ("켬" if self.cfg["smart_punct"] else "끔"))
            self.show_menu("main")
        elif action == "focus":
            self.toggle_focus()
            self.show_menu("main")
        elif action == "autosleep":
            opts = [5, 15, 30, 0]
            cur = self.cfg.get("auto_sleep_min", 15)
            self.cfg["auto_sleep_min"] = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else 15
            save_json(CONFIG_PATH, self.cfg)
            self.show_menu("main")
        elif action == "fonts":
            self.show_menu("fonts")
        elif action == "backup":
            self.close_menu()
            self.save()
            self.backup(manual=True)
        elif action == "import":
            self.import_inbox()
        elif action == "poweroff":
            self.power_off()
        elif action == "sleep":
            self.sleep_device()
        elif action == "wifi":
            self.show_menu("wifi", back=self.menu_back)
        elif action == "wifi_radio":
            self._wifi_run(["nmcli", "radio", "wifi", "on" if target else "off"],
                           "와이파이 켬" if target else "와이파이 끔", rescan=True)
        elif action == "wifi_join":
            net = target
            if net["active"]:
                self.flash(f"이미 연결됨 · {net['ssid']}")
            elif net["known"] or not net["secure"]:
                self._wifi_run(["nmcli", "--wait", "20", "dev", "wifi", "connect", net["ssid"]],
                               f"연결됨 · {net['ssid']}")
            else:
                self.open_prompt(f"{net['ssid']} 비밀번호", "", lambda pw: self._wifi_run(
                    ["nmcli", "--wait", "20", "dev", "wifi", "connect", net["ssid"], "password", pw],
                    f"연결됨 · {net['ssid']}"))
        elif action == "newscenario":
            self.new_scenario()
        elif action == "scenes":
            self.show_menu("scenes")
        elif action == "export":
            self.show_menu("export")
        elif action == "togglemode":
            self.toggle_mode()
            self.show_menu("main")
        elif action == "goline":
            self.close_menu()
            it = self.buffer.get_iter_at_line(target)
            it = it[1] if isinstance(it, tuple) else it
            self.buffer.place_cursor(it)
            self.view.scroll_to_mark(self.buffer.get_insert(), 0.05, True, 0, 0.15)
        elif action in ("export_pdf", "export_docx"):
            self.do_export("pdf" if action == "export_pdf" else "docx")
        elif action == "toggle_title":
            self.cfg["export_title_page"] = not self.cfg["export_title_page"]
            save_json(CONFIG_PATH, self.cfg)
            self.show_menu("export")
        elif action == "toggle_pnum":
            self.cfg["export_page_numbers"] = not self.cfg["export_page_numbers"]
            save_json(CONFIG_PATH, self.cfg)
            self.show_menu("export")
        elif action == "font":
            self.set_font(target, save=True)
            self.font_before = None
            self.show_menu("main")
            self.flash("글꼴: " + target)
        elif action == "restore":
            self._restore_version(target)
        elif action == "untrash":
            self._untrash(target)
        elif action == "update":
            self.software_update()
        elif action == "rollback":
            self.software_rollback()
        elif action == "keymap":
            self.show_menu("keymap", back=self.menu_back)
        elif action in ("ty_drill", "ty_word"):
            self.open_typing(action[3:])
        elif action == "ty_pilsa":
            self.show_menu("pilsa", back=self.menu_back)
        elif action == "pilsa_open":
            self.open_typing("pilsa", target)
        elif action == "terminal":
            self.open_terminal()
        elif action == "keymap_apply":
            self.keymap_apply(target)

    def _menu_delete(self):
        item = self._selected_item()
        if not item or item[1] != "open":
            return
        path = item[2]
        if self.pending_delete != path:
            self.pending_delete = path
            self.menu_hint.set_text(f"‘{path.stem}’을 휴지통으로 옮기려면 Delete를 한 번 더")
            return
        dest = unique_path(TRASH / path.parent.name / path.name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), dest)
        os.utime(dest)
        was_current = self.current == path
        if was_current:
            self.current, self.dirty = None, False
        folder = path.parent.name
        if was_current:
            self.open_folder(folder)
        self.show_menu("folder", folder)
        self.flash("휴지통으로 옮김")

    def _menu_rename(self):
        item = self._selected_item()
        if not item or item[1] != "open":
            return
        path = item[2]

        def do(name):
            name = safe_title(name, 60)
            if not name:
                return
            new = unique_path(path.with_name(name + ".txt"))
            path.rename(new)
            if self.current == path:
                self.current = new
                self.state["last_file"] = self.rel(new)
            self.show_menu("folder", path.parent.name)

        self.open_prompt("새 이름", path.stem, do)

    def _create_folder(self, name):
        name = safe_title(name, 20)
        if not name or name in self.cfg["folders"]:
            return
        (DOCS / name).mkdir(parents=True, exist_ok=True)
        self.cfg["folders"].append(name)
        save_json(CONFIG_PATH, self.cfg)
        self.show_menu("main")

    def _restore_version(self, snap):
        if not self.current:
            return
        text = snap.read_text(encoding="utf-8")
        # 지금 내용을 먼저 보관
        hdir = HISTORY / self.rel(self.current)
        hdir.mkdir(parents=True, exist_ok=True)
        write_atomic(hdir / (datetime.now().strftime("%Y%m%d-%H%M%S") + ".txt"), self._serialized())
        self._set_buffer_text(text)
        self.save()
        self.close_menu()
        self.flash("이전 버전으로 되돌림")

    def _untrash(self, path):
        folder = path.parent.name
        (DOCS / folder).mkdir(parents=True, exist_ok=True)
        if folder not in self.cfg["folders"]:
            self.cfg["folders"].append(folder)
            save_json(CONFIG_PATH, self.cfg)
        dest = unique_path(DOCS / folder / path.name)
        shutil.move(str(path), dest)
        self.open_file(dest)
        self.flash("되살림")

    # ---------- 구글 드라이브 백업 (rclone)
    @staticmethod
    def rclone_exe():
        exe = shutil.which("rclone")
        if exe:
            return exe
        for cand in ("/opt/homebrew/bin/rclone", "/usr/local/bin/rclone", "/usr/bin/rclone"):
            if os.path.exists(cand):
                return cand
        return None

    def backup_label(self):
        if self.backup_running:
            return "올리는 중…"
        last = self.state.get("last_backup")
        if not last:
            return "아직 안 함"
        t = datetime.fromtimestamp(last)
        when = t.strftime("%H:%M") if t.date() == date.today() else t.strftime("%m/%d %H:%M")
        return f"마지막 {when}"

    def _backup_tick(self):
        b = self.cfg["backup"]
        if (b.get("enabled") and b.get("periodic") and self.backup_dirty and not self.backup_running
                and time.time() - self.last_backup_try >= b.get("interval_min", 10) * 60):
            self.save()
            self.backup()
        return True

    def backup(self, manual=False, pull=False):
        """pull=True: 켤 때 받아오기만 (워드 사본·내보내기는 건너뛰고 글만 양방향으로 맞춘다)"""
        b = self.cfg["backup"]
        if self.backup_running:
            return
        if not b.get("enabled") and not manual:
            return
        exe = self.rclone_exe()
        if not exe:
            if manual:
                self.flash("rclone이 없어. README의 '구글 드라이브 백업' 참고", 6)
            return
        remote = b.get("remote", "gdrive:microjournal").rstrip("/")
        self.backup_running = True
        self.last_backup_try = time.time()
        self.backup_dirty = False
        if manual:
            self.flash("구글 드라이브에 올리는 중…", 30)
        docx_jobs = None
        if b.get("docx_copies", True) and not pull:
            docx_jobs = {
                "font": self.export_font(),
                "title_page": self.cfg["export_title_page"],
                "page_numbers": self.cfg["export_page_numbers"],
                "files": [(p, self.is_scenario_path(p)) for p in DOCS.rglob("*.txt")
                          if not any(part.startswith(".") for part in p.relative_to(DOCS).parts)],
            }
        threading.Thread(target=self._backup_worker, args=(exe, remote, manual, docx_jobs, pull), daemon=True).start()
        self._refresh_backup_label()

    @staticmethod
    def _build_docx_mirror(jobs):
        """바뀐 글만 워드로 다시 만든다. 원본이 사라진 워드 사본은 지운다."""
        # 워드 서식(만드는 방법)이 바뀌면 전부 새로 만든다
        stamp = DOCX_MIRROR / ".format"
        DOCX_MIRROR.mkdir(parents=True, exist_ok=True)
        rebuild = not stamp.exists() or stamp.read_text().strip() != DOCX_FORMAT
        want = set()
        for src, scen in jobs["files"]:
            rel = src.relative_to(DOCS).with_suffix(".docx")
            dst = DOCX_MIRROR / rel
            want.add(dst)
            try:
                if not rebuild and dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                text = src.read_text(encoding="utf-8")
                tmp = dst.with_name(dst.name + ".tmp")
                if scen:
                    title = SC.meta_of(text).get("제목") or src.stem
                    SC.export_docx(text, str(tmp), jobs["font"], jobs["title_page"], jobs["page_numbers"], title)
                else:
                    SC.export_docx_prose(text, str(tmp), jobs["font"], jobs["page_numbers"])
                os.replace(tmp, dst)
            except Exception:
                continue   # 한 파일이 실패해도 백업은 계속
        stamp.write_text(DOCX_FORMAT)
        if DOCX_MIRROR.exists():
            for f in DOCX_MIRROR.rglob("*.docx"):
                if f not in want:
                    try:
                        f.unlink()
                    except OSError:
                        pass

    def bisync_ok(self, exe):
        """rclone 1.66 이상이면 양방향 동기화. 그보다 오래된 버전(apt 기본)은 예전처럼 올리기만."""
        if self._bisync_ver is None:
            try:
                r = subprocess.run([exe, "version"], capture_output=True, text=True, timeout=15)
                m = re.search(r"v(\d+)\.(\d+)", r.stdout)
                self._bisync_ver = bool(m) and (int(m.group(1)), int(m.group(2))) >= (1, 66)
            except (OSError, subprocess.TimeoutExpired):
                return False
        return self._bisync_ver

    def _bisync_cmd(self, exe, remote, stamp, common, resync):
        cmd = [exe, "bisync", str(DOCS), f"{remote}/documents",
               "--resilient", "--recover", "--max-lock", "2m", "--force",
               # 양쪽에서 같은 글을 고쳤으면 둘 다 남긴다: 새 쪽이 원래 이름, 다른 쪽은 '글.다른기기1.txt'
               "--conflict-resolve", "newer", "--conflict-loser", "num",
               "--conflict-suffix", "다른기기", "--suffix-keep-extension",
               # 덮어쓰거나 지운 건 바로 사라지지 않게: 드라이브는 '지난 파일/날짜', 기기는 ~/microjournal/.sync_old/날짜
               "--backup-dir1", str(HOME / ".sync_old" / stamp),
               "--backup-dir2", f"{remote}/지난 파일/{stamp}"] + common
        if resync:
            cmd.append("--resync")
        return cmd

    def _backup_worker(self, exe, remote, manual, docx_jobs=None, pull=False):
        try:
            self.io.submit(lambda: None).result(timeout=30)   # 쓰던 파일이 다 저장된 뒤에 올린다
        except Exception:
            pass
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        common = ["--exclude", ".*", "--exclude", ".*/**", "--contimeout", "10s", "--timeout", "30s",
                  "--retries", "3", "--low-level-retries", "10", "--tpslimit", "4"]
        jobs = []
        two_way = self.bisync_ok(exe)
        resync = two_way and self.state.get("bisync_remote") != remote   # 처음 한 번은 양쪽을 합치기만 한다
        if two_way:
            jobs.append(self._bisync_cmd(exe, remote, stamp, common, resync))
        elif pull:
            GLib.idle_add(self._backup_done, "", manual, False)
            return
        else:
            # rclone이 옛 버전이면 올리기만 한다. 드라이브 폴더는 블랙베리와 같이 쓰니까
            # 여기 없는 글을 지우면(sync) 블랙베리 글이 사라진다 → 지우지 않는 copy. 덮어쓴 건 '지난 파일/날짜'로
            jobs.append([exe, "copy", str(DOCS), f"{remote}/documents",
                         "--backup-dir", f"{remote}/지난 파일/{stamp}"] + common)
        if EXPORTS.exists() and not pull:
            jobs.append([exe, "copy", str(EXPORTS), f"{remote}/exports"] + common)
        if docx_jobs:
            self._build_docx_mirror(docx_jobs)
            jobs.append([exe, "sync", str(DOCX_MIRROR), f"{remote}/docx", "--exclude", "*.tmp"] + common)
        # 백업은 가장 낮은 우선순위로: 올리는 동안에도 타이핑이 밀리지 않게
        prefix = []
        if shutil.which("nice"):
            prefix += ["nice", "-n", "19"]
        if not IS_MAC and shutil.which("ionice"):
            prefix += ["ionice", "-c", "3"]
        jobs = [prefix + cmd for cmd in jobs]
        err = ""
        synced = False
        for cmd in jobs:
            try:
                # 기기(오렌지파이)에서는 첫 백업 때 워드 사본이 한꺼번에 올라가서 오래 걸린다.
                # 평소엔 넉넉히 15분, 끄기 직전 백업만 짧게 기다린다.
                r = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=180 if self.quitting else 900)
            except subprocess.TimeoutExpired:
                err = "시간 초과"
                break
            except OSError as ex:
                err = str(ex)
                break
            if r.returncode != 0 and "bisync" in cmd and "--resync" not in cmd and "--resync" in r.stderr:
                # 동기화 기록이 꼬였으면 한 번만 다시 합친다 (지우지는 않고 양쪽을 모으기만)
                try:
                    r = subprocess.run(cmd + ["--resync"], capture_output=True, text=True,
                                       timeout=180 if self.quitting else 900)
                except (OSError, subprocess.TimeoutExpired) as ex:
                    err = str(ex) or "시간 초과"
                    break
            if r.returncode != 0:
                err = self._rclone_error(r.stderr)
                break
            if "bisync" in cmd:
                synced = True
                self.state["bisync_remote"] = remote
        GLib.idle_add(self._backup_done, err, manual, synced)

    @staticmethod
    def _rclone_error(stderr):
        low = stderr.lower()
        if "ratelimitexceeded" in low or "userratelimit" in low or "quota" in low:
            return "구글 요청 한도 초과 (잠시 뒤 자동으로 다시 시도)"
        if "didn't find section in config file" in low or "not found in config" in low:
            return "드라이브 연결 설정이 없어 (gdrive_setup.sh)"
        if "no such host" in low or "dial tcp" in low or "network is unreachable" in low or "timeout" in low:
            return "인터넷 연결 없음"
        if "invalid_grant" in low or "token" in low and "expired" in low:
            return "구글 로그인이 만료됨 (gdrive_setup.sh 다시)"
        lines = [ln for ln in stderr.strip().splitlines() if ln.strip()]
        return lines[-1][-80:] if lines else "알 수 없는 오류"

    def _backup_done(self, err, manual, synced=False):
        self.backup_running = False
        if synced:
            self._after_pull()
        if err:
            self.backup_dirty = True       # 다음 기회에 다시
            if manual or self.quitting:
                self.flash(f"백업 실패: {err}", 6)
        else:
            self.state["last_backup"] = time.time()
            save_json(STATE_PATH, self.state)
            if manual or self.quitting:
                self.flash("구글 드라이브에 올림", 3)
        if self.quitting:
            GLib.timeout_add(600 if not err else 1500, self._really_quit)
        self._update_status()
        self._refresh_backup_label()
        return False

    def _boot_pull(self):
        """켤 때: 와이파이를 잠깐 켜서 다른 기기에서 쓴 글을 받아온다. 원래 꺼져 있었으면 다시 끈다."""
        exe = self.rclone_exe()
        if not exe or self.quitting:
            return False

        def work():
            was_off = False
            try:
                r = subprocess.run(["nmcli", "radio", "wifi"], capture_output=True, text=True, timeout=5)
                was_off = "enabled" not in r.stdout
            except (OSError, subprocess.TimeoutExpired):
                pass
            if not self.bisync_ok(exe):
                return
            self._pull_wifi_off = was_off
            GLib.idle_add(lambda: self._wifi_up_then(self._boot_pull_go) and False)
        threading.Thread(target=work, daemon=True).start()
        return False

    def _boot_pull_go(self, connected):
        if connected and not self.quitting:
            self.save()
            self.backup(pull=True)
            GLib.timeout_add(1000, self._boot_pull_wifi_back)
        else:
            self._boot_pull_wifi_back()
        return False

    def _boot_pull_wifi_back(self):
        if self.backup_running:
            return True
        if getattr(self, "_pull_wifi_off", False) and not self.quitting:
            self._pull_wifi_off = False
            self._spawn(["nmcli", "radio", "wifi", "off"])
            self.wifi["checked"] = 0
        return False

    def _after_pull(self):
        """받아온 글이 지금 열린 글이면 다시 읽는다 (그 사이 고친 게 없을 때만)."""
        try:
            self._refresh_cache()
        except Exception:                         # noqa: BLE001
            pass
        cur = self.current
        if not cur:
            return
        if not cur.exists():
            return
        if self.dirty:
            return                                # 쓰는 중이면 내 글이 이긴다. 다음 동기화 때 올라간다
        try:
            disk = cur.read_text(encoding="utf-8")
        except OSError:
            return
        if disk != self._serialized():
            self.dirty = False
            self.open_file(cur)
            self.flash("다른 기기에서 고친 내용을 받아왔어", 4)

    def _refresh_backup_label(self):
        """설정 화면이나 메뉴가 열려 있으면 '올리는 중…'을 지금 상태로 바꾼다."""
        try:
            name = self.stack.get_visible_child_name()
            if name == "home" and self.home_mode == "settings":
                self.show_home("settings")
            elif name == "menu" and self.menu_mode and self.menu_mode[0] == "main":
                self.show_menu("main", back=self.menu_back)
        except Exception:
            pass

    def quit_with_backup(self):
        self.save()
        b = self.cfg["backup"]
        if (self.backup_dirty and b.get("enabled") and b.get("on_quit", True)
                and self.rclone_exe() and not self.quitting):
            self.quitting = True
            if not self.backup_running:
                self.backup()
            self.flash("끄기 전에 구글 드라이브에 올리는 중…", 25)
            GLib.timeout_add_seconds(20, self._really_quit)
            return
        self._really_quit()

    def _really_quit(self):
        self.io.shutdown(wait=True)
        self.get_application().quit()
        return False

    # ---------- 첫 화면 (A안: 이어 쓰기 + 폴더 칸)
    FOLDER_HINTS = {"title": "제목 또는 날짜", "lines": "한 줄 메모", "date": "이름은 날짜만 · 하루 한 편"}

    def _folder_hint(self, folder):
        if folder == self.cfg.get("scenario_folder", "시나리오"):
            return "제목 · 작가"
        return self.FOLDER_HINTS.get(self.folder_style(folder), "첫 줄이 제목")

    def show_home(self, mode="home"):
        if (getattr(self, "font_before", None) and self.stack.get_visible_child_name() == "menu"
                and self.menu_mode and self.menu_mode[0] == "fonts"):
            self.cfg["font"] = self.font_before      # 미리보기만 하고 나가면 원래 글꼴로
            self.font_before = None
            self._apply_style()
        self.save()
        self._flush_io()
        if self.prompt_bar.get_reveal_child():
            self.close_prompt()
        prev_key = getattr(self, "settings_key", None)
        self.home_mode = mode
        self._home_shown_at = time.time()
        self.home_sel = 0
        if mode == "new" and self.current:
            cur = self.current.parent.name
            if cur in self.cfg["folders"]:
                self.home_sel = self.cfg["folders"].index(cur)
        self.wifi_label()          # 와이파이 상태가 오래됐으면 뒤에서 다시 확인
        self._render_home()
        if mode == "settings" and prev_key:
            # 테마·글꼴을 바꾸고 돌아와도 그 자리에 그대로
            for i, e in enumerate(self.home_entries):
                if e["act"] == prev_key:
                    self.home_sel = i
                    break
            self._home_highlight()
        self.stack.set_visible_child_name("home")
        self.home_box.grab_focus()
        self._update_status()

    def close_home(self):
        self.stack.set_visible_child_name("editor")
        self.view.grab_focus()
        self._schedule_view()
        self._update_status()

    def _render_home(self):
        while (child := self.home_box.get_first_child()) is not None:
            self.home_box.remove(child)
        S = self.S
        self.home_entries = []
        folders = self.cfg["folders"]
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=S(26))
        outer.set_vexpand(True)
        outer.set_valign(Gtk.Align.CENTER)
        self.home_box.append(outer)
        if self.home_mode == "settings":
            self._render_settings(outer)
            return
        if self.home_mode == "home":
            self._diary_backfill()
            self._home_info = self._streak_info()
            self._home_nchars = None

        outer.set_valign(Gtk.Align.FILL)
        outer.set_spacing(0)
        outer.add_css_class("mj-pip")
        if self.home_mode == "home":
            self.home_tab = 0
            outer.append(self._pip_tabs(["쓰기", "AI", "설정"], 0, store=True))
            if self.current:
                self.home_entries.append({"act": "resume", "arg": None, "name": "이어 쓰기",
                                          "val": self.current.parent.name})
        else:
            outer.append(self._pip_tabs(["새 글"], 0, "어디에 쓸까?"))
        for f in folders:
            if self.home_mode == "home":
                n = len(self.files_in(f))
                val = f"{n}"
            else:
                val = ""
            self.home_entries.append({"act": "folder" if self.home_mode == "home" else "newin", "arg": f,
                                      "name": f, "val": val})
        body = Gtk.Box(spacing=S(42))
        body.set_vexpand(True)
        body.append(self._pip_list(self.home_entries))
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=S(4))
        panel.set_hexpand(True)
        self.home_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=S(4))
        panel.append(self.home_panel)
        if self.home_mode == "home":
            panel.append(self._home_panel_bottom())
        body.append(panel)
        outer.append(body)
        if self.home_mode == "home":
            outer.append(self._pip_foot(["←→ 탭", "Enter 열기", "N 새 글", "H 단축키"],
                                        [f"W 와이파이 {'꺼짐' if self.wifi_label() == '꺼짐' else '켬'}"]))
        else:
            outer.append(self._pip_foot([f"1~{min(9, len(folders))} 바로 고르기", "Enter 여기에 쓰기"], ["Esc 뒤로"]))
        self._home_highlight()

    # ---------- 핍보이 스타일 조각들 ----------
    def _draw_scanlines(self, _area, cr, w, h):
        if self.cfg.get("pip_scanlines", 0.22) <= 0 or self._theme().get("bg", "#000000").lower() > "#888888":
            return                                     # 밝은 종이 테마엔 주사선을 안 긋는다
        cr.set_source_rgba(0, 0, 0, self.cfg.get("pip_scanlines", 0.22))
        step = max(3, self.S(3))
        y = 2
        while y < h:
            cr.rectangle(0, y, w, 1)
            y += step
        cr.fill()

    def _pip_tabs(self, names, on, brand="", store=False):
        S = self.S
        bar = Gtk.Box()
        bar.add_css_class("mj-tabbar")
        labels = []
        self._last_tab_labels = labels
        if store:                        # 첫 화면 탭만 기억해 두고 ←→ 때 테두리를 옮긴다
            self._tab_labels = labels
        for i, nm in enumerate(names):
            if i:
                g = Gtk.Label()
                g.set_size_request(S(30), -1)
                g.add_css_class("mj-tabline")
                bar.append(g)
            lb = Gtk.Label(label=nm)
            lb.add_css_class("mj-tab")
            if i == on:
                lb.add_css_class("on")
            lb.set_valign(Gtk.Align.END)
            bar.append(lb)
            labels.append(lb)
        fill = Gtk.Label(label=" ".join(self.LOGO) if store else "", xalign=1)   # 첫 화면에만 로고 한 줄
        fill.set_hexpand(True)
        fill.set_valign(Gtk.Align.FILL)
        fill.set_yalign(0.2)
        fill.add_css_class("mj-tabline")
        fill.add_css_class("mj-brand")
        bar.append(fill)
        return bar

    def _pip_list(self, entries):
        S = self.S
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        col.set_size_request(S(470), -1)
        col.set_hexpand(False)
        for e in entries:
            line = Gtk.Box()
            arrow = Gtk.Label(label="", xalign=0)
            arrow.add_css_class("mj-arrow")
            row = Gtk.Box(spacing=S(10))
            row.add_css_class("mj-prow")
            row.set_hexpand(True)
            a = Gtk.Label(label=e["name"], xalign=0)
            a.set_hexpand(True)
            a.set_ellipsize(Pango.EllipsizeMode.END)
            b = Gtk.Label(label=e.get("val", ""), xalign=1)
            b.set_ellipsize(Pango.EllipsizeMode.END)
            b.set_max_width_chars(14)
            row.append(a)
            row.append(b)
            line.append(arrow)
            line.append(row)
            col.append(line)
            e["w"], e["arrow"] = row, arrow
        return col

    def _ai_set_keys(self, keys):
        self._ai_foot = (tuple(keys), ())
        self.ai_hint.set_text(" · ".join(keys))
        if self.stack.get_visible_child_name() == "ai":
            self._update_status()

    def _pip_foot(self, left, right):
        """화면별 키 안내: 따로 줄을 만들지 않고 맨 아래 상태줄 칸으로 넣는다 (한 줄로 깔끔하게)."""
        self._foot = (tuple(left), tuple(right))
        self._set_status_keys(self._foot)
        return Gtk.Box()

    def _set_status_keys(self, foot):
        if getattr(self, "_keys_shown", None) == foot:
            return
        self._keys_shown = foot
        box = self.st_keys
        while (c := box.get_first_child()) is not None:
            box.remove(c)
        left, right = foot if foot else ((), ())
        for t in left:
            lb = Gtk.Label(label=t)
            lb.add_css_class("mj-seg")
            box.append(lb)
        self._set_status_right(right)
        box.set_visible(bool(left))

    def _set_status_right(self, right):
        box = self.st_keys_right
        while (c := box.get_first_child()) is not None:
            box.remove(c)
        for t in right:
            lb = Gtk.Label(label=t)
            lb.add_css_class("mj-seg")
            lb.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(lb)
        box.set_visible(bool(right))

    def _pip_kv(self, k, v):
        row = Gtk.Box()
        row.add_css_class("mj-pkv")
        a = Gtk.Label(label=k, xalign=0)
        a.add_css_class("k")
        a.set_hexpand(True)
        b = Gtk.Label(label=v, xalign=1)
        b.set_ellipsize(Pango.EllipsizeMode.START)
        row.append(a)
        row.append(b)
        return row

    def _pip_clear(self, box):
        while (child := box.get_first_child()) is not None:
            box.remove(child)

    def _pip_label(self, text, cls, wrap=False):
        lb = Gtk.Label(label=text, xalign=0)
        lb.add_css_class(cls)
        if wrap:
            lb.set_wrap(True)
            lb.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            try:                     # 낱말 중간에서 줄 바꾸지 않게
                al = Pango.AttrList()
                raw = text.encode("utf-8")
                for m in re.finditer(rb"\S{2,24}", raw):
                    a = Pango.attr_allow_breaks_new(False)
                    a.start_index, a.end_index = m.start(), m.end()
                    al.insert(a)
                lb.set_attributes(al)
            except (AttributeError, TypeError):
                pass
        else:
            lb.set_ellipsize(Pango.EllipsizeMode.END)
        return lb

    def _home_panel_fill(self):
        """첫 화면 오른쪽: 고른 줄의 자세한 내용 + 연속 기록."""
        box = getattr(self, "home_panel", None)
        if box is None or not self.home_entries:
            return
        self._pip_clear(box)
        S = self.S
        e = self.home_entries[self.home_sel % len(self.home_entries)]
        tab = getattr(self, "home_tab", 0) if self.home_mode == "home" else 0
        if tab == 1:
            box.append(self._pip_label("AI", "mj-pk"))
            box.append(self._pip_label(self._ai_engine().get("name", "AI"), "mj-pbig"))
            try:
                chats = sorted(self.AI_DIR.glob("*.txt"), key=lambda q: q.stat().st_mtime, reverse=True)
            except OSError:
                chats = []
            box.append(self._pip_kv("최근 대화", chats[0].stem if chats else "없음"))
            return
        if tab == 2:
            box.append(self._pip_label("설정", "mj-pk"))
            box.append(self._pip_label("설정", "mj-pbig"))
            box.append(self._pip_kv("테마 · 글꼴", f"{self._theme().get('name', '')} · {self.actual_font()}"))
            return
        if e["act"] == "resume" and self.current:
            try:
                when = datetime.fromtimestamp(self.current.stat().st_mtime).strftime("%m-%d %H:%M")
            except OSError:
                when = ""
            if getattr(self, "_home_nchars", None) is None:
                self._home_nchars = len(re.sub(r"\s", "", self._text()))
            box.append(self._pip_label(f"마지막으로 쓴 글 · {when}", "mj-pk"))
            box.append(self._pip_label(self.current.stem, "mj-pbig"))
            box.append(self._pip_kv("분량", f"{self._home_nchars:,}자 · {self.current.parent.name}"))
        elif e["act"] == "newin":
            box.append(self._pip_label("새 글", "mj-pk"))
            box.append(self._pip_label(e["arg"], "mj-pbig"))
            box.append(self._pip_kv("첫 줄", self._folder_hint(e["arg"])))
            box.append(self._pip_kv("이미 있는 글", f"{len(self.files_in(e['arg']))}편"))
            return
        else:
            files = self.files_in(e["arg"])
            unit = "줄" if self.folder_style(e["arg"]) == "lines" else "편"
            box.append(self._pip_label("폴더", "mj-pk"))
            box.append(self._pip_label(e["arg"], "mj-pbig"))
            if files:
                when = datetime.fromtimestamp(files[0].stat().st_mtime).strftime("%m-%d")
                box.append(self._pip_kv(f"{len(files)}{unit}", f"최근 {files[0].stem} · {when}"))
            else:
                box.append(self._pip_kv(f"0{unit}", "아직 없음"))

    def _home_panel_bottom(self):
        """첫 화면 오른쪽 아래: 연속 기록 · 오늘 목표 · 잔디. 화면을 그릴 때 한 번만 만든다."""
        S = self.S
        out = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=S(4))
        info = getattr(self, "_home_info", None) or self._streak_info()
        head, tail = self._streak_text(info)
        out.append(self._pip_kv("연속", f"{info['cur']}일 · {tail}"))
        _bars, today_n, _week_n = self._week_bars()
        goal = self.cfg.get("daily_goal", 0)
        top = Gtk.Box()
        top.set_margin_top(S(4))
        l1 = self._pip_label(f"오늘 {today_n:,}" + (f" / 목표 {goal:,}자" if goal else "자"), "mj-pk")
        l1.set_hexpand(True)
        top.append(l1)
        if goal:
            top.append(self._pip_label(f"{min(999, round(100 * today_n / goal))}%", "mj-pk"))
        out.append(top)
        if goal:
            bar = Gtk.Box()
            bar.add_css_class("mj-pbar")
            fill = Gtk.Box()
            fill.add_css_class("mj-pbar-fill")
            frac = max(0.0, min(1.0, today_n / goal))
            fill.set_size_request(max(1, round(S(600) * frac)), -1)
            bar.append(fill)
            bar.set_margin_top(S(4))
            out.append(bar)
        hm = self._heatmap(info, weeks=53, cell=5, gap=2)
        hm.set_halign(Gtk.Align.START)
        hm.set_margin_top(S(6))
        out.append(hm)
        return out

    def _settings_columns(self):
        """설정 화면: 네 칸. (제목, [(이름, 값, 동작)])"""
        cols = []
        if self.current:
            this = []
            if self.is_scenario():
                this.append(("씬 목록", "Ctrl+L", "scenes"))
            this.append(("내보내기", "PDF·워드", "export"))
            this.append(("시나리오 모드", "켬" if self.is_scenario() else "끔", "togglemode"))
            this.append(("이전 버전", "", "history"))
            this.append(("다른 폴더로", "옮기기", "movecur"))
            cols.append((f"이 글 · {self.current.stem}", this))
        theme = self.cfg["themes"][self.cfg["theme"]]["name"]
        cols.append(("화면", [("테마", theme, "theme"),
                             ("글꼴", self.actual_font(), "fonts"),
                             ("글자 크기", f"{self.cfg['font_size']}", "fontsize"),
                             ("타자기 스크롤", "켬" if self.cfg.get("typewriter") else "끔", "typewriter"),
                             ("집중 모드", "켬" if self.cfg.get("focus_mode") else "끔", "focus"),
                             ("글자 밝기", f"{round(float(self.cfg.get('color_level', 0.62)) * 100)}%", "colorlevel"),
                             ("배경 밝기", self._bg_label(), "bglevel")]))
        mins = self.cfg.get("auto_sleep_min", 15)
        goal = self.cfg.get("daily_goal", 0)
        n_trash = len(list(TRASH.rglob("*.txt"))) if TRASH.exists() else 0
        n_in = len(self._inbox_files())
        i0 = 1 if self.current else 0
        cols.insert(i0, ("쓰기", [
            ("하루 목표", f"{goal:,}자" if goal else "없음", "goal"),
            ("일기 기준", f"{self._streak_cfg()['min_chars']}자", "streakmin"),
            ("일기 쉼표", f"월 {self._streak_cfg()['rests_per_month']}번", "streakrest"),
            ("스프린트", f"{self.cfg.get('sprint_min', 25)}분", "sprintlen"),
            ("지금 스프린트", "멈추기" if self.sprint else "시작", "sprint")]))
        cols.insert(i0 + 1, ("정리", [            # 한 칸에 다섯 줄까지만 → 화면 높이 안에 들어온다
            ("가져오기", f"{n_in}개" if n_in else "없음", "import"),
            ("새 폴더", "", "newfolder"),
            ("휴지통", f"{n_trash}개", "trash"),
            ("문장부호 자동", "켬" if self.cfg.get("smart_punct", True) else "끔", "smartpunct"),
            ("잠금 비밀번호", "켬" if self.lock_enabled() else "끔", "lock")]))
        cols.append(("연결 · 기기", [("와이파이", self.wifi_label(), "wifi"),
                                  ("백업", self.backup_label().replace("마지막 ", ""), "backup"),
                                  ("자동 잠자기", f"{mins}분" if mins else "끔", "autosleep"),
                                  ("지금 잠자기", "", "sleep"),
                                  ("전원 끄기", "노브 3초", "poweroff")]))
        cols.append(("연습", [("자리 연습", "약한 키 위주", "ty_drill"), ("낱말 연습", "", "ty_word"),
                            ("필사", "글 하나를 처음부터", "ty_pilsa"),
                            ("기록", TY.Stats(self.state.setdefault("typing", {})).summary(), "ty_drill")]))
        cols.append(("업데이트", [("소프트웨어 업데이트", self._up_version(), "update"),
                                ("전 버전으로", self._up_prev() or "없음", "rollback"),
                                ("키보드 배열", self.state.get("keymap") or "고르기", "keymap"),
                                ("터미널", "명령어 치기", "terminal")]))
        return cols
        return out

    SETTING_DESC = {
        "scenes": "이 시나리오의 씬과 등장인물을 한눈에.",
        "export": "PDF나 워드 파일로 내보내.",
        "togglemode": "이 글을 시나리오 서식(씬·인물·대사)으로 쓸지.",
        "history": "5분마다 남겨 둔 예전 버전으로 되돌려.",
        "movecur": "이 글을 다른 폴더로 옮겨.",
        "goal": "하루에 쓸 글자 수 목표. Enter 누를 때마다 바뀌어.",
        "streakmin": "이만큼 써야 일기 쓴 날로 쳐.",
        "streakrest": "한 달에 이만큼은 쉬어도 연속이 안 끊겨.",
        "sprintlen": "스프린트 한 번의 길이.",
        "sprint": "정해진 시간 동안 딴짓 없이 쓰기.",
        "import": "가져오기 폴더나 USB에 넣은 글을 들여와.",
        "newfolder": "폴더를 하나 더 만들어.",
        "trash": "지운 글을 되살려.",
        "smartpunct": "마침표 세 개(...)를 치면 말줄임표(…)로, 하이픈 두 개(--)를 치면 줄표(—)로 바꿔. Enter로 켜고 끄기.",
        "lock": "켤 때와 잠에서 깰 때 비밀번호를 물어.",
        "theme": "화면 색. Enter 누를 때마다 다음 색.",
        "fonts": "글꼴 고르기. 한글이 되는 글꼴만 보여.",
        "fontsize": "글자 크기. 픽셀 글꼴은 가장 선명한 배수로만 바뀌어.",
        "typewriter": "쓰는 줄이 늘 화면 가운데에 있게.",
        "focus": "쓰고 있는 문단만 밝게, 나머지는 흐리게.",
        "colorlevel": "글자색 밝기 (배경은 그대로). 화면이 눈부시면 낮춰. Enter 누를 때마다 다음 단계.",
        "bglevel": "배경 밝기. 새까만 바탕이 글자와 너무 대비되면 한두 단계 밝게. Enter 누를 때마다 다음 단계.",
        "wifi": "와이파이 켜고 끄기, 연결할 곳 고르기. 첫 화면에서 W로 바로 켜고 끌 수도 있어.",
        "backup": "구글 드라이브로 백업. 바뀐 게 있으면 끌 때 한 번 올려 (와이파이가 꺼져 있으면 잠깐 켜서). Enter는 지금 올리기.",
        "autosleep": "안 쓰고 있으면 이 시간 뒤에 화면을 꺼.",
        "sleep": "지금 화면을 꺼. 아무 키나 누르면 깨.",
        "poweroff": "저장하고 꺼. Enter를 두 번 눌러야 꺼져.",
        "update": "인터넷에서 새 버전을 받아 설치하고 편집기를 다시 켜. 와이파이가 꺼져 있으면 잠깐 켜. 맥 없이 돼.",
        "rollback": "업데이트가 이상하면 바로 전 버전으로 되돌려.",
        "ty_drill": "새 키 배열에 손을 익혀. 자주 틀리는 자모(처음엔 아랫줄 ㅋㅌㅊㅍㅠㅜㅡ와 쌍자음)를 많이 넣어 줘.",
        "ty_word": "자주 쓰는 낱말로 연습해.",
        "ty_pilsa": "고른 글을 처음부터 한 줄씩 따라 쳐. 어디까지 쳤는지 기억해. 「필사」 폴더의 글이 맨 위에 나와. 블랙베리 앱에서 그 폴더에 붙여 넣어도 동기화로 넘어와.",
        "terminal": "검은 명령어 창을 열어 (xterm). 다 쓰면 exit 치고 Enter → 편집기로 돌아와.",
        "keymap": "키보드 키 배열을 바꿔. 고른 배열이 키보드 안에 저장돼서 다른 기기에 꽂아도 그대로야.",
    }

    def _render_settings(self, outer):
        S = self.S
        outer.set_valign(Gtk.Align.FILL)
        outer.set_spacing(0)
        outer.add_css_class("mj-pip")
        cols = self._settings_columns()
        self._settings_cols = cols
        tab = getattr(self, "settings_tab", 0)
        key = getattr(self, "settings_key", None)
        for ci, (_h, rows) in enumerate(cols):          # 방금 바꾼 항목이 있는 탭으로
            if key and any(act == key for _n, _v, act in rows):
                tab = ci
                break
        tab = min(tab, len(cols) - 1)
        self.settings_tab = tab
        names = [h.split(" · ")[0] if h.startswith("이 글") else h.replace(" · ", "·") for h, _r in cols]
        outer.append(self._pip_tabs(names, tab, "설정"))
        self._settings_tab_labels = self._last_tab_labels
        for ri, (name, val, act) in enumerate(cols[tab][1]):
            self.home_entries.append({"act": act, "arg": None, "name": name, "val": val, "col": tab, "row": ri})
        body = Gtk.Box(spacing=S(42))
        body.set_vexpand(True)
        self._settings_list = self._pip_list(self.home_entries)
        body.append(self._settings_list)
        self._settings_body = body
        self.home_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=S(4))
        self.home_panel.set_hexpand(True)
        body.append(self.home_panel)
        outer.append(body)
        outer.append(self._pip_foot(["← → 탭", "↑ ↓ 항목", "Enter 바꾸기"], ["Esc 돌아가기"]))
        if key:
            for i, e in enumerate(self.home_entries):
                if e["act"] == key:
                    self.home_sel = i
        self._home_highlight()

    def _settings_switch_tab(self):
        """←→로 설정 탭을 넘길 때: 화면 전체를 새로 만들지 않고 탭 테두리와 목록만 바꾼다
        (오렌지파이에서는 화면을 통째로 다시 그리는 게 눈에 띄게 느렸다)."""
        body = getattr(self, "_settings_body", None)
        old = getattr(self, "_settings_list", None)
        if body is None or old is None or old.get_parent() is not body:
            self._render_home()
            return
        tab = self.settings_tab
        for i, lb in enumerate(getattr(self, "_settings_tab_labels", [])):
            if i == tab:
                lb.add_css_class("on")
            else:
                lb.remove_css_class("on")
        self.home_entries = []
        for ri, (name, val, act) in enumerate(self._settings_cols[tab][1]):
            self.home_entries.append({"act": act, "arg": None, "name": name, "val": val, "col": tab, "row": ri})
        new = self._pip_list(self.home_entries)
        body.remove(old)
        body.prepend(new)
        self._settings_list = new
        self.home_sel = 0
        key = getattr(self, "settings_key", None)
        for i, e in enumerate(self.home_entries):
            if e["act"] == key:
                self.home_sel = i
        self._home_highlight()

    def _settings_panel_fill(self):
        box = getattr(self, "home_panel", None)
        if box is None or not self.home_entries:
            return
        self._pip_clear(box)
        S = self.S
        e = self.home_entries[self.home_sel % len(self.home_entries)]
        box.append(self._pip_label(e["name"], "mj-pk"))
        box.append(self._pip_label(e["val"] or "→", "mj-pbig"))
        if e["act"] == "fonts":
            chips = Gtk.Box(spacing=S(10))
            cur = e["val"]
            for f in ["Limgul 12", "Limgul 13"] + ([cur] if cur not in ("Limgul 12", "Limgul 13") else []) + ["…"]:
                c = Gtk.Label(label=f)
                c.add_css_class("mj-chip")
                if f == cur:
                    c.add_css_class("on")
                chips.append(c)
            chips.set_margin_top(S(6))
            box.append(chips)
        d = self._pip_label(self.SETTING_DESC.get(e["act"], ""), "mj-pdesc", wrap=True)
        d.set_margin_top(S(12))
        box.append(d)
        if e["col"] == 0 and self.current and self._settings_cols[0][0].startswith("이 글"):
            box.append(self._pip_label(f"이 글 · {self.current.stem}", "mj-pk"))

    def _settings_key(self, name):
        cur = self.home_entries[self.home_sel]
        ncols = len(self._settings_cols)
        tab, row = self.settings_tab, cur["row"]

        def go_tab(t, r):
            self.settings_tab = t % ncols
            rows = self._settings_cols[self.settings_tab][1]
            self.settings_key = rows[min(r, len(rows) - 1)][2]
            self._settings_switch_tab()

        n = len(self.home_entries)
        j = None
        if name == "Up":
            j = max(0, self.home_sel - 1)
        elif name == "Down":
            j = min(n - 1, self.home_sel + 1)
        elif name == "Left":
            go_tab(tab - 1, row)
            return True
        elif name == "Right":
            go_tab(tab + 1, row)
            return True
        elif name in ("F14", "Tab"):              # 노브: 끝에서 다음 탭으로 넘어간다
            if self.home_sel + 1 < n:
                j = self.home_sel + 1
            else:
                go_tab(tab + 1, 0)
                return True
        elif name in ("F13", "ISO_Left_Tab"):
            if self.home_sel > 0:
                j = self.home_sel - 1
            else:
                go_tab(tab - 1, 99)
                return True
        elif name in ("Return", "KP_Enter"):
            self.settings_key = cur["act"]
            if cur["act"] == "poweroff":
                # 실수로 꺼지지 않게: 3초 안에 Enter를 한 번 더
                if time.time() - getattr(self, "_off_armed", 0) > 3:
                    self._off_armed = time.time()
                    self.flash("한 번 더 Enter를 누르면 꺼져", 3)
                    return True
                self._off_armed = 0
            if cur["act"] in ("theme", "fontsize", "smartpunct", "autosleep", "togglemode", "typewriter", "focus", "goal", "sprintlen", "colorlevel", "bglevel",
                              "streakmin", "streakrest"):
                self._do_action(cur["act"])      # 그 자리에서 바뀐다
            else:
                self.menu_back = "settings"
                self._do_action(cur["act"])
            return True
        elif name in ("Escape", "F15"):
            self.show_home("home")
            return True
        else:
            return True
        if j is not None:
            self._off_armed = 0
            self.home_sel = j
            self.settings_key = self.home_entries[j]["act"]
            self._home_highlight()
        return True

    def _home_highlight(self):
        n = len(self.home_entries)
        if not n:
            return
        self.home_sel %= n
        tab = getattr(self, "home_tab", 0) if self.home_mode == "home" else 0
        if self.home_mode == "home":
            for i, lb in enumerate(getattr(self, "_tab_labels", [])):
                if i == tab:
                    lb.add_css_class("on")
                else:
                    lb.remove_css_class("on")
        for i, e in enumerate(self.home_entries):
            if i == self.home_sel and tab == 0:
                e["w"].add_css_class("sel")
            else:
                e["w"].remove_css_class("sel")
            if e.get("arrow"):
                e["arrow"].set_label("▶" if i == self.home_sel and tab == 0 else "")
        if self.home_mode == "settings":
            self._settings_panel_fill()
        else:
            self._home_panel_fill()

    def _home_key(self, name):
        if self.home_mode == "settings":
            if name == "F16":
                return False
            return self._settings_key(name)
        n = len(self.home_entries)
        if name in ("Escape", "F15"):
            if self.home_mode == "new":
                self.show_home("home")
            elif name == "Escape" and not getattr(self, "_knob_press", False):
                # 첫 화면에서 Esc 한 번 더 = 잠자기 (쓰다가 Esc 두 번이면 화면이 꺼진다).
                # 노브 짧게 누르기는 지금처럼 글로 돌아간다.
                if time.time() - getattr(self, "_home_shown_at", 0) > 0.4:
                    self.sleep_device()        # Esc를 꾹 눌러 반복될 때는 잠들지 않는다
            else:
                self.close_home()
            return True
        tab = getattr(self, "home_tab", 0) if self.home_mode == "home" else 0
        if name == "Down" and tab == 1:            # AI 탭에서 ↓ = 들어가기 (Enter와 같다)
            self._home_activate({"act": "ai", "arg": None})
            return True
        if name == "Down" and tab == 2:            # 설정 탭에서 ↓ = 들어가기
            self.show_menu("main", back="home")
            return True
        if name in ("F14", "Tab", "Up", "F13", "ISO_Left_Tab") and tab != 0:
            self.home_tab = 0                      # 목록으로 돌아온다
        elif name in ("Down", "F14", "Tab"):
            self.home_sel = (self.home_sel + 1) % n
        elif name in ("Up", "F13", "ISO_Left_Tab"):
            self.home_sel = (self.home_sel - 1) % n
        elif self.home_mode == "home" and name in ("Right", "Left"):   # 탭은 고르기만, 들어가는 건 Enter
            self.home_tab = max(0, min(2, tab + (1 if name == "Right" else -1)))
        elif self.home_mode == "home" and name in ("Return", "KP_Enter", "space") and tab == 1:
            self._home_activate({"act": "ai", "arg": None})
            return True
        elif self.home_mode == "home" and name in ("Return", "KP_Enter", "space") and tab == 2:
            self.show_menu("main", back="home")
            return True
        elif self.home_mode == "home" and name in ("a", "A"):
            self._home_activate({"act": "ai", "arg": None})
            return True
        elif name in ("Return", "KP_Enter", "space"):
            self._home_activate(self.home_entries[self.home_sel])
            return True
        elif name.isdigit() and name != "0":
            idx = int(name) - 1
            folders = self.cfg["folders"]
            if idx < len(folders):
                self._home_activate({"act": "folder" if self.home_mode == "home" else "newin", "arg": folders[idx]})
            return True
        elif self.home_mode == "home" and name in ("w", "W"):
            self.wifi_toggle()
            return True
        elif self.home_mode == "home" and name in ("n", "N"):
            self.show_home("new")
            return True
        elif self.home_mode == "home" and name in ("s", "S"):
            self.show_menu("main", back="home")
            return True
        elif self.home_mode == "home" and name in ("f", "F"):
            self.close_home()
            self.open_prompt("찾기", "", self._find)
            return True
        elif self.home_mode == "home" and name in ("e", "E") and self.current:
            self.show_menu("export", back="home")
            return True
        elif name == "F16":
            return False
        else:
            return True      # 첫 화면에서는 다른 글자 키를 먹는다 (실수로 글에 들어가지 않게)
        self._home_highlight()
        return True

    def _home_activate(self, entry):
        act, arg = entry["act"], entry["arg"]
        if act == "resume":
            self.close_home()
        elif act == "ai":
            self.toggle_ai()
        elif act == "folder":
            self.show_menu("folder", arg, back="home")
        elif act == "newin":
            self.close_home()
            self.new_file(arg)

    def _migrate_folder(self, old, new):
        """폴더 이름이 바뀌었을 때 (예: 소설 → 트리트먼트) 설정·파일·기록을 옮긴다."""
        folders = self.cfg.get("folders", [])
        if old not in folders:
            return
        if new in folders:
            folders.remove(old)
        else:
            folders[folders.index(old)] = new
        save_json(CONFIG_PATH, self.cfg)
        src, dst = DOCS / old, DOCS / new
        try:
            if src.exists() and not dst.exists():
                src.rename(dst)
            elif src.exists():
                for f in src.glob("*.txt"):
                    f.rename(unique_path(dst / f.name))
            hs, hd = HISTORY / old, HISTORY / new
            if hs.exists() and not hd.exists():
                hs.rename(hd)
        except OSError:
            return
        for key in ("cursors", "modes", "locks"):
            d = self.state.get(key, {})
            for rel in [r for r in d if r.startswith(old + "/")]:
                d[new + rel[len(old):]] = d.pop(rel)
        lf = self.state.get("last_file") or ""
        if lf.startswith(old + "/"):
            self.state["last_file"] = new + lf[len(old):]
        save_json(STATE_PATH, self.state)

    # ---------- 와이파이 (NetworkManager · nmcli)
    def wifi_toggle(self):
        """와이파이 전원 켜기/끄기 (첫 화면 W)."""
        if IS_MAC or not shutil.which("nmcli"):
            self.flash("이 기기에선 와이파이를 켜고 끌 수 없어", 3)
            return
        on = self.wifi.get("ssid") is not None
        try:
            r = subprocess.run(["nmcli", "radio", "wifi"], capture_output=True, text=True, timeout=3)
            on = "enabled" in r.stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
        if on:
            self._wifi_run(["nmcli", "radio", "wifi", "off"], "와이파이 끔 · 배터리 아끼는 중")
        else:
            self._wifi_run(["nmcli", "radio", "wifi", "on"], "와이파이 켬 · 연결하는 데 몇 초 걸려")
            GLib.timeout_add_seconds(8, self._wifi_recheck)      # 연결되면 이름이 뜨게

    def _wifi_recheck(self):
        self.wifi["checked"] = 0
        self.wifi_label()
        return False

    def wifi_label(self):
        if IS_MAC:
            return "맥"
        if time.time() - self.wifi["checked"] > 20:
            self.wifi["checked"] = time.time()
            threading.Thread(target=self._wifi_status, daemon=True).start()
        return self.wifi["ssid"] or "꺼짐"

    def _wifi_status(self):
        ssid = None
        try:
            r = subprocess.run(["nmcli", "-t", "-f", "ACTIVE,SSID", "dev", "wifi"],
                               capture_output=True, text=True, timeout=8)
            for ln in r.stdout.splitlines():
                if ln.startswith("yes:"):
                    ssid = ln[4:].replace("\\:", ":") or None
                    break
        except (OSError, subprocess.TimeoutExpired):
            pass
        GLib.idle_add(self._wifi_status_done, ssid)

    def _wifi_status_done(self, ssid):
        changed = ssid != self.wifi["ssid"]
        self.wifi["ssid"] = ssid
        if changed and self.stack.get_visible_child_name() == "home":
            self._render_home()
        return False

    @staticmethod
    def _nm_split(line):
        """nmcli -t 출력 한 줄: 콜론으로 나누되 역슬래시+콜론은 글자 그대로."""
        out, cur, esc = [], "", False
        for ch in line:
            if esc:
                cur += ch
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == ":":
                out.append(cur)
                cur = ""
            else:
                cur += ch
        out.append(cur)
        return out

    def _wifi_scan(self):
        nets, radio = [], True
        try:
            r = subprocess.run(["nmcli", "radio", "wifi"], capture_output=True, text=True, timeout=5)
            radio = "enabled" in r.stdout
            known = set()
            r = subprocess.run(["nmcli", "-t", "-f", "NAME,TYPE", "con", "show"],
                               capture_output=True, text=True, timeout=5)
            for ln in r.stdout.splitlines():
                parts = self._nm_split(ln)
                if len(parts) >= 2 and "wireless" in parts[1]:
                    known.add(parts[0])
            if radio:
                r = subprocess.run(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi",
                                    "list", "--rescan", "yes"], capture_output=True, text=True, timeout=20)
                seen = {}
                for ln in r.stdout.splitlines():
                    p = self._nm_split(ln)
                    if len(p) < 4 or not p[1]:
                        continue
                    ssid, sig = p[1], int(p[2] or 0)
                    net = {"ssid": ssid, "signal": sig, "secure": bool(p[3].strip()) and p[3] != "--",
                           "active": p[0] == "*", "known": ssid in known}
                    if ssid not in seen or seen[ssid]["signal"] < sig or net["active"]:
                        seen[ssid] = net
                nets = sorted(seen.values(), key=lambda n: (not n["active"], -n["signal"]))
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
        GLib.idle_add(self._wifi_scan_done, {"nets": nets, "radio": radio})

    def _wifi_scan_done(self, data):
        if self.stack.get_visible_child_name() == "menu" and self.menu_mode and self.menu_mode[0] == "wifi":
            self.show_menu("wifi", data, back=self.menu_back)
        return False

    def _wifi_run(self, cmd, ok_msg, rescan=False):
        self.flash("와이파이 처리 중…", 25)

        def work():
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                ok = r.returncode == 0
                err = (r.stderr or r.stdout).strip().splitlines()[-1:] if not ok else []
            except (OSError, subprocess.TimeoutExpired) as ex:
                ok, err = False, [str(ex)]
            GLib.idle_add(done, ok, err)

        def done(ok, err):
            if ok:
                self.flash(ok_msg, 3)
            else:
                msg = err[0] if err else "실패"
                if "Secrets were required" in msg or "password" in msg.lower():
                    msg = "비밀번호가 틀린 것 같아"
                self.flash(f"와이파이 실패: {msg[:60]}", 6)
            self.wifi["checked"] = 0
            self.wifi_label()
            if self.stack.get_visible_child_name() == "menu" and self.menu_mode and self.menu_mode[0] == "wifi":
                self.show_menu("wifi", back=self.menu_back)
            return False

        threading.Thread(target=work, daemon=True).start()

    # ---------- 굵게 (Ctrl+B)
    def _force_commit_preedit(self):
        if self.preedit and self.view.has_focus():
            pending, before = self.preedit, self.buffer.get_char_count()
            self.view.reset_im_context()
            self.preedit = ""
            if self.buffer.get_char_count() == before:
                self.buffer.insert_at_cursor(pending)

    # ---------- 타자기 스크롤 · 집중 모드
    def _schedule_view(self):
        if self._view_idle is None and (self.cfg.get("typewriter") or self.cfg.get("focus_mode")):
            self._view_idle = GLib.idle_add(self._update_view)

    def _update_view(self):
        self._view_idle = None
        ins = self.buffer.get_insert()
        if self.cfg.get("typewriter"):
            h = self.scroll.get_height()
            half = max(self.S(40), h // 2)
            # 첫 줄도 가운데에 오게 위쪽에도 빈 공간을 둔다 (한 줄 높이의 절반만큼 덜)
            it = self.buffer.get_iter_at_mark(ins)
            loc = self.view.get_iter_location(it)
            line_h = max(1, loc.height)
            top = max(self.S(20), h // 2 - line_h // 2)
            if self.view.get_bottom_margin() != half:
                self.view.set_bottom_margin(half)     # 마지막 줄도 가운데까지 올라오게
            if self.view.get_top_margin() != top:
                self.view.set_top_margin(top)
            # 같은 줄에서 글자만 늘어날 땐 다시 맞추지 않는다 (줄이 바뀔 때만 가운데로) → 타자 칠 때 가볍게
            key = (loc.y, h, top)
            if key != getattr(self, "_tw_last", None):
                self._tw_last = key
                self.view.scroll_to_mark(ins, 0.0, True, 0.0, 0.5)
        self._apply_focus()
        return False

    def _apply_focus(self):
        start, end = self.buffer.get_bounds()
        on = self.cfg.get("focus_mode") and self.stack.get_visible_child_name() == "editor"
        if getattr(self, "_focus_applied", False) or on:
            self.buffer.remove_tag(self.tag_unfocus, start, end)
        self._focus_applied = bool(on)
        if not on:
            return
        it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        ls = it.copy()
        ls.set_line_offset(0)
        le = ls.copy()
        if not le.ends_line():
            le.forward_to_line_end()
        if self.cfg.get("focus_sentence_over", 0) and le.get_offset() - ls.get_offset() > self.cfg["focus_sentence_over"]:
            # 문단이 길면(한 문단이 화면을 다 채우면 티가 안 나니까) 지금 문장만 밝게
            ss = it.copy()
            if not ss.starts_sentence():
                ss.backward_sentence_start()
            se = it.copy()
            if not se.ends_sentence():
                se.forward_sentence_end()
            if ss.compare(ls) < 0:
                ss = ls.copy()
            if se.compare(le) > 0:
                se = le.copy()
            if se.get_offset() - ss.get_offset() < 2:      # 문장 끝에 커서가 있으면 방금 쓴 문장
                ss = it.copy()
                ss.backward_sentence_start()
                if ss.compare(ls) < 0:
                    ss = ls.copy()
            ls, le = ss, se
        self.buffer.apply_tag(self.tag_unfocus, start, ls)
        self.buffer.apply_tag(self.tag_unfocus, le, end)

    def toggle_focus(self):
        self.cfg["focus_mode"] = not self.cfg.get("focus_mode")
        save_json(CONFIG_PATH, self.cfg)
        self._apply_focus()          # 설정 화면에서 켜면 지금은 글 화면이 아니라 안 칠해진다 → 돌아올 때 칠한다(아래)
        self.flash("집중 모드" if self.cfg["focus_mode"] else "집중 모드 끔", 1)

    def toggle_typewriter(self):
        self.cfg["typewriter"] = not self.cfg.get("typewriter")
        save_json(CONFIG_PATH, self.cfg)
        if not self.cfg["typewriter"]:
            self.view.set_bottom_margin(self.S(40))
            self.view.set_top_margin(self.S(20))
        self._schedule_view()

    def _bold_runs(self, lo, hi):
        runs, it = [], self.buffer.get_iter_at_offset(lo)
        while it.get_offset() < hi:
            nxt = it.copy()
            if not nxt.forward_to_tag_toggle(self.tag_bold) or nxt.get_offset() > hi:
                nxt = self.buffer.get_iter_at_offset(hi)
            if it.has_tag(self.tag_bold):
                runs.append((it.get_offset(), nxt.get_offset()))
            if nxt.get_offset() <= it.get_offset():
                break
            it = nxt
        return runs

    def undo_bold(self):
        lo, hi, runs = self.bold_undo
        self.bold_undo = None
        bi = self.buffer.get_iter_at_offset
        self.buffer.remove_tag(self.tag_bold, bi(lo), bi(hi))
        for a, b in runs:
            self.buffer.apply_tag(self.tag_bold, bi(a), bi(b))
        self._on_changed(self.buffer)
        self.bold_undo = None
        self.flash("굵게 되돌림", 1)

    def toggle_bold(self):
        if self.stack.get_visible_child_name() != "editor" or self.prompt_bar.get_reveal_child():
            return
        self._force_commit_preedit()          # 조합 중이던 글자는 지금 굵기로 확정
        sel = self.buffer.get_selection_bounds()
        if sel:
            a, b = sel
            it = a.copy()
            all_bold = it.has_tag(self.tag_bold)
            if all_bold:
                it.forward_to_tag_toggle(self.tag_bold)
                all_bold = it.compare(b) >= 0
            before = self._bold_runs(a.get_offset(), b.get_offset())
            if all_bold:
                self.buffer.remove_tag(self.tag_bold, a, b)
            else:
                self.buffer.apply_tag(self.tag_bold, a, b)
            self.bold_mode = not all_bold
            self._on_changed(self.buffer)       # 굵기만 바뀌어도 저장되게
            # GTK 실행 취소는 굵기를 모른다 → 바로 다음 Ctrl+Z는 우리가 되돌린다
            self.bold_undo = (a.get_offset(), b.get_offset(), before)
        else:
            self.bold_mode = not self.bold_mode
        self._update_status()
        self.flash("굵게" if self.bold_mode else "보통", 1)

    # ---------- 시나리오 모드
    def is_scenario(self):
        if not self.current:
            return False
        key = (self.current, self.state["modes"].get(str(self.current)), len(self.state["modes"]),
               self.cfg.get("scenario_folder"))
        c = getattr(self, "_sc_cache", None)
        if c and c[0] == key and c[2] is self.state["modes"]:
            return c[1]
        v = self.is_scenario_path(self.current)
        self._sc_cache = (key, v, self.state["modes"])
        return v

    def is_scenario_path(self, path):
        rel = self.rel(path)
        if rel in self.state["modes"]:
            return self.state["modes"][rel] == "scenario"
        return path.parent.name == self.cfg.get("scenario_folder", "시나리오")

    def toggle_mode(self):
        if not self.current:
            return
        self.state["modes"][self.rel(self.current)] = "prose" if self.is_scenario() else "scenario"
        self._sc_cache = None
        save_json(STATE_PATH, self.state)
        self._refresh_cache()
        self.full_retag = True
        self.retag()
        self.stats = None
        self.flash("시나리오 모드" if self.is_scenario() else "일반 글 모드")

    def new_scenario(self):
        """제목을 먼저 묻고 (작가 이름은 처음 한 번만) 그 제목으로 파일을 만든다."""
        self.save()
        if self.stack.get_visible_child_name() == "menu":
            self.close_menu()
        self.open_prompt("새 시나리오 제목", "", self._new_scenario_title)

    def _new_scenario_title(self, title):
        title = title.strip()
        if not safe_title(title):
            self.flash("제목을 써줘 (Esc로 취소)")
            self.open_prompt("새 시나리오 제목", "", self._new_scenario_title)
            return
        if not self.cfg.get("author"):
            self.open_prompt("작가 이름 (처음 한 번만 물어봐)", "",
                             lambda name: self._create_scenario(title, name))
            return
        self._create_scenario(title, self.cfg["author"])

    def _create_scenario(self, title, author):
        author = author.strip()
        if author and not self.cfg.get("author"):
            self.cfg["author"] = author
            save_json(CONFIG_PATH, self.cfg)
        folder = self.cfg.get("scenario_folder", "시나리오")
        (DOCS / folder).mkdir(parents=True, exist_ok=True)
        if folder not in self.cfg["folders"]:
            self.cfg["folders"].append(folder)
            save_json(CONFIG_PATH, self.cfg)
        path = unique_path(DOCS / folder / f"{safe_title(title)}.txt")
        body = f"제목: {title}\n작가: {author}\n\nS#1 "
        write_atomic(path, body)
        self.state["modes"][self.rel(path)] = "scenario"
        self.state["cursors"][self.rel(path)] = len(body)
        self.open_file(path)
        self.flash(f"새 시나리오 「{title}」 · 장소부터 써줘")

    def _line_bounds(self, it=None):
        it = it or self.buffer.get_iter_at_mark(self.buffer.get_insert())
        start = it.copy()
        start.set_line_offset(0)
        end = start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        return start, end

    def _current_line(self):
        s, e = self._line_bounds()
        return self.buffer.get_text(s, e, True)

    def _cursor_at_line_end(self):
        it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        return it.ends_line()

    def _refresh_cache(self):
        if self.is_scenario():
            self._refresh_cache_from(self._text())

    def _refresh_cache_from(self, text):
        self.sc_cache["names"] = {k: v[0] for k, v in SC.characters(text).items()}
        self.sc_cache["places"], self.sc_cache["times"] = SC.places_and_times(text)

    def _best(self, pool, prefix):
        cands = [(n, k) for k, n in pool.items() if k.startswith(prefix) and k != prefix]
        if not cands:
            return None
        return max(cands)[1]

    def _update_suggest(self):
        self.suggest = None
        if not self.is_scenario() or not self._cursor_at_line_end():
            return
        line = self._current_line()
        m = SC.SCENE_RE.match(line)
        if m:
            body = m.group(2)
            if " / " in line:
                pre = line.rsplit(" / ", 1)[1]
                if pre:
                    best = self._best(self.sc_cache["times"], pre)
                    if best:
                        self.suggest = (best[len(pre):], "time", best)
            elif body:
                best = self._best(self.sc_cache["places"], body)
                if best:
                    self.suggest = (best[len(body):], "place", best)
            return
        if line and "\t" not in line and " " not in line and len(line) <= 12:
            best = self._best(self.sc_cache["names"], line)
            if best:
                self.suggest = (best[len(line):], "name", best)

    NAV_KEYS = {"Left", "Right", "Up", "Down", "Home", "End", "Page_Up", "Page_Down",
                "KP_Left", "KP_Right", "KP_Up", "KP_Down", "KP_Home", "KP_End"}

    def _follow_bold(self, *_a):
        # 화살표·클릭으로 커서를 옮겼을 때만 바로 앞 글자의 굵기를 따라간다 (워드와 같은 방식).
        # 입력기(IME)가 커서를 다시 놓는 것에는 반응하지 않는다 → Ctrl+B 켜기/끄기가 유지된다.
        if self.loading or self.buffer.get_has_selection():
            return False
        prev = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        new_mode = prev.backward_char() and prev.has_tag(self.tag_bold)
        if new_mode != self.bold_mode:
            self.bold_mode = new_mode
            self._update_status()
        return False

    def _on_mark_set(self, _buf, it, mark):
        if mark == self.buffer.get_insert() and not self.loading:
            self._schedule_view()
        self._sc_mark_after(it, mark)

    def _sc_mark_after(self, it, mark):
        if mark == self.buffer.get_insert() and self.is_scenario() and not self.loading:
            self._update_suggest()
            self._update_status()

    def _before_insert_text(self, _buf, it, text, _n):
        self.bold_undo = None
        if text == "\t" and not self.sc_busy:
            self._tab_suggest = self.suggest
        if self.loading:
            return
        # 오늘 쓴 글자 수: 새로 들어온 글자만 센다 (원고 전체를 다시 세지 않는다)
        if not self.sc_busy:
            n = len(text) - sum(1 for ch in text if ch.isspace())
            if n:
                key = date.today().isoformat()
                self.state["today"][key] = self.state["today"].get(key, 0) + n
                if self.current and self.current.parent.name == self._streak_cfg()["folder"]:
                    diary = self.state.setdefault("diary", {})
                    before = diary.get(key, 0)
                    diary[key] = before + n
                    minc = self._streak_cfg()["min_chars"]
                    if before < minc <= diary[key]:
                        GLib.idle_add(self._streak_flash)
        line = it.get_line()
        self._mark_dirty(line, line + text.count("\n"))

    def _on_delete_range(self, _buf, start, end):
        self.bold_undo = None

        if not self.loading:
            self._mark_dirty(start.get_line(), start.get_line())

    def _mark_dirty(self, a, b):
        if self.dirty_lines is None:
            self.dirty_lines = [a, b]
        else:
            lo, hi = self.dirty_lines
            # 앞쪽에 줄이 생기거나 사라지면 뒤 줄 번호가 밀리니 넉넉하게 잡는다
            self.dirty_lines = [min(lo, a), max(hi, b) + (b - a)]

    def _on_insert_text(self, _buf, it, text, _n):
        if not self.loading and text:
            start = self.buffer.get_iter_at_offset(it.get_offset() - len(text))
            if self.bold_mode:
                self.buffer.apply_tag(self.tag_bold, start, it)
            else:
                self.buffer.remove_tag(self.tag_bold, start, it)

        if "\n" in text and not self.loading and self.is_scenario() and not getattr(self, "_cache_timer", None):
            # 줄을 바꿀 때 인물·장소 목록을 갱신 (방금 처음 나온 인물도 바로 자동완성되게)
            self._cache_timer = GLib.timeout_add(200, self._cache_timeout)
        if text in (".", "-") and not self.sc_busy and not self.loading and self.cfg.get("smart_punct", True):
            GLib.idle_add(self._smart_punct, it.get_offset(), text)
        if text != "\t" or self.sc_busy or self.loading or not self.is_scenario():
            return
        GLib.idle_add(self._handle_typed_tab, it.get_offset(), self._tab_suggest)

    SMART_PUNCT = {".": ("...", "…"), "-": ("--", "—")}

    def _smart_punct(self, offset, ch):
        """... → …, -- → — (외울 키 없이 한국어 문장부호). 설정 → 정리 → 문장부호 자동에서 끈다."""
        pat, rep = self.SMART_PUNCT[ch]
        if offset < len(pat) or self.buffer.get_property("cursor-position") != offset:
            return False
        a = self.buffer.get_iter_at_offset(offset - len(pat))
        b = self.buffer.get_iter_at_offset(offset)
        if self.buffer.get_text(a, b, True) != pat:
            return False
        if ch == "-" and offset > len(pat):      # ---(구분선)이나 숫자 사이 -- 는 그대로
            c = self.buffer.get_iter_at_offset(offset - len(pat) - 1)
            if self.buffer.get_text(c, a, True) in ("-", "—"):
                return False
        self.sc_busy = True
        self.buffer.begin_user_action()
        self.buffer.delete(a, b)
        self.buffer.insert(self.buffer.get_iter_at_offset(offset - len(pat)), rep)
        self.buffer.end_user_action()
        self.sc_busy = False
        return False

    def _cache_timeout(self):
        self._cache_timer = None
        self._refresh_cache()
        return False

    def _handle_typed_tab(self, offset, suggest):
        """사용자가 친 Tab 한 글자를 지우고 시나리오 규칙대로 다시 처리."""
        a = self.buffer.get_iter_at_offset(offset - 1)
        b = self.buffer.get_iter_at_offset(offset)
        if self.buffer.get_text(a, b, True) != "\t":
            return False
        self.sc_busy = True
        self.buffer.begin_user_action()
        self.buffer.delete(a, b)
        self.buffer.place_cursor(self.buffer.get_iter_at_offset(offset - 1))
        self.suggest = suggest
        if not self.sc_tab():
            self.buffer.insert_at_cursor("\t")
        self.buffer.end_user_action()
        self.sc_busy = False
        self._update_suggest()
        self._update_status()
        return False

    def sc_tab(self):
        line = self._current_line()
        at_end = self._cursor_at_line_end()
        if self.suggest and at_end:
            rest, kind, _full = self.suggest
            self.buffer.insert_at_cursor(rest + ("\t" if kind == "name" else ""))
            self.suggest = None
            return True
        m = SC.SCENE_RE.match(line)
        if not line.strip():
            # 빈 줄 → 씬 헤딩
            s, _ = self._line_bounds()
            n = sum(1 for ln in self._text_upto(s).split("\n") if SC.SCENE_RE.match(ln)) + 1
            self.buffer.insert_at_cursor(f"S#{n} ")
            return True
        if m and not m.group(2).strip():
            # 비어 있는 씬 헤딩 → 다시 지문 줄로
            s, e = self._line_bounds()
            self.buffer.delete(s, e)
            return True
        if m:
            if at_end and " / " not in line:
                self.buffer.insert_at_cursor("" if line.endswith(" ") and line.rstrip().endswith("/") else " / ")
            return True
        if "\t" in line:
            return True   # 대사 줄에서는 아무것도 안 함 (탭이 두 개 생기지 않게)
        if at_end:
            self.buffer.insert_at_cursor("\t")   # 인물명 → 대사 칸
            return True
        return False

    def sc_shift_tab(self):
        line = self._current_line()
        if "\t" in line:
            s, e = self._line_bounds()
            self.buffer.delete(s, e)
            self.buffer.insert(s, line.replace("\t", " ", 1).strip() if line.startswith("\t") else line.replace("\t", " ", 1))
            return True
        return True

    def _text_upto(self, it):
        return self.buffer.get_text(self.buffer.get_start_iter(), it, True)

    def sc_extension(self, ext):
        line = self._current_line()
        s, e = self._line_bounds()
        if "\t" in line:
            name, _, rest = line.partition("\t")
            name = re.sub(r"\((V\.O\.|O\.S\.)\)$", "", name.rstrip())
            new = f"{name}{ext}\t{rest}"
        elif line.strip() and not SC.SCENE_RE.match(line):
            new = f"{line.rstrip()}{ext}\t"
        else:
            return
        self.buffer.begin_user_action()
        self.buffer.delete(s, e)
        self.buffer.insert(s, new)
        self.buffer.end_user_action()

    def move_scene(self, direction):
        it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        cur = it.get_line()
        lines = [ln for ln, _, _ in SC.scenes(self._text())]
        if direction > 0:
            nxt = [ln for ln in lines if ln > cur]
            target = nxt[0] if nxt else None
        else:
            prev = [ln for ln in lines if ln < cur]
            target = prev[-1] if prev else None
        if target is None:
            return
        res = self.buffer.get_iter_at_line(target)
        res = res[1] if isinstance(res, tuple) else res
        self.buffer.place_cursor(res)
        self.view.scroll_to_mark(self.buffer.get_insert(), 0.05, True, 0, 0.15)

    def _sc_normalize_buffer(self):
        renum = self.cfg.get("scenario_renumber", True) and not self.state["locks"].get(self.rel(self.current))
        norm = self.cfg.get("scenario_normalize", True)
        if not (renum or norm):
            return
        old = self._text().split("\n")
        new = SC.renumber_and_normalize("\n".join(old), renumber=renum, normalize=norm).split("\n")
        if old == new or len(old) != len(new):
            return
        cur_line = self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_line()
        changed = False
        self.buffer.begin_user_action()
        self.loading = True
        for i, (a, b) in enumerate(zip(old, new)):
            if a == b:
                continue
            if i == cur_line and not SC.SCENE_RE.match(a):
                continue   # 지금 쓰고 있는 줄은 건드리지 않는다 (씬 번호만 예외)
            if i == cur_line:
                # 씬 번호만 고치고 나머지는 그대로
                ma, mb = SC.SCENE_RE.match(a), SC.SCENE_RE.match(b)
                if mb and ma.group(1) != mb.group(1):
                    b = f"S#{mb.group(1)} " + a.split(" ", 1)[1] if " " in a else f"S#{mb.group(1)} "
                else:
                    continue
            self._replace_line_minimal(i, a, b)
            changed = True
        self.loading = False
        self.buffer.end_user_action()
        if changed:
            self.full_retag = True
            self.retag()

    def _replace_line_minimal(self, i, old, new):
        """줄을 통째로 바꾸지 않고 달라진 글자만 고친다 → 안 바뀐 글자의 굵게가 그대로 남는다."""
        res = self.buffer.get_iter_at_line(i)
        line_start = (res[1] if isinstance(res, tuple) else res).get_offset()
        ops = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
        for tag, i1, i2, j1, j2 in reversed(ops):      # 뒤에서부터 고쳐야 앞 위치가 안 밀린다
            if tag == "equal":
                continue
            a = self.buffer.get_iter_at_offset(line_start + i1)
            if i2 > i1:
                b = self.buffer.get_iter_at_offset(line_start + i2)
                self.buffer.delete(a, b)
                a = self.buffer.get_iter_at_offset(line_start + i1)
            if j2 > j1:
                self.buffer.insert(a, new[j1:j2])

    # ---------- 시나리오 표시
    def _name_width(self, text, bold=False):
        key = (text, bold, self.cfg["font"], self.cfg["font_size"], self.ui_scale)
        cache = self.__dict__.setdefault("_nw_cache", {})
        if key not in cache:
            if len(cache) > 500:
                cache.clear()
            cache[key] = self._name_width_raw(text, bold)
        return cache[key]

    def _name_width_raw(self, text, bold=False):
        lay = self.view.create_pango_layout(text)
        af = self.actual_font()
        desc = Pango.FontDescription()
        desc.set_family(af if af != "기본 글꼴" else "sans")
        desc.set_absolute_size(self.S(self.cfg["font_size"]) * Pango.SCALE)
        if bold:
            desc.set_weight(Pango.Weight.BOLD)
        lay.set_font_description(desc)
        return lay.get_pixel_extents()[1].width

    def _name_col(self):
        """인물명 칸 폭: 이 글에서 가장 긴 인물명(굵게) + 한 글자 여백.
        짧아도 한글 네 글자 폭은 둔다 (「버섯」 서식의 40pt). 너무 길면 화면 폭의 35%에서 자른다.
        → 짧은 이름이든 「재웅(V.O.)」 같은 긴 이름이든 대사 첫 글자가 한 줄로 맞는다."""
        w = self._name_width("가가가가")
        if self.is_scenario():
            names = {ln.split("\t", 1)[0].strip() for ln in self._text().split("\n")
                     if "\t" in ln and ln.split("\t", 1)[0].strip() and not ln.lstrip().startswith("//")}
            for nm in names:
                w = max(w, self._name_width(nm, bold=True))
        gap = self.S(self.cfg["font_size"])
        width = self.view.get_width() or self.S(1200)
        cap = int(width * 0.35)
        self._name_col_need = w + gap
        self._name_col_px = min(w + gap, cap)
        return self._name_col_px

    def _style_tags(self, theme):
        def mix(a, b, k):              # a를 b 쪽으로 k만큼 (집중 모드: 글자를 바탕색에 가깝게 확 죽인다)
            a, b = a.lstrip("#"), b.lstrip("#")
            return "#" + "".join(f"{round(int(a[i:i+2], 16) * (1 - k) + int(b[i:i+2], 16) * k):02x}" for i in (0, 2, 4))
        try:
            self.tag_unfocus.set_property("foreground", mix(theme["fg"], theme["bg"], 0.62))
        except (ValueError, KeyError):
            self.tag_unfocus.set_property("foreground", theme["dim"])
        col = self._name_col() if hasattr(self, "view") else 120
        self.tag_dialogue.set_property("left-margin", self.S(self.cfg["margin"]))  # Pango: 음수 indent = 첫 줄 그대로, 나머지 줄을 col만큼 들여씀
        self.tag_dialogue.set_property("indent", -col)
        tabs = Pango.TabArray.new(2, True)
        tabs.set_tab(0, Pango.TabAlign.LEFT, col)
        tabs.set_tab(1, Pango.TabAlign.LEFT, col * 2)
        self.tag_dialogue.set_property("tabs", tabs)
        self.tag_meta.set_property("foreground", theme["dim"])
        self.tag_note.set_property("foreground", theme["dim"])
        self.tag_gap.set_property("pixels-above-lines", self.S(self.cfg.get("sc_block_gap", 18)))

    def _retag_timeout(self):
        self.retag_timer = None
        if self.full_retag or self.dirty_lines is None or self.dirty_lines[0] < 12:
            self.retag()
        else:
            lo, hi = self.dirty_lines
            self.retag_lines(lo - 1, hi + 1)
        self.dirty_lines = None
        return False

    def _line_iters(self, i):
        res = self.buffer.get_iter_at_line(i)
        s = res[1] if isinstance(res, tuple) else res
        e = s.copy()
        if not e.ends_line():
            e.forward_to_line_end()
        return s, e

    def retag_lines(self, lo, hi):
        """바뀐 줄 근처만 다시 칠한다. 머리말(제목·작가)은 맨 앞 12줄 안이라 여기선 다루지 않는다."""
        if not self.is_scenario():
            return
        last = self.buffer.get_line_count() - 1
        lo, hi = max(0, lo), min(last, hi)
        s, _ = self._line_iters(lo)
        _, e = self._line_iters(hi)
        for t in (self.tag_scene, self.tag_name, self.tag_dialogue, self.tag_meta, self.tag_note, self.tag_gap):
            self.buffer.remove_tag(t, s, e)
        prev = self._sc_kind(self.buffer.get_text(*self._line_iters(lo - 1), True)) if lo > 0 else "blank"
        for i in range(lo, hi + 1):
            s, e = self._line_iters(i)
            ln = self.buffer.get_text(s, e, True)
            kind = self._sc_kind(ln)
            if self._sc_gap(prev, kind):
                self.buffer.apply_tag(self.tag_gap, s, e)
            prev = kind
            if not ln.strip():
                continue
            if SC.is_note(ln):
                self.buffer.apply_tag(self.tag_note, s, e)
                continue
            if SC.SCENE_RE.match(ln):
                self.buffer.apply_tag(self.tag_scene, s, e)
            elif "\t" in ln:
                self.buffer.apply_tag(self.tag_dialogue, s, e)
                ne = s.copy()
                ne.forward_chars(len(ln.split("\t", 1)[0]))
                self.buffer.apply_tag(self.tag_name, s, ne)
                nm = ln.split("\t", 1)[0].strip()
                if nm and self._name_width(nm, bold=True) + self.S(self.cfg["font_size"]) > getattr(self, "_name_col_need", 0):
                    theme = self._theme()
                    self._style_tags(theme)          # 더 긴 이름이 새로 생기면 대사 칸을 넓힌다

    @staticmethod
    def _sc_kind(ln):
        if not ln.strip():
            return "blank"
        if SC.is_note(ln):
            return "note"
        if SC.SCENE_RE.match(ln):
            return "scene"
        return "dialogue" if "\t" in ln else "action"

    @staticmethod
    def _sc_gap(prev, kind):
        """바로 윗줄과 종류가 다르면(씬 헤딩→지문, 지문↔대사 등) 위에 여백을 둔다. 빈 줄 다음은 이미 떨어져 있으니 안 둔다."""
        body = ("scene", "action", "dialogue")
        return prev in body and kind in body and prev != kind

    def _keep_words(self, lo=0, hi=None, fresh=True):
        """단어 중간에서 줄이 꺾인 곳만 찾아 그 낱말에 '여기서 줄 바꾸지 마' 표시를 붙인다.
        (낱말마다 다 붙이면 줄 배치가 열 배 넘게 무거워져서 타자가 밀린다 → 꺾인 낱말 몇 개만)"""
        if not (self._keep_ok and self.cfg.get("keep_words", True)):
            return
        last = self.buffer.get_line_count() - 1
        hi = last if hi is None else min(last, hi)
        lo = max(0, lo)
        tag, buf, view = self.tag_keep, self.buffer, self.view
        for i in range(lo, hi + 1):
            s, e = self._line_iters(i)
            if e.get_offset() - s.get_offset() < 8:
                continue
            buf.remove_tag(tag, s, e)
            for _round in range(60):                 # 한 번 고치면 뒤 줄이 다시 흐르니 더 없을 때까지
                s, e = self._line_iters(i)
                end_off = e.get_offset()
                it = s.copy()
                fixed = False
                while view.forward_display_line(it) and it.get_offset() < end_off:
                    cur = it.get_char()
                    pv = it.copy()
                    pv.backward_char()
                    if cur.isspace() or pv.get_char().isspace():
                        continue                     # 띄어쓰기에서 꺾였다 → 괜찮다
                    a, z = it.copy(), it.copy()
                    n = 0
                    while a.get_offset() > s.get_offset() and n < 24:
                        q = a.copy()
                        q.backward_char()
                        if q.get_char().isspace():
                            break
                        a = q
                        n += 1
                    while not z.ends_line() and not z.get_char().isspace() and n < 24:
                        z.forward_char()
                        n += 1
                    if n >= 24:
                        continue                     # 아주 긴 덩어리(주소 등)는 그냥 꺾이게 둔다
                    buf.apply_tag(tag, a, z)
                    fixed = True
                    break
                if not fixed:
                    break

    def _keep_ready(self):
        return self.stack.get_visible_child_name() == "editor" and self.view.get_width() > 50

    def _keep_resume(self):
        if self._keep_ready() and getattr(self, "_keep_pending", False):
            self._keep_pending = False
            self._keep_words_all()
        return False

    def _keep_words_all(self):
        """글 전체: 쉬는 틈에 두 문단씩 (커서 근처부터). 화면을 멈추지 않는다."""
        if not (self._keep_ok and self.cfg.get("keep_words", True)):
            return
        if not self._keep_ready():
            self._keep_pending = True                # 글 화면이 보이면 그때
            if self.stack.get_visible_child_name() == "editor":
                GLib.timeout_add(120, self._keep_resume)     # 화면은 떴는데 아직 크기가 안 잡힌 경우
            return
        self._keep_gen = getattr(self, "_keep_gen", 0) + 1
        gen = self._keep_gen
        last = self.buffer.get_line_count() - 1
        cur = self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_line()
        order = sorted(range(0, last + 1), key=lambda i: (abs(i - cur) > 15, i))   # 커서 앞뒤 15문단 먼저
        chunks = [order[k:k + 2] for k in range(0, len(order), 2)]

        def step():
            if gen != self._keep_gen or not chunks:
                return False
            if not self._keep_ready():               # 도중에 다른 화면으로 가면 돌아왔을 때 처음부터
                self._keep_pending = True
                return False
            for i in chunks.pop(0):
                if i <= self.buffer.get_line_count() - 1:
                    self._keep_words(i, i)
            return bool(chunks)
        GLib.idle_add(step, priority=GLib.PRIORITY_LOW)

    def _keep_range(self, buf, tag, s, e):
        """s~e 사이의 낱말마다 '여기서 줄 바꾸지 마' 표시를 붙인다."""
        if not (self._keep_ok and self.cfg.get("keep_words", True)):
            return
        buf.remove_tag(tag, s, e)
        base = s.get_offset()
        for m in re.finditer(r"\S{2,24}", buf.get_text(s, e, True)):
            buf.apply_tag(tag, buf.get_iter_at_offset(base + m.start()),
                          buf.get_iter_at_offset(base + m.end()))

    def _ai_keep_tail(self, whole=False):
        b = self.ai_buf
        e = b.get_end_iter()
        s = b.get_start_iter() if whole else b.get_iter_at_line(max(0, e.get_line()))
        if not whole and isinstance(s, tuple):
            s = s[1]
        self._keep_range(b, self.ai_tag_keep, s, e)

    def _keep_timeout(self):
        self._keep_timer = None
        if not self._keep_ready():
            return False
        line = self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_line()
        self._keep_words(line, line, fresh=False)
        return False

    def retag(self):
        self.full_retag = False
        if getattr(self, "_keep_need_all", True):
            self._keep_need_all = False
            self._keep_words_all()
        theme = self._theme()
        self._style_tags(theme)
        start, end = self.buffer.get_bounds()
        for t in (self.tag_scene, self.tag_name, self.tag_dialogue, self.tag_meta, self.tag_note, self.tag_gap):
            self.buffer.remove_tag(t, start, end)
        if not self.is_scenario():
            return
        lines = self._text().split("\n")
        prev = "blank"
        for i, item in enumerate(SC.classify(lines)):
            kind = item[0]
            res = self.buffer.get_iter_at_line(i)
            s = res[1] if isinstance(res, tuple) else res
            e = s.copy()
            if not e.ends_line():
                e.forward_to_line_end()
            if self._sc_gap(prev, kind):
                self.buffer.apply_tag(self.tag_gap, s, e)
            prev = kind
            if kind in ("blank", "action"):
                continue
            if kind == "scene":
                self.buffer.apply_tag(self.tag_scene, s, e)
            elif kind == "meta":
                self.buffer.apply_tag(self.tag_meta, s, e)
            elif kind == "note":
                self.buffer.apply_tag(self.tag_note, s, e)
            elif kind == "dialogue":
                self.buffer.apply_tag(self.tag_dialogue, s, e)
                n = len(item[1].split("\t", 1)[0])
                ne = s.copy()
                ne.forward_chars(n)
                self.buffer.apply_tag(self.tag_name, s, ne)

    # ---------- 내보내기
    EXPORT_FONTS = ["KoPubWorldDotum", "KoPubWorld돋움체", "NanumGothic", "나눔고딕", "Apple SD Gothic Neo", "Noto Sans CJK KR", "Noto Sans KR"]

    def export_font(self):
        want = self.cfg.get("export_font", "auto")
        names = self.EXPORT_FONTS if want in ("", "auto") else [want] + self.EXPORT_FONTS
        ctx = self.get_pango_context()
        fm = ctx.get_font_map()
        for name in names:
            try:
                font = fm.load_font(ctx, Pango.FontDescription.from_string(name + " 12"))
                if font and font.describe().get_family() == name and self._has(font, "가"):
                    return name
            except Exception:
                continue
        return "sans-serif"

    def do_export(self, kind):
        if not self.current:
            return
        self.save()
        text = self._serialized()
        EXPORTS.mkdir(parents=True, exist_ok=True)
        path = unique_path(EXPORTS / f"{self.current.stem}.{kind}")
        font = self.export_font()
        try:
            if self.is_scenario():
                title = SC.meta_of(text).get("제목") or self.current.stem
                if kind == "pdf":
                    SC.export_pdf(text, str(path), font, self.cfg["export_title_page"], self.cfg["export_page_numbers"], title)
                else:
                    SC.export_docx(text, str(path), font, self.cfg["export_title_page"], self.cfg["export_page_numbers"], title)
            else:
                if kind == "pdf":
                    SC.export_pdf_prose(text, str(path), font, self.cfg["export_page_numbers"])
                else:
                    SC.export_docx_prose(text, str(path), font, self.cfg["export_page_numbers"])
        except Exception as ex:  # 내보내기 실패가 편집을 막지 않게
            self.close_menu()
            self.flash(f"내보내기 실패: {ex}", 6)
            return
        self.close_menu()
        self.flash(f"내보냄 → exports/{path.name}", 5)
        # 내보낸 파일도 바로 드라이브에 올린다 (예전엔 글을 고친 뒤 다음 백업 때까지 기다렸다)
        self.backup_dirty = True
        if self.cfg["backup"].get("enabled") and self.cfg["backup"].get("periodic"):
            self.backup()

    # ---------- 글꼴
    FALLBACK_FONTS = "NanumGothic, Apple SD Gothic Neo, Noto Sans CJK KR, sans-serif"  # 없는 글자는 이 순서로 대신 표시

    def font_name(self):
        return self.cfg["font"].split(",")[0].strip().strip("'\"")

    def actual_font(self):
        """설정한 글꼴 목록 중 이 컴퓨터에서 실제로 한글에 쓰이는 글꼴 이름. (글꼴 설정이 바뀔 때만 다시 찾는다)"""
        key = self.cfg["font"]
        cached = getattr(self, "_af_cache", None)
        if cached and cached[0] == key:
            return cached[1]
        name = self._actual_font_lookup()
        self._af_cache = (key, name)
        return name

    def _actual_font_lookup(self):
        ctx = self.get_pango_context()
        fm = ctx.get_font_map()
        for name in [n.strip().strip("'\"") for n in self.cfg["font"].split(",")]:
            try:
                font = fm.load_font(ctx, Pango.FontDescription.from_string(name + " 12"))
                if font and font.describe().get_family() == name and self._has(font, "가"):
                    return name
            except Exception:
                continue
        return "기본 글꼴"

    _font_cache = None

    def _scan_fonts_bg(self):
        """한글 글꼴 목록. fontconfig(fc-list)에 물어봐서 글꼴 파일을 하나하나 열지 않는다.
        (맥에서 수백 개 글꼴을 다 열면 멈추거나 꺼질 수 있다)"""
        names = None
        exe = shutil.which("fc-list") or next((p for p in ("/opt/homebrew/bin/fc-list", "/usr/local/bin/fc-list")
                                               if os.path.exists(p)), None)
        if exe:
            try:
                r = subprocess.run([exe, ":lang=ko", "family"], capture_output=True, text=True, timeout=60)
                names = set()
                for ln in r.stdout.splitlines():
                    for part in ln.split(","):
                        part = part.strip()
                        if part and not part.startswith("."):
                            names.add(part)
            except (OSError, subprocess.TimeoutExpired):
                names = None
        GLib.idle_add(self._scan_fonts_done, names)

    def _scan_fonts_done(self, names):
        pango_fams = {f.get_name() for f in self.get_pango_context().get_font_map().list_families()}
        if names is None:
            fams = self.korean_fonts(limit=150)      # fc-list가 없을 때만 (적은 수만 확인)
        else:
            fams = sorted(n for n in names if n in pango_fams)
        bundled = [n for n in ("Limgul 12", "Limgul 13") if n in pango_fams]
        self._font_cache = sorted(set(fams) | set(bundled))
        if self.stack.get_visible_child_name() == "menu" and self.menu_mode and self.menu_mode[0] == "fonts":
            self.show_menu("fonts", "ready", back=self.menu_back)
        return False

    def korean_fonts(self, limit=None):
        ctx = self.get_pango_context()
        out = set()
        skip = ("emoji", "symbol", "lastresort", "wingding", "webding", "dingbat", "music", "math")
        fams = [f for f in ctx.get_font_map().list_families()
                if not any(k in f.get_name().lower() for k in skip)]
        for fam in fams[:limit] if limit else fams:
            name = fam.get_name()
            try:
                font = ctx.get_font_map().load_font(ctx, Pango.FontDescription.from_string(name + " 12"))
                if font and self._has(font, "가") and self._has(font, "한"):
                    real = font.describe().get_family()
                    if real == name and not name.startswith("."):
                        out.add(name)
            except Exception:
                continue
        return list(out)

    @staticmethod
    def _has(font, ch):
        try:
            return font.has_char(ch)
        except TypeError:
            return font.has_char(ord(ch))

    def _font_step(self):
        try:
            name = self.actual_font()
        except Exception:
            name = None
        return PIXEL_FONT_STEP.get(name) or self.cfg.get("font_size_step", 2)

    def set_font(self, family, save=False):
        self.cfg["font"] = f"'{family}', {self.FALLBACK_FONTS}"
        st = PIXEL_FONT_STEP.get(family)
        if st:     # 픽셀 글꼴이면 크기를 그 글꼴의 배수로 맞춘다
            self.cfg["font_size"] = max(st, round(self.cfg["font_size"] / st) * st)
        self._apply_style()
        if save:
            save_json(CONFIG_PATH, self.cfg)

    def _on_menu_select(self, _lb, row):
        if row is not None and self.pv_box.get_visible():
            # 노브를 빨리 돌리면 멈춘 뒤에 한 번만 읽는다
            if self.pv_timer:
                GLib.source_remove(self.pv_timer)
            idx = row.get_index()
            self.pv_timer = GLib.timeout_add(90, self._show_preview, idx)
        if row is None or not self.menu_mode or self.menu_mode[0] != "fonts":
            return
        item = self.menu_items[row.get_index()]
        if item[1] == "font":
            self.set_font(item[2])

    # ---------- 화면
    def cycle_theme(self):
        names = list(self.cfg["themes"].keys())
        i = names.index(self.cfg["theme"]) if self.cfg["theme"] in names else 0
        self.cfg["theme"] = names[(i + 1) % len(names)]
        save_json(CONFIG_PATH, self.cfg)
        self._apply_style()
        GLib.timeout_add_seconds(2, self._splash_refresh)      # 부팅 그림도 새 색으로
        self.flash("테마: " + self.cfg["themes"][self.cfg["theme"]]["name"])

    def flash(self, msg, secs=2):
        self._flash_msg = msg
        self._flash_until = time.time() + secs
        self._update_status()

    def _draw_sprint(self, _area, cr, w, h):
        """포모도로 막대: 열 칸, 남은 시간만큼 채워져 있다가 하나씩 꺼진다. 마지막 1분은 빨갛게."""
        sp = self.sprint
        if not sp:
            return
        t = self._theme()

        def rgb(hx):
            hx = hx.lstrip("#")
            return tuple(int(hx[i:i + 2], 16) / 255 for i in (0, 2, 4))
        fg = rgb(t["fg"])
        total = max(1, sp["mins"] * 60)
        left = max(0.0, sp["end"] - time.time())
        cells, gap = 10, max(1, round(w * 0.025))
        cw = (w - gap * (cells - 1)) / cells
        on = left / total * cells
        col = (0.88, 0.33, 0.23) if left < 60 else fg
        for i in range(cells):
            x = round(i * (cw + gap))
            if i < int(on):
                cr.set_source_rgb(*col)
            elif i < on:                                  # 지금 줄어드는 칸은 반쯤
                cr.set_source_rgba(*col, 0.25 + 0.75 * (on - int(on)))
            else:
                cr.set_source_rgba(*fg, 0.2)
            cr.rectangle(x, 0, round(cw), h)
            cr.fill()

    def toggle_sprint(self):
        if self.sprint:
            self._end_sprint(stopped=True)
            return
        mins = self.cfg.get("sprint_min", 25)
        self.sprint = {"end": time.time() + mins * 60, "mins": mins,
                       "base": self.state["today"].get(date.today().isoformat(), 0)}
        self.flash(f"스프린트 시작 · {mins}분 · Ctrl+R 멈추기", 3)
        self._update_status()

    def _end_sprint(self, stopped=False):
        sp, self.sprint = self.sprint, None
        gained = max(0, self.state["today"].get(date.today().isoformat(), 0) - sp["base"])
        used = sp["mins"] - max(0, int(sp["end"] - time.time())) // 60
        hist = self.state.setdefault("sprints", [])
        hist.append({"date": date.today().isoformat(), "min": used, "chars": gained})
        del hist[:-100]
        save_json(STATE_PATH, self.state)
        self.flash(f"스프린트 {'멈춤' if stopped else '끝'} · {used}분 동안 {gained:,}자", 8)
        self._update_status()

    # ---------- 일기 연속 기록 (잔디 달력)
    def _streak_cfg(self):
        return {**DEFAULT_CONFIG["streak"], **(self.cfg.get("streak") or {})}

    def _diary_backfill(self):
        """처음 한 번: 이미 있는 일기 파일의 마지막 수정일을 '쓴 날'로 채운다."""
        if self.state.get("diary_backfilled"):
            return
        diary = self.state.setdefault("diary", {})
        folder = self._streak_cfg()["folder"]
        for p in self.files_in(folder):
            try:
                k = date.fromtimestamp(p.stat().st_mtime).isoformat()
                n = sum(1 for ch in p.read_text(encoding="utf-8") if not ch.isspace())
            except OSError:
                continue
            diary[k] = max(diary.get(k, 0), n)
        self.state["diary_backfilled"] = True
        save_json(STATE_PATH, self.state)

    def _streak_info(self, today=None):
        """연속 일수, 최고 기록, 이번 달 남은 쉼표, 날짜별 상태('w' 쓴 날 / 'r' 쉼표)."""
        from datetime import timedelta
        sc = self._streak_cfg()
        today = today or date.today()
        diary = self.state.get("diary", {})
        done = {k for k, n in diary.items() if n >= sc["min_chars"]}
        info = {"cur": 0, "best": 0, "rests_left": sc["rests_per_month"], "status": {},
                "today_done": today.isoformat() in done}
        if not done:
            return info
        d = min(date.fromisoformat(k) for k in done)
        used, cur, best = {}, 0, 0
        while d <= today:
            k = d.isoformat()
            if k in done:
                cur += 1
                info["status"][k] = "w"
            elif d < today:
                m = k[:7]
                if cur > 0 and used.get(m, 0) < sc["rests_per_month"]:
                    used[m] = used.get(m, 0) + 1          # 쉼표: 연속은 이어지고 날 수는 늘지 않는다
                    info["status"][k] = "r"
                else:
                    cur = 0
            best = max(best, cur)
            d += timedelta(days=1)
        info.update(cur=cur, best=best, rests_left=sc["rests_per_month"] - used.get(today.isoformat()[:7], 0))
        return info

    def _streak_flash(self):
        cur = self._streak_info()["cur"]
        self.flash(f"오늘 일기 완료 · 연속 {cur}일", 3)
        return False

    def _streak_text(self, info):
        if info["today_done"]:
            head = f"일기 연속 {info['cur']}일"
        elif info["cur"]:
            head = f"일기 연속 {info['cur']}일 · 오늘 쓰면 {info['cur'] + 1}일"
        else:
            head = "오늘 일기를 쓰면 연속 1일"
        tail = f"최고 {info['best']}일 · 쉼표 {info['rests_left']}번 남음"
        return head, tail

    def _heatmap(self, info, weeks=53, cell=8, gap=2):
        """최근 1년(53주) 잔디. 열 = 주(월~일), 행 = 요일."""
        from datetime import timedelta
        S = self.S
        cell, gap = S(cell), S(gap)
        t = self._theme()
        today = date.today()
        start = today - timedelta(days=today.weekday() + 7 * (weeks - 1))
        diary = self.state.get("diary", {})
        minc = self._streak_cfg()["min_chars"]

        def rgb(hexs):
            h = hexs.lstrip("#")
            return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
        fg, dim, bg = rgb(t["fg"]), rgb(t["dim"]), rgb(t["bg"])

        def draw(_area, cr, _w, _h):
            for w in range(weeks):
                for wd in range(7):
                    d = start + timedelta(days=7 * w + wd)
                    if d > today:
                        continue
                    k = d.isoformat()
                    x, y = w * (cell + gap), wd * (cell + gap)
                    st = info["status"].get(k)
                    n = diary.get(k, 0)
                    if st == "w":
                        a = 0.45 if n < minc * 10 else (0.7 if n < minc * 30 else 1.0)
                        cr.set_source_rgba(*fg, a)
                        cr.rectangle(x, y, cell, cell)
                        cr.fill()
                    elif st == "r":                     # 쉼표: 가운데 점
                        cr.set_source_rgba(*dim, 0.25)
                        cr.rectangle(x, y, cell, cell)
                        cr.fill()
                        cr.set_source_rgba(*fg, 0.8)
                        cr.arc(x + cell / 2, y + cell / 2, cell / 5, 0, 6.2832)
                        cr.fill()
                    else:                               # 안 쓴 날: 화면을 어둡게 해도 보이게
                        cr.set_source_rgba(*fg, 0.28)
                        cr.rectangle(x, y, cell, cell)
                        cr.fill()
                    if d == today:                      # 오늘: 테두리
                        cr.set_source_rgba(*fg, 1)
                        cr.set_line_width(max(1, S(1.5)))
                        cr.rectangle(x + 0.5, y + 0.5, cell - 1, cell - 1)
                        cr.stroke()

        area = Gtk.DrawingArea()
        area.set_content_width(weeks * (cell + gap) - gap)
        area.set_content_height(7 * (cell + gap) - gap)
        area.set_draw_func(draw)
        return area

    def _week_bars(self):
        """첫 화면용: 최근 7일 쓴 양을 막대 글자로."""
        from datetime import timedelta
        days = [(date.today() - timedelta(days=k)).isoformat() for k in range(6, -1, -1)]
        vals = [self.state["today"].get(d, 0) for d in days]
        top = max(vals) or 1
        blocks = "▁▂▃▄▅▆▇█"
        bars = "".join(blocks[min(7, v * 8 // (top + 1))] if v else "·" for v in vals)
        return bars, vals[-1], sum(vals)

    def show_help(self, tab=0):
        if self.stack.get_visible_child_name() != "help":
            self.help_from = self.stack.get_visible_child_name()
        while (child := self.help_box.get_first_child()) is not None:
            self.help_box.remove(child)
        S = self.S
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.set_vexpand(True)
        outer.add_css_class("mj-pip")
        cols = [
            ("쓰기", [("Esc / 노브 누르기", "첫 화면 · 두 번 = 잠자기"), ("Ctrl+B", "굵게"), ("Ctrl+K", "집중 모드"),
                    ("Ctrl+F", "찾기"), ("Ctrl+Shift+F", "모든 글에서 찾기"), ("Ctrl+R", "스프린트 (어디서나)"),
                    ("Ctrl+P", "맞춤법 (한 번 더 = 다음)"), ("Ctrl+G", "어디서든 메모 한 줄"),
                    ("Ctrl+I / 노브2", "정보 바꾸기"), ("Ctrl+Z / Y", "되돌리기 / 다시"),
                    ("Ctrl+H (첫 화면은 H)", "이 단축키 보기")]),
            ("시나리오", [("빈 줄에서 Tab", "씬 헤딩"), ("장소 + Tab", " / 시간"), ("이름 + Tab", "대사 칸"),
                       ("Shift+Tab", "대사 → 지문"), ("Ctrl+Shift+V / O", "(V.O.) / (O.S.)"),
                       ("Ctrl+L", "씬 목록"), ("Ctrl+D", "대사 꺼내 쓰기"), ("// 메모", "씬 메모 (내보내기 제외)")]),
            ("기타", [("Ctrl+N", "새 글"), ("Ctrl+1~9", "폴더"), ("Ctrl+E", "내보내기"),
                    ("Ctrl+Shift+B", "지금 백업"), ("Ctrl+T", "테마"), ("Ctrl + / −", "글자 크기"),
                    ("노브 길게 / 3초", "잠자기 / 전원 끄기"), ("목록에서 M", "다른 폴더로 옮기기"),
                    ("F12 / Ctrl+J", "AI 대화")]),
        ]
        self.help_tab = tab % len(cols)
        outer.append(self._pip_tabs([h for h, _r in cols], self.help_tab))
        rows = cols[self.help_tab][1]
        body = Gtk.Box(spacing=S(42))
        body.set_vexpand(True)
        half = (len(rows) + 1) // 2
        for part in (rows[:half], rows[half:]):         # 두 줄로 나눠서 한 화면에
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            col.set_hexpand(True)
            for k, d in part:
                r = Gtk.Box(spacing=S(16))
                r.add_css_class("mj-prow")
                a = Gtk.Label(label=k, xalign=0)
                a.set_size_request(S(250), -1)
                b = Gtk.Label(label=d, xalign=0)
                b.add_css_class("mj-pk")
                b.set_hexpand(True)
                b.set_ellipsize(Pango.EllipsizeMode.END)
                r.append(a)
                r.append(b)
                col.append(r)
            body.append(col)
        outer.append(body)
        outer.append(self._pip_foot(["← → 탭"], ["아무 키나 누르면 닫혀"]))
        self.help_box.append(outer)
        self.stack.set_visible_child_name("help")
        self.help_box.grab_focus()

    def _tick(self):
        if self.sprint and time.time() >= self.sprint["end"]:
            self._end_sprint()
        mins = self.cfg.get("auto_sleep_min", 15)
        if mins and not self.sleeping and time.time() - self.last_input > mins * 60:
            self.sleep_device()
        if not self.sleeping:
            self._update_status()
        return True

    # 리튬이온 1셀(병렬) 전압 → 잔량 %. 기기가 켜져 전기를 쓰는 상태 기준 (쉴 때보다 0.1V쯤 낮게 읽힌다).
    # 이 쉴드는 4.1V 언저리에서 충전을 멈추고, 켜면 4.0V 근처로 처진다 → 그때가 100%.
    LIION_CURVE = [(4.02, 100), (3.95, 90), (3.88, 80), (3.82, 70), (3.76, 60), (3.71, 50),
                   (3.66, 40), (3.61, 30), (3.56, 20), (3.47, 10), (3.38, 5), (3.25, 0)]

    def _battery(self):
        for p in Path("/sys/class/power_supply").glob("*/capacity"):
            try:
                return int(p.read_text().strip())
            except (OSError, ValueError):
                pass
        v = self._read_ina219()
        if v is None:
            return None
        hist = getattr(self, "_volt_hist", [])
        hist = (hist + [v])[-5:]               # 다섯 번 평균 (타이핑 부하로 출렁이는 것 줄이기)
        self._volt_hist = hist
        v = sum(hist) / len(hist)
        curve = self.LIION_CURVE
        if v >= curve[0][0]:
            pct = 100
        elif v <= curve[-1][0]:
            pct = 0
        else:
            pct = 0
            for (v1, p1), (v2, p2) in zip(curve, curve[1:]):
                if v2 <= v <= v1:
                    pct = round(p2 + (p1 - p2) * (v - v2) / (v1 - v2))
                    break
        self._check_low_battery(pct)
        return pct

    def _read_ina219(self):
        cfg = self.cfg.get("battery_sensor") or {}
        if IS_MAC or cfg.get("type", "ina219") != "ina219":
            return None
        dev = f"/dev/i2c-{cfg.get('bus', 1)}"
        if not os.path.exists(dev):
            return None
        try:
            import fcntl
            fd = os.open(dev, os.O_RDWR)
            try:
                fcntl.ioctl(fd, 0x0703, int(cfg.get("addr", 64)))   # I2C_SLAVE
                os.write(fd, bytes([0x02]))                         # 버스 전압 레지스터
                hi, lo = os.read(fd, 2)
            finally:
                os.close(fd)
            v = (((hi << 8) | lo) >> 3) * 0.004
            return v if 2.5 < v < 4.5 else None
        except (OSError, ValueError):
            return None

    def _check_low_battery(self, pct):
        if pct <= self.cfg.get("battery_off_pct", 3) and not getattr(self, "_shutting_down", False):
            self.flash("배터리가 다 됐어 · 저장하고 끌게", 30)
            GLib.timeout_add_seconds(3, lambda: self.power_off() and False)
        elif pct <= self.cfg.get("battery_low_pct", 10) and not getattr(self, "_low_warned", False):
            self._low_warned = True
            self.flash(f"배터리 {pct}% · 충전해줘", 8)
        elif pct > self.cfg.get("battery_low_pct", 10) + 5:
            self._low_warned = False

    # ---------- 소프트웨어 업데이트 · 키보드 배열 (맥 없이 기기에서)
    def _up_version(self):
        try:
            return (APP_DIR / "VERSION").read_text().strip()
        except OSError:
            return "?"

    def _up_prev(self):
        try:
            return (APP_DIR / ".prev" / "VERSION").read_text().strip()
        except OSError:
            return None

    def software_update(self):
        if getattr(self, "_updating", False):
            return
        try:
            import mj_update  # noqa: F401
        except ImportError:
            self.flash("업데이트 도구(mj_update.py)가 없어 — install.sh를 한 번 돌려줘", 5)
            return
        self._updating = True
        self.save()
        self._flush_io()
        self.flash("업데이트 확인 중…", 60)
        if IS_MAC or not shutil.which("nmcli"):
            threading.Thread(target=self._update_worker, args=(True,), daemon=True).start()
        else:
            threading.Thread(target=self._wifi_up_then, args=(self._update_go,), daemon=True).start()

    def _update_go(self, connected):
        if not connected:
            self._updating = False
            self.flash("와이파이에 연결이 안 돼서 업데이트 못 했어", 5)
            return
        threading.Thread(target=self._update_worker, args=(connected,), daemon=True).start()

    def _update_worker(self, _connected):
        import mj_update
        try:
            restart, msg = mj_update.update(log=lambda m: GLib.idle_add(lambda: self.flash(m, 60) and False))
        except Exception as ex:   # noqa: BLE001
            restart, msg = False, f"업데이트 실패: {ex}"
        GLib.idle_add(lambda: self._update_done(restart, msg) and False)

    def _update_done(self, restart, msg):
        self._updating = False
        if not restart or IS_MAC:
            self.flash(msg, 6)
            if self.stack.get_visible_child_name() == "home":
                self._render_home()
            return
        self.flash(msg + " · 3초 뒤 다시 켜져", 6)
        self.save()
        self._flush_io()
        GLib.timeout_add_seconds(3, lambda: self.get_application().quit() and False)

    def software_rollback(self):
        prev = self._up_prev()
        if not prev:
            self.flash("되돌릴 전 버전이 없어", 3)
            return
        if time.time() - getattr(self, "_rb_armed", 0) > 3:
            self._rb_armed = time.time()
            self.flash(f"한 번 더 Enter를 누르면 {prev}(으)로 되돌려", 3)
            return
        self._rb_armed = 0
        try:
            import mj_update
            msg = mj_update.rollback()
        except Exception as ex:   # noqa: BLE001
            self.flash(f"되돌리기 실패: {ex}", 5)
            return
        self._update_done(True, msg)

    # ---------- 타자 연습 (새 키 배열에 손 익히기)
    TY_MODES = {"drill": "자리 연습", "word": "낱말 연습", "pilsa": "필사"}
    TY_LINES = 10

    def _build_typing(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("mj-ty")
        self.ty_head = Gtk.Label(xalign=0)
        self.ty_head.add_css_class("mj-dim")
        self.ty_head.set_ellipsize(Pango.EllipsizeMode.END)    # 긴 줄이 화면 폭을 밀어내 양쪽이 잘리지 않게
        box.append(self.ty_head)
        self.ty_target = Gtk.Label(xalign=0)
        self.ty_target.add_css_class("mj-ty-target")
        self.ty_target.set_wrap(True)
        self.ty_target.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        box.append(self.ty_target)
        self.ty_input = Gtk.TextView()
        self.ty_input.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.ty_input.set_accepts_tab(False)
        self.ty_input.add_css_class("mj-ty-input")
        self.ty_preedit = ""

        def on_pre(_v, t):
            self.ty_preedit = t or ""
            self._ty_update()
        self.ty_input.connect("preedit-changed", on_pre)
        self.ty_input.get_buffer().connect("changed", lambda *_a: self._ty_update())
        box.append(self.ty_input)
        self.ty_grid = Gtk.Grid()
        self.ty_grid.set_column_homogeneous(True)
        self.ty_grid.set_row_spacing(self.S(3))
        self.ty_grid.set_column_spacing(self.S(3))
        self.ty_grid.set_vexpand(True)
        self.ty_grid.set_valign(Gtk.Align.END)
        self.ty_keys = {}
        self.ty_grid.set_visible(False)          # 실물 키보드가 있으니 자판 그림은 안 보인다
        box.append(self.ty_grid)
        self.ty_after = Gtk.Label(xalign=0, yalign=0)    # 필사: 다음에 칠 줄들을 흐리게 미리
        self.ty_after.add_css_class("mj-ty-after")
        self.ty_after.set_wrap(True)
        self.ty_after.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.ty_after.set_vexpand(True)
        self.ty_after.set_valign(Gtk.Align.START)
        box.append(self.ty_after)
        self.stack.add_named(box, "typing")
        self.ty_mode = "drill"
        self.ty_line = ""
        self.ty_count = 0
        self.ty_t0 = None
        self.ty_results = []
        self.ty_back = "home"

    def _ty_layout(self):
        """키보드 그림에 쓸 기본층 4줄 (지금 키보드에 넣은 배열 파일에서)."""
        rows = None
        try:
            import mj_keymap
            rows = mj_keymap.read_layer(0)          # 키보드에 지금 들어 있는 그대로
        except Exception:   # noqa: BLE001 — 못 읽으면 마지막에 넣은 배열 파일로
            rows = None
        path = KEYMAPS / f"{self.state.get('keymap') or 'microjournal_hangul_v3'}.vil"
        try:
            rows = rows or json.loads(path.read_text(encoding="utf-8"))["layout"][0][:4]
        except (OSError, ValueError, KeyError, IndexError):
            rows = [["ESC", *"QWERTYUIOP", "BSPC"], ["SLSH", *"ASDFGHJKL", "SCLN", "QUOT"],
                    ["LSFT", "LSFT", *"ZXCVBNM", "COMM", "DOT", "ENT"],
                    ["LCTL", "TAB", "LALT", "LANG1", "LOWER", "SPC", "SPC", "RAISE", "LEFT", "UP", "DOWN", "RGHT"]]
        special = {31774: "ENT", 31863: "LOWER", 31864: "RAISE", "SC_SENT": "ENT", "KC_SFTENT": "ENT",
                   "TL_LOWR": "LOWER", "TL_UPPR": "RAISE", "QK_TRI_LAYER_LOWER": "LOWER",
                   "QK_TRI_LAYER_UPPER": "RAISE", "KC_ENTER": "ENT", "KC_SPACE": "SPC", "KC_LEFT_SHIFT": "LSFT"}
        out = []
        for row in rows:
            r = []
            for k in row:
                if k in special:
                    r.append(special[k])
                elif isinstance(k, str):
                    r.append(k[3:] if k.startswith("KC_") else k)
                else:
                    r.append(str(k))
            out.append(r)
        return out

    TY_LABEL = {"ESC": "Esc", "BSPC": "⌫", "SLSH": "/", "SCLN": ";", "QUOT": "'", "LSFT": "Shift", "RSFT": "Shift",
                "COMM": ",", "DOT": ".", "ENT": "Enter", "LCTL": "Ctrl", "TAB": "Tab", "LALT": "Alt",
                "LANG1": "한영", "LNG1": "한영", "LOWER": "Lower", "RAISE": "Raise", "SPC": "", "LEFT": "←", "UP": "↑",
                "DOWN": "↓", "RGHT": "→", "MINS": "-", "EQL": "=", "GRV": "`", "LBRC": "[", "RBRC": "]", "BSLS": "\\"}

    def _ty_render_kb(self):
        child = self.ty_grid.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.ty_grid.remove(child)
            child = nxt
        self.ty_keys = {}
        jamo = {v: k for k, v in TY.JAMO_KEY.items()}
        for r, row in enumerate(self._ty_layout()):
            for c, k in enumerate(row):
                txt = self.TY_LABEL.get(k, k)
                if k in jamo:
                    txt = f"{k} {jamo[k]}"
                lb = Gtk.Label(label=txt)
                lb.add_css_class("mj-ty-key")
                self.ty_grid.attach(lb, c, r, 1, 1)
                self.ty_keys.setdefault(k, []).append(lb)

    def open_typing(self, mode="drill", path=None):
        self.save()
        self.ty_mode = mode
        self.ty_path = path
        self.ty_text = ""
        if path is not None:
            try:
                self.ty_text = path.read_text(encoding="utf-8")
            except OSError:
                self.flash("글을 못 열었어", 3)
                return
            self.ty_rel = str(path.relative_to(DOCS))
            self.ty_pos = self._ty_marks().get(self.ty_rel, 0)
            if self.ty_pos >= len(self.ty_text.rstrip()):
                self.ty_pos = 0                       # 다 쳤으면 처음부터 다시
        self.ty_count = 0
        self.ty_results = []
        self.ty_back = "settings" if self.stack.get_visible_child_name() == "home" else "home"
        self.stack.set_visible_child_name("typing")
        self._ty_next_line()
        self.ty_input.grab_focus()

    def _ty_stats(self):
        return TY.Stats(self.state.setdefault("typing", {}))

    def _ty_marks(self):
        return self.state.setdefault("typing", {}).setdefault("pilsa", {})

    def _ty_next_line(self):
        if self.ty_mode == "pilsa":
            self.ty_line, self.ty_next_pos = TY.pilsa_chunk(self.ty_text, self.ty_pos)
            if not self.ty_line:
                self._ty_marks()[self.ty_rel] = len(self.ty_text)
                save_json(STATE_PATH, self.state)
                self.ty_line = "(끝까지 다 쳤어)"
                self._ty_end()
                return
        elif self.ty_mode == "drill":
            self.ty_line = TY.drill_line(self._ty_stats().focus())
        elif self.ty_mode == "word":
            self.ty_line = TY.word_line()
        self.ty_t0 = None
        after = []
        if self.ty_mode == "pilsa":
            pos = self.ty_next_pos
            for _ in range(3):
                ln, pos = TY.pilsa_chunk(self.ty_text, pos)
                if not ln:
                    break
                after.append(ln)
        self.ty_after.set_text("\n".join(after))
        buf = self.ty_input.get_buffer()
        self.ty_input.reset_im_context()
        self.ty_preedit = ""
        buf.set_text("")
        self._ty_update()

    def _ty_update(self):
        if not getattr(self, "ty_line", None):
            return
        typed = self.ty_input.get_buffer().get_property("text")
        if (typed or self.ty_preedit) and self.ty_t0 is None:
            self.ty_t0 = time.monotonic()
        tgt = self.ty_line
        n, nxt, wrong = TY.progress(tgt, typed, self.ty_preedit)
        parts = []
        hi = self._theme().get("hi", "#ffffff")
        dim = self._theme().get("dim", "#888888")
        for i, ch in enumerate(tgt):
            e = GLib.markup_escape_text(ch)
            if i < len(typed):
                if typed[i] == ch:
                    parts.append(e)
                else:
                    parts.append(f'<span underline="error" foreground="{hi}">{e}</span>')
            elif i == len(typed):
                parts.append(f'<span underline="single" weight="bold">{e}</span>')
            else:
                parts.append(f'<span foreground="{dim}">{e}</span>')
        self.ty_target.set_markup("".join(parts))
        # 다음 키를 자판 그림에 켠다
        for labels in self.ty_keys.values():
            for lb in labels:
                lb.remove_css_class("next")
                lb.remove_css_class("shift")
        weak = set(self._ty_stats().weak())
        for j, k in TY.JAMO_KEY.items():
            for lb in self.ty_keys.get(k, []):
                (lb.add_css_class if j in weak else lb.remove_css_class)("weak")
        if nxt is not None and not wrong:
            key, sh = TY.key_of(nxt)
            for lb in self.ty_keys.get(key, []):
                lb.add_css_class("next")
            if sh:
                for k in ("LSFT", "RSFT"):
                    for lb in self.ty_keys.get(k, []):
                        lb.add_css_class("shift")
        elif nxt is None and not wrong and len(typed) >= len(tgt):
            for lb in self.ty_keys.get("ENT", []):
                lb.add_css_class("next")
        last = self.ty_results[-1] if self.ty_results else None
        avg = (f"이번 판 평균 {sum(r[0] for r in self.ty_results) // len(self.ty_results)}타 · "
               f"{sum(r[1] for r in self.ty_results) // len(self.ty_results)}%") if self.ty_results else self._ty_stats().summary()
        lastt = f"방금 {last[0]}타 {last[1]}% · " if last else ""
        if self.ty_mode == "pilsa":
            pct = self.ty_pos * 100 // max(1, len(self.ty_text))
            where = f"필사 · {self.ty_path.stem} · {pct}%"
        else:
            where = f"{self.TY_MODES[self.ty_mode]}  {self.ty_count + 1}/{self.TY_LINES}"
        self.ty_status = (where, f"{lastt}{avg}")
        self.ty_head.set_text("Enter 다음 줄 · Tab 이 줄 건너뛰기 · Esc 끝")
        self._update_status()

    def _ty_finish_line(self):
        if self.ty_preedit:
            self._linux_commit(self.ty_input, self.ty_preedit) if not IS_MAC else self.ty_input.reset_im_context()
        typed = self.ty_input.get_buffer().get_property("text")
        if not typed.strip():
            return
        secs = time.monotonic() - (self.ty_t0 or time.monotonic())
        cpm, acc = self._ty_stats().add_line(self.ty_line, typed, max(secs, 1), self.ty_mode)
        self.ty_results.append((cpm, round(acc * 100)))
        self.ty_count += 1
        if self.ty_mode == "pilsa":
            self.ty_pos = self.ty_next_pos
            self._ty_marks()[self.ty_rel] = self.ty_pos
        save_json(STATE_PATH, self.state)
        if self.ty_count >= self.TY_LINES and self.ty_mode != "pilsa":
            self._ty_end()
            return
        self._ty_next_line()

    def _ty_end(self):
        res = self.ty_results
        msg = "타자 연습 끝"
        if res:
            msg += f" · 평균 {sum(r[0] for r in res) // len(res)}타 · 정확도 {sum(r[1] for r in res) // len(res)}%"
            weak = self._ty_stats().weak(4)
            if weak:
                msg += " · 약한 자모 " + " ".join(weak)
        self.ty_input.reset_im_context()
        self.ty_preedit = ""
        self.ty_line = ""
        self.show_home("settings")
        self.flash(msg, 8)

    def _ty_key(self, name, ctrl, shift):
        if name == "Escape":
            self._ty_end()
            return True
        if name in ("Return", "KP_Enter"):
            self._ty_finish_line()
            return True
        if name in ("Tab", "ISO_Left_Tab"):
            if self.ty_mode == "pilsa":
                self.ty_pos = self.ty_next_pos      # 필사에선 이 줄을 건너뛴다
                self._ty_marks()[self.ty_rel] = self.ty_pos
            self._ty_next_line()
            return True
        return False

    def open_terminal(self):
        """편집기 위에 xterm을 띄운다. 콘솔(Ctrl+Alt+F2)은 이 화면에서 안 보여서 대신 쓴다."""
        exe = shutil.which("xterm")
        if IS_MAC or not exe:
            self.flash("터미널(xterm)이 안 깔려 있어 — install.sh를 다시 돌려줘", 5)
            return
        if getattr(self, "_term", None) and self._term.poll() is None:
            return
        self.save()
        self._flush_io()
        t = self._theme()
        cmd = [exe, "-geometry", "200x60+0+0", "-fa", "Noto Sans Mono CJK KR,monospace", "-fs", "12",
               "-bg", t.get("bg", "#000000"), "-fg", t.get("fg", "#e0e0e0"), "-cr", t.get("fg", "#e0e0e0"),
               "-title", "터미널", "-e", "bash", "-c",
               "cd ~; echo '다 쓰면 exit 치고 Enter → 편집기로 돌아가'; echo; exec bash -l"]
        try:
            self._term = subprocess.Popen(cmd, cwd=str(Path.home()))
        except OSError as ex:
            self.flash(f"터미널을 못 열었어: {ex}", 5)
            return
        GLib.child_watch_add(GLib.PRIORITY_DEFAULT, self._term.pid, lambda *_a: self._term_closed())

    def _term_closed(self):
        self._term = None
        self.present()
        if self.stack.get_visible_child_name() == "home":
            self._render_home()
        return False

    def keymap_apply(self, path):
        if getattr(self, "_km_busy", False):
            return
        try:
            import mj_keymap
        except ImportError:
            self.flash("배열 도구(mj_keymap.py)가 없어 — 업데이트를 먼저 해줘", 5)
            return
        self._km_busy = True
        self.flash(f"키보드에 쓰는 중 · {path.stem}", 30)

        def work():
            try:
                _n, msg = mj_keymap.apply_vil(path)
                ok = True
            except Exception as ex:   # noqa: BLE001
                msg, ok = f"키 배열 실패: {ex}", False
            GLib.idle_add(lambda: done(ok, msg) and False)

        def done(ok, msg):
            self._km_busy = False
            if ok:
                self.state["keymap"] = path.stem
                save_json(STATE_PATH, self.state)
                if self.stack.get_visible_child_name() == "menu" and self.menu_mode and self.menu_mode[0] == "keymap":
                    self.show_menu("keymap", back=self.menu_back)
            self.flash(msg, 6)
        threading.Thread(target=work, daemon=True).start()

    def power_off(self):
        """안전하게 끄기: 저장 → (가능하면) 백업 → 시스템 종료. 끝나면 스위치를 내려도 된다."""
        if getattr(self, "_shutting_down", False):
            return
        self._shutting_down = True
        self.save()
        self._flush_io()
        self.sleep_from = "editor"
        self.stack.set_visible_child_name("sleep")
        self.flash("끄는 중 · 화면이 꺼지면 스위치를 내려도 돼", 60)
        self._off_wait = 0
        self._off_wifi = False
        if self.backup_dirty and self.cfg["backup"].get("enabled") and self.rclone_exe() and not IS_MAC:
            self.flash("끄기 전에 구글 드라이브에 올리는 중 · 화면이 꺼지면 스위치를 내려도 돼", 60)
            self._off_wifi = True             # 와이파이가 꺼져 있으면 잠깐 켜서 올린다
            threading.Thread(target=self._wifi_up_then, args=(self._off_backup,), daemon=True).start()
        GLib.timeout_add(500, self._power_off_step)

    def _wifi_up_then(self, after, wait_s=20):
        """(뒤에서) 와이파이 전원을 켜고 연결될 때까지 최대 wait_s초 기다린 뒤 after()를 화면 쪽에서 부른다."""
        connected = False
        try:
            r = subprocess.run(["nmcli", "radio", "wifi"], capture_output=True, text=True, timeout=5)
            if "enabled" not in r.stdout:
                subprocess.run(["nmcli", "radio", "wifi", "on"], capture_output=True, timeout=10)
            t0 = time.time()
            while time.time() - t0 < wait_s:
                r = subprocess.run(["nmcli", "-t", "-f", "STATE", "general"], capture_output=True, text=True, timeout=5)
                if r.stdout.strip().startswith("connected"):
                    connected = True
                    break
                time.sleep(1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        GLib.idle_add(lambda: after(connected) and False)

    def _off_backup(self, connected):
        self._off_wifi = False
        if connected:
            self.backup()
        return False

    def _power_off_step(self):
        if (self.backup_running or getattr(self, "_off_wifi", False)) and self._off_wait < 80:   # 와이파이 켜기 + 백업, 최대 40초
            self._off_wait += 1
            return True
        self.io.shutdown(wait=True)
        if IS_MAC or not os.path.exists(self.POWER_HELPER):
            self.get_application().quit()
        else:
            self._spawn(["sudo", "-n", self.POWER_HELPER, "off"])
        return False

    def _schedule_stats(self):
        """글자 수·쪽수는 타이핑을 멈췄을 때 (0.6초 뒤) 한 번만 다시 센다."""
        if self.stats_timer:
            GLib.source_remove(self.stats_timer)
        self.stats_timer = GLib.timeout_add(600, self._stats_timeout)

    def _stats_timeout(self):
        self.stats_timer = None
        self._compute_stats()
        self._update_status()
        return False

    def _compute_stats(self):
        text = self._text()
        total, no_space = count_chars(text)
        if self.is_scenario():
            pages, scenes = SC.estimate_pages(text), len(SC.scenes(text))
        else:
            pages = scenes = 0
        self.stats = (total, no_space, pages, scenes)

    def _update_status(self):
        if self.stack.get_visible_child_name() == "boot":
            self.status_box.set_visible(False)
            return
        if getattr(self, "_boot_hid_status", False):   # 부팅 화면이 다른 화면에 밀려났어도 상태줄은 돌려놓는다
            self._boot_hid_status = False
            if self.stack.get_visible_child_name() != "sleep":
                self.status_box.set_visible(True)
        on_home = self.stack.get_visible_child_name() == "home"
        on_ai = self.stack.get_visible_child_name() == "ai"
        on_ty = self.stack.get_visible_child_name() == "typing"
        if on_ai:
            self._set_status_keys(getattr(self, "_ai_foot", None))
            flashing = getattr(self, "_flash_until", 0) > time.time()
            self.st_keys.set_visible(not flashing and bool(getattr(self, "_ai_foot", None)))
        elif on_home or self.stack.get_visible_child_name() == "help":
            self._set_status_keys(getattr(self, "_foot", None))
            flashing = getattr(self, "_flash_until", 0) > time.time()
            self.st_keys.set_visible(not flashing and bool(self._foot and self._foot[0]))   # 알림이 뜨는 동안엔 키 안내를 비켜 준다
        else:
            self._set_status_keys(None)
        if getattr(self, "_flash_until", 0) > time.time():
            left = self._flash_msg
        elif on_ty:
            left = getattr(self, "ty_status", ("타자 연습", ""))[0]   # 연습 화면에선 연습 중인 글을 보인다
        elif on_ai:
            left = ""                           # AI 화면에선 글 이름·글자 수를 안 보인다
        elif on_home:
            left = ""                           # 키 안내는 화면 아래 띠에 이미 있다
        elif self.suggest and self.is_scenario():
            left = f"Tab ▸ {self.suggest[2]}"
        elif self.current:
            mark = " •" if self.dirty else ""
            if self.bold_mode:
                mark += "  [굵게]"
            tag = " · 시나리오" if self.is_scenario() else ""
            if self.folder_style(self.current.parent.name) == "lines":
                left = f"{self.current.parent.name}{mark}"
            else:
                left = f"{self.current.parent.name} / {self.current.stem}{mark}{tag}"
        else:
            left = ""
        self.st_left.set_text(left)
        self.st_left.set_visible(bool(left))

        if self.stats is None:
            self._compute_stats()
        total, no_space, pages, scenes = self.stats
        modes = (["pages"] + self.INFO_MODES) if self.is_scenario() else self.INFO_MODES
        mode = modes[self.state.get("info_mode", 0) % len(modes)]
        if mode == "pages":
            info = f"약 {pages}쪽 · 약 {pages}분 · 씬 {scenes}개"
        elif mode == "chars":
            info = f"{no_space:,}자 (공백 포함 {total:,})"
        elif mode == "today":
            n = self.state["today"].get(date.today().isoformat(), 0)
            goal = self.cfg.get("daily_goal", 0)
            if goal:
                filled = min(10, n * 10 // goal)
                info = f"오늘 {n:,} / {goal:,}자  {'▓' * filled}{'░' * (10 - filled)}"
            else:
                info = f"오늘 {n:,}자"
        elif mode == "stopwatch":
            secs = int(time.time() - self.session_start) if self.session_start else 0
            info = f"쓴 시간 {secs // 3600}:{secs % 3600 // 60:02d}:{secs % 60:02d}"
        else:
            mins = no_space / max(1, self.cfg["reading_chars_per_min"])
            info = f"읽는 시간 약 {max(1, round(mins))}분" if no_space else "읽는 시간 0분"
        info = "" if on_ai or on_home else info   # 첫 화면·설정에선 글자 수를 안 보인다
        if on_ty:
            info = getattr(self, "ty_status", ("", ""))[1]
        self.st_info.set_text(info)
        self.st_info.set_visible(bool(info))

        if self.sprint:
            left_s = max(0, int(self.sprint["end"] - time.time()))
            gained = max(0, self.state["today"].get(date.today().isoformat(), 0) - self.sprint["base"])
            self.st_sprint_lbl.set_text(f"{left_s // 60:02d}:{left_s % 60:02d} · +{gained:,}자")
            w, h = self.S(80), self.S(14)
            if (self.st_sprint.get_content_width(), self.st_sprint.get_content_height()) != (w, h):
                self.st_sprint.set_content_width(w)
                self.st_sprint.set_content_height(h)
            self.st_sprint_box.set_visible(True)
            self.st_sprint.queue_draw()
        else:
            self.st_sprint_box.set_visible(False)
        # 스프린트 칸이 끼면 자리가 모자라서 키 안내는 앞의 두 개만
        c, i = self.st_keys.get_first_child(), 0
        while c is not None:
            c.set_visible(i < 2 or not self.sprint)
            c, i = c.get_next_sibling(), i + 1
        if time.time() - self._bat[0] > 30:
            self._bat = (time.time(), self._battery())
        bat = self._bat[1]
        now = datetime.now()
        self.st_clock.set_text(f"{now:%m.%d} ({'월화수목금토일'[now.weekday()]}) {now:%H:%M}")
        if bat is None:
            self.st_bat_box.set_visible(False)
        else:
            w, h = self.S(46), self.S(16)
            if (self.st_bat.get_content_width(), self.st_bat.get_content_height()) != (w, h):
                self.st_bat.set_content_width(w)
                self.st_bat.set_content_height(h)
            self.st_bat_box.set_visible(True)
            self.st_bat_pct.set_text(f"{bat}%")
            if getattr(self, "_bat_drawn", None) != bat:
                self._bat_drawn = bat
                self.st_bat.queue_draw()

    def _draw_battery(self, _area, cr, w, h):
        """픽셀 배터리: 네 칸 + 꼭지. 25%마다 한 칸, 10% 밑이면 남은 칸이 빨갛게."""
        pct = self._bat[1]
        if pct is None:
            return
        pct = max(0, min(100, int(pct)))
        t = self._theme()

        def rgb(hexs):
            hx = hexs.lstrip("#")
            return tuple(int(hx[i:i + 2], 16) / 255 for i in (0, 2, 4))
        fg = rgb(t["fg"])
        low = pct <= self.cfg.get("battery_low_pct", 10)
        on_col = (0.88, 0.33, 0.23) if low else fg
        cells = 4
        filled = max(1 if pct > 0 else 0, min(cells, (pct + 24) // 25))
        nub = max(2, round(w * 0.07))
        gap = max(2, round(w * 0.06))
        cw = (w - nub - gap * cells) / cells
        for i in range(cells):
            x = round(i * (cw + gap))
            if i < filled:
                cr.set_source_rgb(*on_col)
            else:
                cr.set_source_rgba(*fg, 0.25)
            cr.rectangle(x, 0, round(cw), h)
            cr.fill()
        cr.set_source_rgb(*fg)
        cr.rectangle(w - nub, round(h * 0.3), nub, round(h * 0.4))
        cr.fill()

class App(Gtk.Application):
    def __init__(self, fullscreen):
        super().__init__(application_id=APP_ID)
        self.fs = fullscreen
        self.win = None

    def do_activate(self):
        if not self.win:
            t1 = time.time()
            self.win = Editor(self, self.fs)
            t2 = time.time()
            self.win.connect("close-request", self._on_close)
            GLib.idle_add(self._log_startup, t1, t2, priority=GLib.PRIORITY_LOW)
        self.win.present()

    @staticmethod
    def _log_startup(t1, t2):
        """첫 화면이 그려진 뒤: 파이썬 시작 → 화면까지 몇 초였는지 남긴다 (부팅 시간 확인용)."""
        now = time.time()
        try:
            up = float(Path("/proc/uptime").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            up = -1
        line = (f"{datetime.now():%Y-%m-%d %H:%M:%S}  부팅 후 {up:.1f}초에 화면 · 편집기 {now - _T0:.2f}초 "
                f"(GTK 불러오기 {_T_IMPORT - _T0:.2f} · 준비 {t1 - _T_IMPORT:.2f} · 창 만들기 {t2 - t1:.2f} · 첫 그림 {now - t2:.2f})\n")
        try:
            log = HOME / "startup.log"
            old = log.read_text(encoding="utf-8").splitlines(True)[-19:] if log.exists() else []
            log.write_text("".join(old) + line, encoding="utf-8")
        except OSError:
            pass
        return False

    def _on_close(self, win):
        win.save()
        win._cc_stop()
        win.io.shutdown(wait=True)
        return False


def _install_crash_log():
    """멈추거나 꺼질 때 원인을 남긴다: ~/microjournal/error.log, crash.log"""
    import faulthandler
    import traceback
    HOME.mkdir(parents=True, exist_ok=True)
    try:
        faulthandler.enable(open(HOME / "crash.log", "a"), all_threads=True)
    except OSError:
        pass

    def hook(kind, value, tb):
        try:
            with open(HOME / "error.log", "a", encoding="utf-8") as f:
                f.write(f"\n--- {datetime.now():%Y-%m-%d %H:%M:%S}\n")
                traceback.print_exception(kind, value, tb, file=f)
        except OSError:
            pass
        sys.__excepthook__(kind, value, tb)
    sys.excepthook = hook


def main():
    _install_crash_log()
    register_bundled_fonts()
    fullscreen = "--fullscreen" in sys.argv
    DOCS.mkdir(parents=True, exist_ok=True)
    App(fullscreen).run([sys.argv[0]])


if __name__ == "__main__":
    main()
