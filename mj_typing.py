"""타자 연습: 두벌식 자모 분해, 다음 키 찾기, 연습 문장 만들기, 기록.

GTK와 상관없는 계산만 여기 둔다 (편집기는 화면만 그린다).
"""
import random
import time

# ---------- 두벌식 자판
CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
JONG = ["", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ", "ㄿ", "ㅀ",
        "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"]
SPLIT = {"ㅘ": "ㅗㅏ", "ㅙ": "ㅗㅐ", "ㅚ": "ㅗㅣ", "ㅝ": "ㅜㅓ", "ㅞ": "ㅜㅔ", "ㅟ": "ㅜㅣ", "ㅢ": "ㅡㅣ",
         "ㄳ": "ㄱㅅ", "ㄵ": "ㄴㅈ", "ㄶ": "ㄴㅎ", "ㄺ": "ㄹㄱ", "ㄻ": "ㄹㅁ", "ㄼ": "ㄹㅂ", "ㄽ": "ㄹㅅ",
         "ㄾ": "ㄹㅌ", "ㄿ": "ㄹㅍ", "ㅀ": "ㄹㅎ", "ㅄ": "ㅂㅅ"}
JAMO_KEY = dict(zip("ㅂㅈㄷㄱㅅㅛㅕㅑㅐㅔㅁㄴㅇㄹㅎㅗㅓㅏㅣㅋㅌㅊㅍㅠㅜㅡ", "QWERTYUIOPASDFGHJKLZXCVBNM"))
JAMO_SHIFT = {"ㅃ": "Q", "ㅉ": "W", "ㄸ": "E", "ㄲ": "R", "ㅆ": "T", "ㅒ": "O", "ㅖ": "P"}
# 영문·숫자·기호 → (키, Shift?)   키 이름은 자판 위 글자 (KC_ 뺀 것과 같게)
SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./"))
SYM_KEY = {"`": "GRV", "-": "MINS", "=": "EQL", "[": "LBRC", "]": "RBRC", "\\": "BSLS", ";": "SCLN",
           "'": "QUOT", ",": "COMM", ".": "DOT", "/": "SLSH", " ": "SPC"}


def strokes(text):
    """글자들을 친 순서대로의 자모(또는 영문 글자) 목록으로 푼다."""
    out = []
    for ch in text:
        c = ord(ch)
        if 0xAC00 <= c <= 0xD7A3:
            c -= 0xAC00
            cho, jung, jong = c // 588, (c % 588) // 28, c % 28
            out.append(CHO[cho])
            out.extend(SPLIT.get(JUNG[jung], JUNG[jung]))
            if jong:
                out.extend(SPLIT.get(JONG[jong], JONG[jong]))
        elif ch in SPLIT:
            out.extend(SPLIT[ch])
        else:
            out.append(ch)
    return out


def key_of(stroke):
    """자모/글자 하나 → (키 이름, Shift가 필요한가). 모르는 글자는 (None, False)."""
    if stroke in JAMO_KEY:
        return JAMO_KEY[stroke], False
    if stroke in JAMO_SHIFT:
        return JAMO_SHIFT[stroke], True
    if stroke.isascii() and stroke.isalpha():
        return stroke.upper(), stroke.isupper()
    if stroke.isdigit():
        return stroke, False
    if stroke in SHIFTED:
        base = SHIFTED[stroke]
        return SYM_KEY.get(base, base), True
    if stroke in SYM_KEY:
        return SYM_KEY[stroke], False
    if stroke == "\n":
        return "ENT", False
    return None, False


def progress(target, typed, preedit=""):
    """(맞게 친 글자 수, 다음에 칠 자모 또는 None, 지금 틀렸나)."""
    n = 0
    while n < len(typed) and n < len(target) and typed[n] == target[n]:
        n += 1
    if n < len(typed):                 # 확정된 글자 중에 틀린 게 있다
        return n, None, True
    rest = strokes(target[n:])
    pre = strokes(preedit)
    if pre != rest[:len(pre)]:
        return n, None, True
    return n, (rest[len(pre)] if len(pre) < len(rest) else None), False


