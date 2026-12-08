#!/bin/bash
# 마이크로 저널: 맥 없이 업데이트하는 기능을 처음 한 번 깐다 (기기 콘솔에서).
#   curl -fsSL https://raw.githubusercontent.com/cmon0529-art/microjournal/main/install.sh | bash
# 이후로는 설정 → 업데이트 → 소프트웨어 업데이트 로 끝.
set -e
REPO=cmon0529-art/microjournal
APP=/opt/microjournal
U=$(id -un)
echo "== 프로그램 폴더를 $U 계정이 직접 고칠 수 있게 (비밀번호를 물으면 기기 비밀번호)"
sudo mkdir -p "$APP"
sudo chown -R "$U":"$U" "$APP"
echo "== 키보드(Vial)에 배열을 쓸 수 있게"
echo 'SUBSYSTEM=="hidraw", ATTRS{idVendor}=="feed", MODE="0666"' | sudo tee /etc/udev/rules.d/60-microjournal-keyboard.rules >/dev/null
sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=hidraw || true
echo "== 업데이트 도구 받기"
curl -fsSL "https://raw.githubusercontent.com/$REPO/main/mj_update.py" -o "$APP/mj_update.py"
python3 "$APP/mj_update.py" --force
echo "== 터미널 깔기 (설정 → 업데이트 → 터미널, 1~2분 걸릴 수 있어)"
command -v xterm >/dev/null || sudo apt-get install -y -qq xterm >/dev/null 2>&1 || echo "  xterm 설치 실패 — 나중에 다시 돌려줘"
echo "== 편집기 다시 켜기"
pkill -f mj_editor.py || true
echo "끝. 화면이 다시 뜨면 설정 → 업데이트에서 버전을 확인해 봐. (Ctrl+Alt+F1로 화면 복귀)"
