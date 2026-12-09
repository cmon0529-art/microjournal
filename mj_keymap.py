#!/usr/bin/env python3
"""Vial 키보드에 .vil 배열을 바로 써넣는다 (맥·vial.rocks 없이 기기에서).

    python3 mj_keymap.py 배열.vil        적용
    python3 mj_keymap.py --check         키보드가 보이는지만

USB로 꽂힌 키보드의 raw HID(/dev/hidraw*)에 VIA/Vial 명령을 보낸다.
지금 키보드에 들어 있는 값과 다른 칸만 고쳐 쓴다. 바꾼 배열은 키보드 안에 저장돼서 다른 기기에 꽂아도 그대로다.
"""
import json
import os
import re
import select
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_KC = None

MODS = {"LCTL": 0x01, "LSFT": 0x02, "LALT": 0x04, "LGUI": 0x08,
        "RCTL": 0x11, "RSFT": 0x12, "RALT": 0x14, "RGUI": 0x18}
MOD_FN = {"LCTL": 0x0100, "C": 0x0100, "LSFT": 0x0200, "S": 0x0200, "LALT": 0x0400, "A": 0x0400, "LOPT": 0x0400,
          "LGUI": 0x0800, "G": 0x0800, "LCMD": 0x0800, "RCTL": 0x1100, "RSFT": 0x1200, "RALT": 0x1400,
          "ROPT": 0x1400, "ALGR": 0x1400, "RGUI": 0x1800, "RCMD": 0x1800,
          "LCS": 0x0300, "LCA": 0x0500, "LSA": 0x0600, "MEH": 0x0700, "HYPR": 0x0F00, "LCAG": 0x0D00}
LAYER_FN = {"TO": 0x5200, "MO": 0x5220, "DF": 0x5240, "TG": 0x5260, "OSL": 0x5280, "TT": 0x52C0}


class KeymapError(Exception):
    pass


def _table():
    global _KC
    if _KC is None:
        _KC = json.loads((HERE / "mj_keycodes.json").read_text())
    return _KC


def _mod_mask(s):
    m = 0
    for part in s.split("|"):
        part = part.strip().replace("MOD_", "")
        if part not in MODS:
            raise KeymapError(f"모르는 모디파이어: {s}")
        m |= MODS[part]
    return m


def keycode(v):
    """.vil 칸 하나 → 16비트 숫자."""
    if isinstance(v, int):
        return v
    s = str(v).strip()
    t = _table()
    if s in t:
        return t[s]
    if re.fullmatch(r"-?\d+|0x[0-9a-fA-F]+", s):
        return int(s, 0)
    m = re.fullmatch(r"(\w+)\((.*)\)", s)
    if m:
        fn, arg = m.group(1), m.group(2).strip()
        if fn in LAYER_FN:
            return LAYER_FN[fn] | (int(arg) & 0x1F)
        if fn == "OSM":
            return 0x52A0 | _mod_mask(arg)
        if fn == "TD":
            return 0x5700 | (int(arg) & 0xFF)
        if fn == "LT":
            layer, kc = arg.split(",", 1)
            return 0x4000 | ((int(layer) & 0xF) << 8) | (keycode(kc) & 0xFF)
        if fn == "LM":
            layer, mod = arg.split(",", 1)
            return 0x5000 | ((int(layer) & 0xF) << 5) | _mod_mask(mod)
        if fn == "MT":
            mod, kc = arg.split(",", 1)
            return 0x2000 | (_mod_mask(mod) << 8) | (keycode(kc) & 0xFF)
        if fn.endswith("_T") and fn[:-2] in MOD_FN:
            return 0x2000 | (MOD_FN[fn[:-2]] & 0x1F00) | (keycode(arg) & 0xFF)
        if fn in MOD_FN:
            return MOD_FN[fn] | keycode(arg)
    m = re.fullmatch(r"M(\d+)", s)
    if m:
        return 0x7700 | int(m.group(1))
    m = re.fullmatch(r"USER(\d+)", s)
    if m:
        return 0x7E40 | int(m.group(1))
    raise KeymapError(f"모르는 키: {s}")


# ---------- USB raw HID
def find_device():
    """VIA raw HID(usage page 0xFF60, usage 0x61)인 /dev/hidrawN을 찾는다."""
    base = Path("/sys/class/hidraw")
    if not base.exists():
        return None
    for d in sorted(base.iterdir()):
        try:
            desc = (d / "device" / "report_descriptor").read_bytes()
        except OSError:
            continue
        if b"\x06\x60\xff" in desc and b"\x09\x61" in desc:
            return "/dev/" + d.name
    return None


