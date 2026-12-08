#!/usr/bin/env python3
"""마이크로 저널 소프트웨어 업데이트 (맥 없이 기기에서 인터넷으로).

    python3 mj_update.py            새 버전이 있으면 받아서 설치
    python3 mj_update.py --check    새 버전이 있는지만
    python3 mj_update.py --rollback 바로 전 버전으로 되돌리기

GitHub 저장소의 manifest.json(버전 + 파일마다 sha256)을 읽고, 받은 파일이 전부 맞을 때만 바꿔 끼운다.
파이썬 파일은 문법 검사까지 통과해야 설치한다. 바꾸기 전 파일은 APP_DIR/.prev에 남겨서 되돌릴 수 있다.
"""
import hashlib
import json
import os
import py_compile
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
HOME = Path(os.environ.get("MJ_HOME", Path.home() / "microjournal"))
KEYMAPS = HOME / "keymaps"
REPO = os.environ.get("MJ_UPDATE_REPO", "cmon0529-art/microjournal")
BRANCH = "main"
PREV = APP_DIR / ".prev"
VERSION_FILE = APP_DIR / "VERSION"


class UpdateError(Exception):
    pass


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "microjournal-updater",
                                               "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except Exception as ex:   # noqa: BLE001 — 네트워크 오류는 전부 한 줄로
        raise UpdateError(f"인터넷에서 못 받았어 ({ex.__class__.__name__}) — 와이파이 확인")


def local_version():
    try:
        return VERSION_FILE.read_text().strip()
    except OSError:
        return "?"


def prev_version():
    try:
        return (PREV / "VERSION").read_text().strip()
    except OSError:
        return None


def _base():
    """캐시를 피하려고 지금 main이 가리키는 커밋으로 고정한 주소."""
    try:
        sha = json.loads(_get(f"https://api.github.com/repos/{REPO}/commits/{BRANCH}"))["sha"]
    except (UpdateError, KeyError, ValueError):
        sha = BRANCH
    return f"https://raw.githubusercontent.com/{REPO}/{sha}/"


def remote_manifest(base=None):
    base = base or _base()
    try:
        m = json.loads(_get(base + "manifest.json"))
    except ValueError:
        raise UpdateError("업데이트 목록이 깨져 있어")
    if "version" not in m or "files" not in m:
        raise UpdateError("업데이트 목록이 이상해")
    return m, base


def _dest(name):
    if name.startswith("keymaps/"):
        return KEYMAPS / name[len("keymaps/"):]
    if "/" in name or name.startswith("."):
        raise UpdateError(f"이상한 파일 이름: {name}")
    return APP_DIR / name


def check():
    m, _b = remote_manifest()
    return local_version(), m["version"], m.get("notes", "")


def update(log=print, force=False):
    """(바뀌었나, 메시지). 앱 파일이 바뀌었으면 편집기를 다시 켜야 한다."""
    m, base = remote_manifest()
    cur = local_version()
    files = m["files"]
    todo = {}
    for name, sha in files.items():
        dst = _dest(name)
        try:
            if not force and hashlib.sha256(dst.read_bytes()).hexdigest() == sha:
                continue
        except OSError:
            pass
        todo[name] = sha
    if not todo:
        if cur != m["version"]:
            VERSION_FILE.write_text(m["version"] + "\n")
        return False, f"이미 최신이야 · {m['version']}"
    tmp = Path(tempfile.mkdtemp(prefix="mj_up_"))
    try:
        for i, (name, sha) in enumerate(todo.items(), 1):
            log(f"받는 중 {i}/{len(todo)} · {name}")
            data = _get(base + name, timeout=60)
            if hashlib.sha256(data).hexdigest() != sha:
                raise UpdateError(f"{name}이(가) 깨져서 왔어 — 설치 안 함")
            p = tmp / name.replace("/", "__")
            p.write_bytes(data)
            if name.endswith(".py"):
                try:
                    py_compile.compile(str(p), doraise=True, cfile=str(p) + "c")
                except py_compile.PyCompileError as ex:
                    raise UpdateError(f"{name} 문법 오류 — 설치 안 함 ({ex.msg[:60]})")
            elif name.endswith((".json", ".vil")):
                json.loads(data)
        # 전 버전 보관 (앱 파일만)
        app_names = [n for n in todo if not n.startswith("keymaps/")]
        if app_names:
            if PREV.exists():
                shutil.rmtree(PREV)
            PREV.mkdir()
            for n in files:
                if not n.startswith("keymaps/") and (APP_DIR / n).exists():
                    shutil.copy2(APP_DIR / n, PREV / n)
            if VERSION_FILE.exists():
                shutil.copy2(VERSION_FILE, PREV / "VERSION")
        for name in todo:
            dst = _dest(name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            part = dst.with_name(dst.name + ".new")
            shutil.copyfile(tmp / name.replace("/", "__"), part)
            os.chmod(part, 0o644)
            os.replace(part, dst)
        VERSION_FILE.write_text(m["version"] + "\n")
    except PermissionError:
        raise UpdateError("프로그램 폴더에 쓸 권한이 없어 — install.sh를 한 번 돌려줘")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    restart = any(not n.startswith("keymaps/") for n in todo)
    return restart, f"업데이트 완료 · {cur} → {m['version']}" + (f" · {m['notes']}" if m.get("notes") else "")


def rollback():
    if not PREV.exists() or not any(PREV.iterdir()):
        raise UpdateError("되돌릴 전 버전이 없어")
    for p in PREV.iterdir():
        dst = VERSION_FILE if p.name == "VERSION" else APP_DIR / p.name
        part = dst.with_name(dst.name + ".new")
        shutil.copyfile(p, part)
        os.replace(part, dst)
    v = local_version()
    shutil.rmtree(PREV)
    return f"전 버전으로 되돌림 · {v}"


def main(argv):
    try:
        if "--check" in argv:
            cur, new, notes = check()
            print(f"지금 {cur} · 최신 {new}" + (f" · {notes}" if notes else ""))
        elif "--rollback" in argv:
            print(rollback())
        else:
            _r, msg = update(force="--force" in argv)
            print(msg)
    except UpdateError as ex:
        print(f"실패: {ex}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
