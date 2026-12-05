# 실기 PC 체크리스트

원격 세션(SSH·agent)에서는 못 닫히고, 교실 PC 본체에 **대화형 로그온**으로 앉아야
닫히는 작업들을 한 장에 모읍니다. 매번 처음부터 생각하지 않도록.

열어둘 창: PowerShell(관리자), `logs\` 폴더, `doctor.bat` 결과창.

---

## 1. GYM-W-HALL-2F — 디스크 정리 (최우선)

**증상**: 녹화는 돌지만 결과가 전 구간 무음. 또는 `doctor` 가 "WAV 생성 실패" 를 토해냄.
**원인**: `C:` 공간 고갈. 토큰 401 은 이전에 해결됨
(참고: `memory/gym-2f-upload-token-dead.md`).

점검:

```powershell
Get-PSDrive C | Select-Object Used, Free
```

`Free` 가 **5 GB 미만**이면 즉시 정리.

```powershell
# 1) 오래된 녹화 파일(완료·업로드됨)
Get-ChildItem C:\ProgramData\syncnote\recordings -Recurse -File |
  Where-Object LastWriteTime -lt (Get-Date).AddDays(-14) |
  Measure-Object -Property Length -Sum
# 용량 확인 후 삭제:
# ... | Remove-Item -Force -Verbose

# 2) ffmpeg/Chromium 캐시
Remove-Item "$env:LOCALAPPDATA\pip\Cache" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item "$env:LOCALAPPDATA\ms-playwright" -Recurse -Force -ErrorAction SilentlyContinue

# 3) Windows.old (업데이트 후 30일 지난 경우)
cleanmgr /sageset:1   # 체크 후 /sagerun:1
```

정리 후 확인:

```powershell
cd 'C:\Program Files\GYM-W-HALL-2F'
.\scripts\doctor.bat
```

`doctor` 가 녹색이면 끝. 다시 빨간색이면 `logs\recorder\*.log` 에서 최근 에러 확인.

---

## 2. Alfred 실캡처 검증

**필요**: Alfred 뷰어 창이 실제로 떠 있는 상태에서 1회 사람 눈 검증.
코드는 PR #121 이후 `src/syncnote/alfred/` 로 독립 채널화됨 (참고: `memory/alfred-independent-channel.md`).

사전 확인:

```powershell
# VB-CABLE 설치되어 있는가 (라이브 녹화 중이면 설치 연기됨, 참고: vbcable-interference-gate)
Get-PnpDevice -FriendlyName '*CABLE*' | Select-Object Status, FriendlyName
```

검증 순서:

1. Alfred 뷰어 창 열기 → 폰에서 Alfred 로 비디오 송출.
2. `python -m syncnote.alfred record --dry-run` — 창 제목 매칭, 좌표 추출 OK 확인.
3. 10 분 실제 녹화:

   ```powershell
   python -m syncnote.alfred record --minutes 10
   ```

4. `C:\ProgramData\syncnote\alfred\recordings\` 에 생긴 MKV 재생.
   - 화면이 뷰어 창만 잡혀 있는가? (다른 창이 덮지 않았는가)
   - 오디오가 **폰 마이크** 소리인가? (교실 소리 섞여 있지 않은가)
5. `alfred-YYYY-MM-DD` 레포에 세그먼트 업로드됐는지 `gh api repos/.../contents/` 로 1회 확인.

실패 시: `logs\alfred\record-*.log` 의 `gdigrab` 창 제목·좌표 라인 확인.
창 제목이 폰 모델명을 포함하는지가 흔한 실패 지점.

---

## 3. 마스킹 오픈 아이템

**원리상 못 하는 것**: 게시판 작성자 **"맨 이름"** (예: "홍길동" 혼자) — DOM 에 사번·학번
같은 구조적 단서가 없어 모든 글을 가명 처리하면 본문 손상. `known_names` 레지스트리로
**수집 중에 알게 된 이름만** 사후 치환하는 방식 (참고: `memory/masking-open-items.md`).

**검증 포인트** (새 학기·새 수업 데이터셋이 들어올 때마다 1회):

1. `python -m syncnote eclass collect --limit 1` 로 샘플 1건 수집.
2. 결과 폴더(`C:\ProgramData\syncnote\eclass\<course>\`) 에서:
   - `.md` 작성자 칸이 `[이름]` 또는 `anon.mask_name` 결과로 치환됐는가?
   - `.png` 스크린샷에 사번·학번·이메일·전화가 대괄호 플레이스홀더로 가려졌는가?
   - 첨부 파일명에 학번·사번이 **없는가**?
3. 전역 레지스트리 적용 확인:
   - 게시판 작성자 열에서 본 이름이 **자유 본문(.md)** 에도 치환되었는가?

실패하면 바로 공유 금지 — `syncnote` 는 PII 수집 도구가 아님. 발견한 패턴은
`src/syncnote/anon.py` 테스트에 추가.

---

## 반대로: 원격 세션에서 해도 되는 것

이 체크리스트는 **대화형 로그온이 반드시 필요한 것만** 적습니다. 다음은 원격에서 됨:

- 코드 수정, 테스트, PR, CI 확인.
- `gh api` 를 통한 레포 상태 점검.
- 메모리 업데이트.

실기에서만 가능한 것은 **GUI 가 뜨는 세션이 필요한 것**과 **그 PC 의 로컬 디스크/장치**
에 손을 대는 것뿐입니다.