def wrong_stroke(want, got):
    """틀린 글자에서 처음 어긋난 자모 (어느 키를 틀렸는지 셀 때)."""
    a, b = strokes(want), strokes(got)
    for x, y in zip(a, b):
        if x != y:
            return x
    return a[len(b)] if len(a) > len(b) else (a[0] if a else None)


# ---------- 연습 글감 (직접 쓴 문장과 속담)
WORDS = """하늘 바다 구름 바람 나무 우리 사람 마음 이야기 시간 처음 마지막 오늘 내일 어제 아침 저녁 밤새
글쓰기 원고 장면 대사 인물 감독 배우 카메라 조명 편집 음악 극장 영화 단편 장편 시나리오 촬영 녹음
겨울 여름 가을 봄날 눈송이 빗소리 햇볕 그림자 골목 계단 창문 커피 책상 의자 공책 연필 지우개 노트
꽃잎 깃발 깻잎 까치 꼬리 끄트머리 뜨개질 따뜻함 떡볶이 빵집 뿌리 뿌듯함 짜장면 쪽지 찌개 씨앗 쓰레기 싸움
키보드 크레파스 커튼 코끝 큐브 토끼 튜브 티셔츠 칠판 초록 추억 치즈 파도 퍼즐 편지 표정 풀잎 프레임
유리창 우유 휴일 뮤직 그늘 브러시 크림 트럭 드럼 스튜디오 무릎 누나 두부 구두 부드러움 수첩 주머니
괜찮아 뭐라고 왜냐하면 외로움 원래 웬일 위로 의자 회의 귀찮음 쉬는날 취미 뒤돌아 휘파람 쥐구멍
없었다 앉았다 많았다 읽었다 젊음 넓은 밟았다 핥다 값어치 닭갈비 흙냄새 삶은계란 옮겼다 끓였다
했다 있었다 갔다 왔다 봤다 썼다 찼다 쌌다 났다 컸다 탔다 팠다 했었다""".split()

SENTENCES = """천 리 길도 한 걸음부터.
가는 말이 고와야 오는 말이 곱다.
낮말은 새가 듣고 밤말은 쥐가 듣는다.
티끌 모아 태산.
백지장도 맞들면 낫다.
등잔 밑이 어둡다.
소 잃고 외양간 고친다.
원숭이도 나무에서 떨어진다.
첫 장면은 비 오는 골목에서 시작한다.
그는 카메라를 내려놓고 오래 창밖을 보았다.
우리는 끝까지 아무 말도 하지 않았다.
컷 소리가 나자 모두가 숨을 쉬었다.
편집실의 불은 새벽까지 꺼지지 않았다.
첫 문장이 정해지면 나머지는 따라온다.
따뜻한 커피가 식는 줄도 몰랐다.
쓰다 만 원고가 책상 위에 쌓여 있었다.
빗소리가 그치자 골목이 조용해졌다.
그 겨울, 우리는 처음으로 같은 영화를 봤다.
"괜찮아?" 그녀가 물었다. "응, 괜찮아."
트럭 한 대가 천천히 언덕을 넘어갔다.
퓨즈가 나간 듯 방 안이 캄캄해졌다.
쿠키 틀에서 별 모양이 톡 떨어졌다.
뜨거운 국물을 후후 불며 마셨다.
짧은 쪽지에는 딱 세 글자만 적혀 있었다.
씨앗은 흙 속에서 조용히 뿌리를 내렸다.
꿈속에서 나는 끝없는 계단을 올랐다.
밖은 춥고 안은 따뜻했다.
그녀는 웃었지만 눈은 웃지 않았다.
낡은 필름 카메라에서 찰칵 소리가 났다.
첫눈이 오면 꼭 전화하겠다고 했었다.
다음 장면: 낮, 옥상. 바람이 세게 분다.
어쩌면 그것이 마지막 기회였을지도 모른다.
책장을 넘기는 소리만 들렸다.
모든 것이 처음부터 다시 시작되었다.""".splitlines()