class Board:
    def __init__(self, path):
        try:
            self.fd = os.open(path, os.O_RDWR)
        except PermissionError:
            raise KeymapError("키보드에 쓸 권한이 없어 — 업데이트 설치(install.sh)를 한 번 돌려줘")
        self.path = path

    def close(self):
        os.close(self.fd)

    def cmd(self, *data):
        msg = bytes(data) + bytes(32 - len(data))
        # 남아 있던 응답 비우기
        while select.select([self.fd], [], [], 0)[0]:
            os.read(self.fd, 64)
        os.write(self.fd, b"\x00" + msg)
        for _ in range(3):
            r, _w, _x = select.select([self.fd], [], [], 1.0)
            if not r:
                break
            resp = os.read(self.fd, 64)
            if data[0] == 0xFE or resp[:1] == bytes(data[:1]):
                return resp
        raise KeymapError("키보드가 대답을 안 해")

    def layers(self):
        return self.cmd(0x11)[1]

    def get_key(self, l, r, c):
        x = self.cmd(0x04, l, r, c)
        return (x[4] << 8) | x[5]

    def set_key(self, l, r, c, kc):
        self.cmd(0x05, l, r, c, kc >> 8, kc & 0xFF)

    def unlocked(self):
        return self.cmd(0xFE, 0x05)[0] == 1

    def uid(self):
        x = self.cmd(0xFE, 0x00)
        return int.from_bytes(x[4:12], "little")

    def get_enc(self, l, i):
        x = self.cmd(0xFE, 0x03, l, i)
        return [(x[0] << 8) | x[1], (x[2] << 8) | x[3]]

    def set_enc(self, l, i, d, kc):
        self.cmd(0xFE, 0x04, l, i, d, kc >> 8, kc & 0xFF)


def name_of(code):
    """16비트 숫자 → 이름 (KC_ 이름을 먼저)."""
    best = None
    for k, v in _table().items():
        if v == code:
            if k.startswith("KC_") and (best is None or not best.startswith("KC_") or len(k) < len(best)):
                best = k
            elif best is None:
                best = k
    return best or code


def read_layer(layer=0, rows=4, cols=12):
    """키보드에 지금 들어 있는 배열을 읽는다 (화면에 자판 그림을 그릴 때)."""
    dev = find_device()
    if not dev:
        raise KeymapError("키보드를 못 찾았어")
    b = Board(dev)
    try:
        return [[name_of(b.get_key(layer, r, c)) for c in range(cols)] for r in range(rows)]
    finally:
        b.close()


def apply_vil(path, log=print):
    """배열 파일을 키보드에 쓴다. (바꾼 칸 수, 메시지)를 돌려준다."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    layout = data.get("layout")
    if not layout:
        raise KeymapError("이 파일엔 키 배열이 없어")
    want = [[[None if k == -1 else keycode(k) for k in row] for row in layer] for layer in layout]
    enc = [[[keycode(k) for k in e] for e in layer] for layer in data.get("encoder_layout", [])]
    dev = find_device()
    if not dev:
        raise KeymapError("키보드를 못 찾았어 — USB로 꽂혀 있는지 봐줘")
    b = Board(dev)
    try:
        if b.cmd(0x01)[2] < 9:
            log("주의: VIA 프로토콜이 오래됨")
        nl = min(b.layers(), len(want))
        try:
            if data.get("uid") and b.uid() != int(data["uid"]):
                log("주의: 이 배열 파일은 다른 키보드용일 수도 있어 (그래도 씀)")
        except KeymapError:
            pass
        unlocked = b.unlocked()
        boot = _table().get("QK_BOOT", 0x7C00)
        changed = skipped = 0
        for l in range(nl):
            for r, row in enumerate(want[l]):
                for c, kc in enumerate(row):
                    if kc is None:
                        continue
                    cur = b.get_key(l, r, c)
                    if cur == kc:
                        continue
                    if kc == boot and not unlocked:
                        skipped += 1          # 잠긴 키보드는 펌웨어 진입 키를 안 받는다 (지금 값을 그대로 둠)
                        continue
                    b.set_key(l, r, c, kc)
                    changed += 1
        for l in range(min(nl, len(enc))):
            for i, pair in enumerate(enc[l]):
                try:
                    cur = b.get_enc(l, i)
                except KeymapError:
                    break
                for d, kc in enumerate(pair[:2]):
                    if cur[d] != kc:
                        b.set_enc(l, i, d, kc)
                        changed += 1
    finally:
        b.close()
    msg = f"키 배열 적용 · {changed}칸 바뀜" if changed else "키 배열 · 이미 같아서 바꿀 게 없어"
    if skipped:
        msg += f" (펌웨어 진입 키 {skipped}개는 잠금 때문에 그대로)"
    return changed, msg


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[1] == "--check":
        dev = find_device()
        print(f"키보드: {dev}" if dev else "키보드를 못 찾음")
        if dev:
            b = Board(dev)
            print(f"층 {b.layers()}개 · 잠금 {'풀림' if b.unlocked() else '걸림'}")
            b.close()
        return 0 if dev else 1
    try:
        _n, msg = apply_vil(argv[1])
    except (KeymapError, OSError, ValueError) as ex:
        print(f"실패: {ex}")
        return 1
    print(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
