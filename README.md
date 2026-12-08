# Micro Journal 편집기

오렌지파이 마이크로 저널용 글쓰기 편집기. 기기의 설정 → 업데이트에서 이 저장소의 최신 버전을 받아 설치한다.

- 처음 한 번 (기기 콘솔): `curl -fsSL https://raw.githubusercontent.com/cmon0529-art/microjournal/main/install.sh | bash`
- 키보드 배열: `keymaps/*.vil` → 설정 → 업데이트 → 키보드 배열
- 새 버전 올리기: 파일 수정 → `VERSION` 올리기 → `python3 tools/make_manifest.py 메모` → 커밋