# 처음에 신경 쓸 자리: 아랫줄(ㅋㅌㅊㅍㅠㅜㅡ)과 쌍자음(Shift)
FOCUS_DEFAULT = list("ㅋㅌㅊㅍㅠㅜㅡㄲㄸㅃㅉㅆ")


def compose(cho, jung, jong=""):
    s = 0xAC00 + (CHO.index(cho) * 21 + JUNG.index(jung)) * 28 + (JONG.index(jong) if jong else 0)
    return chr(s)


def drill_line(focus, rnd=random, words=6):
    """약한 자모를 많이 넣은 연습 줄 (뜻 없는 음절 + 그 자모가 든 낱말 섞기)."""
    cons = [j for j in focus if j in CHO] or list("ㅋㅌㅊㅍ")
    vows = [j for j in focus if j in JUNG] or list("ㅠㅜㅡ")
    pool = [w for w in WORDS if any(s in focus for s in strokes(w))]
    out = []
    for i in range(words):
        if pool and i % 2:
            out.append(rnd.choice(pool))
            continue
        n = rnd.choice((2, 2, 3))
        syl = ""
        for _ in range(n):
            c = rnd.choice(cons + list("ㄱㄴㄷㅁㅅㅇ"))
            v = rnd.choice(vows + list("ㅏㅓㅗㅣ"))
            syl += compose(c, v, rnd.choice(["", "", "", "ㄴ", "ㅇ", "ㄹ"]))
        out.append(syl)
    return " ".join(out)


def word_line(rnd=random, n=6):
    return " ".join(rnd.sample(WORDS, n))


def sentence_line(rnd=random, last=None):
    pool = [s for s in SENTENCES if s and s != last]
    return rnd.choice(pool)


class Stats:
    """state["typing"] 안에 들어가는 기록: 키별 틀린 횟수, 최근 타수·정확도."""

    def __init__(self, store):
        self.s = store
        self.s.setdefault("miss", {})       # 자모 → 틀린 횟수
        self.s.setdefault("hit", {})        # 자모 → 친 횟수
        self.s.setdefault("runs", [])       # [날짜, 모드, 타수, 정확도]

    def add_line(self, target, typed, seconds, mode):
        ok = sum(1 for a, b in zip(target, typed) if a == b)
        acc = ok / max(1, len(target))
        n_strokes = len(strokes(typed[:len(target)]))
        cpm = int(n_strokes / max(seconds, 1) * 60)
        for a, b in zip(target, typed):
            for st in strokes(a):
                self.s["hit"][st] = self.s["hit"].get(st, 0) + 1
            if a != b:
                w = wrong_stroke(a, b)
                if w:
                    self.s["miss"][w] = self.s["miss"].get(w, 0) + 1
        self.s["runs"] = (self.s["runs"] + [[time.strftime("%m-%d"), mode, cpm, round(acc * 100)]])[-200:]
        return cpm, acc

    def weak(self, n=6):
        """틀린 비율이 높은 자모 (한글만)."""
        rate = []
        for j, m in self.s["miss"].items():
            if j in JAMO_KEY or j in JAMO_SHIFT:
                h = self.s["hit"].get(j, 0)
                rate.append((m / max(h, m, 1), m, j))
        rate.sort(reverse=True)
        return [j for _r, _m, j in rate[:n]]

    def focus(self):
        w = self.weak()
        return w + [j for j in FOCUS_DEFAULT if j not in w][:max(0, 8 - len(w))]

    def summary(self):
        runs = self.s["runs"][-20:]
        if not runs:
            return "아직 기록 없음"
        cpm = sum(r[2] for r in runs) // len(runs)
        acc = sum(r[3] for r in runs) // len(runs)
        return f"최근 평균 {cpm}타 · {acc}%"
