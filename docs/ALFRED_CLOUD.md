# Alfred 클라우드 녹화 (PC 없이 깃허브에서)

## 왜
HUM-4F 같은 교실은 **PC 물리 마이크가 없고**, 안드로이드 폰의 **Alfred 카메라**가 영상·음성
소스입니다. 지금 syncnote 의 Alfred 채널은 **PC 에서** Alfred 뷰어 창을 `gdigrab`(영상) +
VB-CABLE `dshow`(오디오)로 캡처합니다. 그래서 **PC 가 꺼지면 아무것도 녹화/업로드되지
않습니다**(폰은 켜져 있어도). 이를 **PC 없이 클라우드(GitHub Actions)에서** 돌게 하는 것이
목표입니다.

## 선택한 접근 (사용자 결정)
**Alfred 앱은 그대로 두고**, 클라우드가 **Playwright 헤드리스 브라우저**로 **alfred.camera 웹뷰어**를
엽니다. Alfred 계정은 **Google 로그인**이라 CI 에서 비번 자동입력이 불가 → 사람이 **한 번** 로컬에서
로그인한 **세션(storage_state: 쿠키+localStorage)**을 저장·업로드해 재사용합니다.

```
사람(로컬, 1회): alfred login → 창 브라우저로 Google 로그인 → 세션 저장
               alfred session-secret --set → base64 로 GitHub 시크릿 ALFRED_SESSION_B64

GitHub Actions (수업시간 cron, ≤6h):
  Xvfb :99 + PulseAudio
  세션 디코드 → Playwright(창 있는 모드로 Xvfb 에) 가 세션으로 라이브뷰를 염
  → x11grab(:99, 그 브라우저 창) 영상 + pulse 오디오 → 조각 mkv (alfred record, backend=linux)
  → alfred upload → GitHub 릴리스(alfred-YYYY-MM-DD)
```

- 업로드는 **이미 OS 무관**(`alfred upload` = GitHub REST). 바뀌는 건 **캡처 입력뿐**:
  `alfred.backend = "linux"` → `x11grab`(브라우저가 그려진 X 디스플레이) + `pulse`(브라우저 오디오).
  (코드: `src/syncnote/alfred/pipeline.py`.)
- 브라우저는 **헤드리스가 아니라 Xvfb 에 창을 그려야** x11grab 으로 잡힙니다(viewer.open_live_view).

## 관리 창 (GUI) — `scripts\alfred_admin.bat`
터미널 대신 창에서 버튼으로: **점검(doctor) / 로그인·세션 저장 / 세션 점검(verify) / 라이브뷰 /
시크릿 업로드 / 조각 업로드 / 클라우드 녹화 실행(gh) / 설정 편집기 / 세션 폴더**. 각 동작은
`python -m syncnote.alfred <명령>` 을 하위프로세스로 돌리고 출력을 로그창에 실시간 표시합니다
(직접 실행: `py -m syncnote.alfred gui`). 두 런처(`alfred_admin.bat`·`timetable_edit.bat`)는
**관리자 권한 실행을 원칙**으로 하되, 승격이 안 되는 계정에서는 그대로 실행합니다(best-effort).
PySide6 가 필요합니다(없으면 설치 안내). 시작 시 **필수 Alfred 설정(expect_account/expect_device)**
이 비어 있으면 배너로 알리고 [설정 편집기 열기] 로 채우게 합니다.

화면은 `src/syncnote/alfred/admin_window.ui` 입니다(배치·문구·색·스타일 전부, 체크·화살표 그림은
`alfred/icons/*.svg`). `pyside6-designer` 로 열어 바꿀 수 있고, 위젯 이름만 그대로 두면 됩니다(`admin_gui.py` 는
동작과 상태만). 흐름:
- 1→4 단계를 세로 순서로 놓고 **다음에 할 단계의 버튼만 채움색으로**. 카드 테두리·번호 배지가 대기/다음/실행 중/완료(✓)/실패(!).
- 작업이 끝날 때마다 **세션 파일을 다시 읽어** 위 막대와 버튼을 맞춤(초록 = 세션 있음, 빨강 = 없음,
  주황 = 있지만 2단계 점검 실패).
- 세션이 없으면 세션을 읽는 버튼(점검·라이브뷰·시크릿)을 잠그고, **시크릿 업로드는 2단계 점검을 통과해야 열림**
  (신원 게이트 — 엉뚱한 계정·카메라 세션을 올리지 않게).
- dry-run 을 끄면 "녹화하고 업로드" · "조각 업로드 (실제)" 로 글자·색이 바뀜(누르기 전에 결과를 알 수 있게).
- 창 크기·위치는 고정하지 않고 시간표 편집기와 같이 **작업 가능 영역(화면 − 작업 표시줄)** 에 맞춤(`syncnote.qt_screen`):
  처음엔 영역의 92% 까지 줄여 가운데, 영역 밖으로 옮기면 놓은 뒤 되돌림, 모니터·해상도·작업 표시줄이 바뀌어도 다시 맞춤.
  긴 세션 경로는 `…`로 줄이고 전체는 툴팁(1024×768 화면에도 들어가게).
Qt 6 가 뜨지 않는 Windows 10 1703 전 빌드에서는 창 대신 같은 일을 하는 명령을 안내합니다.

> Alfred 설정(`viewer_url`·`backend`·`expect_account`·`expect_device` 등)은 **설정 편집기**
> (`scripts\timetable_edit.bat`)와 **config.example.toml** 에서 관리합니다. `enabled=true` 면
> `expect_account`/`expect_device` 는 **필수**(doctor 경고 + 클라우드는 `verify-session --require`
> 가 차단).

## 준비 (사람이 하는 2단계 — 사용자 요청)
1. **세션 저장(로컬, 창 브라우저):** 관리 창·관리 화면의 1단계와 같은 일
   ```
   python -m syncnote.alfred login --real-chrome --copy-profile --wait 45
   ```
   | 순서 | 하는 일 |
   |---|---|
   | ① 평소 브라우저 | 프로필을 복사해 열어 봄. Alfred 계정이 보이면 저장하고 끝 |
   | ② 안 되면 전용 창 | `state/alfred_browser/<chrome\|edge>` 폴더로 **자동화 없는** 창을 띄움. 사람이 로그인하고 라이브뷰를 본 뒤 **창을 닫으면** 저장(15분) |
   | ③ 다음부터 | 전용 폴더에서 바로 꺼냄. 로그인이 풀렸으면 다시 ② |

   - 계정(`expect_account`)을 적어 뒀으면 그것까지 같아야 저장. 실패하면 **예전 세션 파일은 그대로** 두고 코드 1.
   - 왜 전용 폴더: Chrome 136 부터 평소 폴더는 자동화로 못 열고, 다른 폴더는 암호화 열쇠가 다름
     (https://developer.chrome.com/blog/remote-debugging-port). ①은 그래서 안 될 수 있음.
   - 전용 폴더에는 Google 로그인이 남음. 데이터 폴더 안이라 `backup.home` 에는 안 들어감.
   - 지우기: 시크릿으로 올리면(`session-secret --set`) **자동**(올리기에 실패하면 그대로, 남기려면 `--keep-browser`). 직접은 관리 창·
     관리 화면의 "전용 브라우저 삭제" 또는 `login --forget`. 세션 파일·시크릿은 그대로이고, 다음 로그인은 ②부터.
   - `--source own` 처음부터 전용 창 · `--source usual` 평소 브라우저만 · `--browser auto|chrome|edge`
     (auto: 되는 전용 폴더 → alfred.camera 쿠키 → 쓴 흔적 → Windows 기본 브라우저 → Chrome).
2. **세션을 GitHub 시크릿으로:**
   ```
   python -m syncnote.alfred session-secret --set        # gh 로 ALFRED_SESSION_B64 설정(값은 stdin)
   # (gh 없으면 --set 없이 실행 → base64 파일 + 올릴 명령 안내)
   ```
   세션 쿠키는 **채팅/argv 에 남기지 말 것** — session-secret 이 stdin 으로 넘깁니다.

## 솔직한 난관 (깨지기 쉬움 — 러너에서 반복 검증 필요)
1. **Alfred 의 에뮬레이터/루팅 탐지**: 많은 앱이 에뮬레이터에서 로그인·재생을 거부. Play
   Integrity/SafetyNet 우회는 불안정.
2. **로그인/2FA/캡차**: 계정 자동 로그인이 막히거나 수동 개입이 필요할 수 있음.
3. **WebRTC(P2P)가 데이터센터 IP 에서 붙는지**: Alfred 라이브뷰는 P2P — 러너↔폰 연결이
   TURN 없이는 실패할 수 있음.
4. **오디오 캡처**: `adb screenrecord` 는 **영상만·3분 제한**. 그래서 에뮬레이터 오디오를
   PulseAudio sink 로 빼서 `ffmpeg -f pulse` 로 따로 받아야 함(이 설계가 그렇게 함).
5. **Actions 한도**: 호스트 러너 작업은 **최대 6시간**·일회성. 하루종일은 수업 블록별 cron
   으로 쪼개야 함. (상시 24/7 이 꼭 필요하면 작은 클라우드 VM 이 더 맞음 — 그 경우 같은
   `backend=linux` 캡처를 VM 에서 돌리면 됨.)

## 단계 계획
- **단계 0 (완료)**: 캡처를 backend-agnostic 로. `backend="linux"` → x11grab+pulse. 업로드 재사용.
  (이 PR: pipeline.py/config.py + 테스트, 그리고 아래 워크플로 스캐폴드.)
- **단계 1**: 워크플로 스캐폴드(`.github/workflows/alfred-cloud-capture.yml`, **수동 실행만**)에서
  에뮬레이터 부팅 + PulseAudio + Xvfb + `alfred record`(backend=linux, 소스는 테스트 패턴/정적
  화면) + `alfred upload` 의 **파이프라인 전체가 도는지** 검증(Alfred 앱 없이 먼저 배선 확인).
- **단계 2**: 에뮬레이터에 Alfred APK 설치 + 로그인(시크릿) + 라이브뷰 열기 자동화. 탐지/P2P
  난관을 여기서 실측하며 해결(또는 한계 확인).
- **단계 3**: 안정화되면 cron(수업 시간) + 재시도·실패알림. 필요 시 VM 로 승격.

## 카메라 고르기와 신원 게이트 (`alfred/cameras.py` · `identity.py`)
1. **목록:** 1단계에서 세션이 저장되면 그 세션으로 웹뷰어를 잠깐 열어(화면 없이, 안 되면 창으로) 뷰어가 스스로 받는
   `…/device/camera` 응답을 옆에서 읽음. 우리가 따로 요청하지 않음. 결과는 데이터 폴더의 `alfred_cameras.json`. 다시 읽기는
   2단계의 "목록 다시 읽기" 또는 `python -m syncnote.alfred cameras`.
2. **적용:** 2단계에서 계정·카메라를 고르면 `[alfred] expect_account/expect_device` 두 줄과 **세션**(화면 배치 1개 + 그 카메라가
   맨 앞)을 고침. 그래서 클라우드에서 열어도 그 카메라가 뜸. 웹은 승인 코드가 필요하고, 읽어 온 목록에 있는 것만 받음.
   웹에는 카메라 이름·가린 이메일·짧은 열쇠만 나가고 진짜 ID 는 안 나감.
3. **점검:** 세션이 띄울 카메라와 계정이 설정과 **정확히** 같은지 봄(비슷한 이름은 통과 못 함). 다르면 수집 안 함.
4. **시크릿:** 3단계가 `ALFRED_SESSION_B64` 와 함께 `ALFRED_EXPECT_ACCOUNT` · `ALFRED_EXPECT_DEVICE` 도 올림(값은 stdin).
5. **녹화 중:** 고른 카메라가 계정에서 없어졌거나 화면의 카메라 이름이 다른 카메라 것이면 멈추고, 찍힌 파일은 `wrong_camera`
   폴더로 옮겨 올리지 않음.

다시 로그인하면 새 세션에도 전에 고른 카메라를 자동으로 적음.

> **2026-12-28 정정:** 예전에는 `ac.viewer.device.resource` 를 카메라 ID 로 알고 비교했음. 공개된 웹뷰어 스크립트를 보니 이것은
> 브라우저가 스스로 지어내는 **보는 쪽 ID**(`ivuu31WebViewer…`)라, 그 점검은 어느 카메라인지 확인하지 못했음. 예전 값이 적혀 있으면
> 당장 막지는 않고 다시 고르라고 알림.

## 녹화 (`alfred/capture.py`, `alfred capture`)
화면 열기와 녹화를 한 명령이 맡음. 2026-12-03 실행은 Alfred 주소를 열지 못했는데도 빈 화면을 찍고 "성공"으로 끝났음.

| 차례 | 하는 일 | 안 되면 |
|---|---|---|
| 열기 | 창을 가상 화면(720×1280)에 꽉 채움. 주소창·마우스가 안 찍힘 | 결과에 알림 |
| 대기 | 팝업을 닫고, 새 영상이 이어서 들어올 때까지 최대 2분(1분 뒤 한 번 새로 엶) | 녹화 안 함, 실행 실패 |
| 녹화 | 그때 ffmpeg 시작. 영상이 45초 멈추면 새로 엶(간격 2·5·10분) | ffmpeg 가 먼저 끝나면 까닭과 함께 실패 |
| 끝 | ffmpeg 를 먼저 멈추고 창을 닫음. 파일 길이와 가장 큰 소리를 검사 | 영상이 한 번도 없었으면 실패 |

- 결과는 실행 요약에 숫자로만 남김(저장소가 공개라 카메라 이름·계정·장면은 안 적음). 시험 실행도 요약으로 확인.
- 무료 계정은 한 카메라를 **한 번에 한 명**만 볼 수 있음(뷰어 스크립트의 기본값). 녹화 중에 폰이나 PC 로 같은 카메라를 보면
  클라우드 쪽이 끊길 수 있음. 요약의 "영상이 들어온 비율"로 알 수 있음.
- 소리는 1개 화면 배치에서 뷰어가 스스로 켬. 따로 누를 스피커 버튼은 없음.

## 자동으로 시작하기 (`alfred/auto.py` · `tap.py`)
서버 PC 의 `AlfredAuto` 작업(`scripts/alfred_auto.bat`)이 로그온 때 떠서 기다림. `[alfred] enabled = true` 이고 1·2단계(세션·카메라)가
끝나 있어야 함.

| 설정 | 하는 일 | 기본 |
|---|---|---|
| `auto_pc` | 수업 시간에 이 PC 의 **강의 녹화가 돌지 않으면** Alfred 가 **창 없이** 대신 녹화. 끊기면 30초·1·2·5·10분 간격으로 다시 | 켬 |
| `auto_hours = "09:00-21:00"` | 수업이 아닌 그 시간에도 녹화. 수업이 시작되면 멈추고 위의 규칙. 3시간마다 새로 엶 | 비움(수업만) |
| `auto_github` | 수업 중 PC 의 Alfred 가 두 번 이어 실패하면 PC 는 쉬고 GitHub 의 감시에 맡김 | 켬 |

### GitHub 의 감시 (`alfred-class-watch.yml` · `alfred/watch.py`)
PC 가 꺼져 있어도 돎. 시간표는 PC 가 마지막으로 올린 것을 봄. 표의 "수업"은 10분 당긴 시작 기준.

| 때 | 하는 일 |
|---|---|
| 수업 1시간 전 | **녹화 PC 가 감시를 깨움.** 그 뒤 PC 가 꺼져도 GitHub 가 지킴. PC 신호가 없으면 이슈로 알림(수업마다 한 번) |
| 깨어난 뒤 | 켜진 채로 수업을 기다림. PC 가 꺼져 있으면 오늘 마지막 수업까지 남음 |
| 수업 시작 2분 뒤 ~ 끝 | 20초마다 PC 가 녹화하는지 봄. 안 하면 이슈로 알리고 대신 녹화. PC 가 시작하면 멈추고 **계속 지켜봄** |
| PC 는 켜져 있는데 녹화를 안 함 | PC 의 Alfred 에게 6분을 줌(둘이 같이 켜면 서로 끊음). PC 가 포기를 알리면 바로 |

- **예약은 예비일 뿐:** 2026-12 실측으로 이 저장소의 "5분마다" 예약은 하루 4번쯤만 돌았고, 하루 한 번짜리는 2.8~17.6시간 늦었음. 그래서
  **수업 1시간 전부터 PC 가 내내 꺼져 있었으면 GitHub 가 모를 수 있음.** 이것까지 막으려면 PC 밖에서 제때 깨워 줄 것이 따로 필요함.
- PC 의 GitHub 토큰에 **Actions 쓰기**(깨우기)와 Variables 쓰기 권한이 있어야 함(클래식 토큰은 `repo`).
- **끄기:** 저장소 변수 `ALFRED_CLOUD_RECORD` 를 `off` 로 만들면 알림만 함.
- **꼭 필요:** 시크릿 `SYNCNOTE_GITHUB_TOKEN`(Variables 읽기). 없으면 PC 상태를 볼 수 없어 녹화하지 않고 실패로 끝남.
- 한 번에 5시간 20분까지 지킴. 그보다 길면 다음 실행이 이어받음(몇 분 빌 수 있음). 예약은 기본 브랜치(main)에 합쳐야 돎.

### Alfred 를 켤지 정하는 GitHub 변수 (`alfred/gate.py`)
녹화 PC 가 1분마다 살펴 저장소 변수에 적고, PC 와 GitHub 의 Alfred 가 같은 코드로 판단함.

| 변수 | 내용 | 올리는 때 |
|---|---|---|
| `ALFRED_TIMETABLE` | 수업 요일·시각, 쉬는 날. **과목명·교수·강의실은 없음** | 바뀌었을 때 |
| `ALFRED_CLASS_START` | 어느 수업인지, 강의 녹화를 시작한 때, 마지막으로 녹화 중임을 본 때 | 시작할 때 + 녹화 중 1분마다 |
| `ALFRED_CLASS_END` | 어느 수업인지, 강의 녹화가 끝난 때 | 끝날 때 |
| `ALFRED_PRE_MINUTES` | 수업 몇 분 전부터 녹화하는지. `config.toml` 의 `[recording] pre_roll_minutes`(기본 10) | 1분마다. GitHub 에서 고쳐도 되돌아감 |
| `ALFRED_PC_ALIVE` | PC 가 살아 있던 때, PC 의 Alfred 상태(녹화 중·포기) | 1분마다 |

**아래의 "시작"은 10분(`ALFRED_PRE_MINUTES`) 당긴 시각.** 10:00 수업이면 PC 의 강의 녹화가 09:50 에 소리부터 녹음하고(PC 화면은 10:00 부터),
PC 가 시작하지 않으면 Alfred 가 09:52 에 대신 켜짐. 바로 이어지는 수업은 쉬는 시간의 한가운데서 나눔.

| 수업 시간에 | Alfred |
|---|---|
| 시작이 올라왔고 4분 안에 녹화 중이었음 | 금지 |
| 시작이 안 올라옴 | 2분 기다린 뒤 녹화 |
| 시작은 올라왔는데 소식이 4분 끊김(PC 꺼짐) | 녹화 |
| 끝났다고 올라오고 2분 안에 다시 시작하지 않음 | 녹화 |
| Alfred 가 녹화하는 중에 PC 가 시작함 | 1분 반 안에 멈춤 |

- **권한:** PC 에 저장된 GitHub 토큰에 Variables **쓰기**, 저장소 시크릿 `SYNCNOTE_GITHUB_TOKEN` 에 Variables **읽기**가 있어야 함
  (클래식 토큰은 `repo`). 시크릿이 없으면 GitHub 쪽은 실행을 시작할 때의 값만 봄.

- **지금 시험:** `scripts\alfred_auto.bat --minutes 1`
- **한 번에 한 곳만:** 무료 계정은 동시 시청이 1명이고 PC 와 GitHub 가 같은 로그인 세션을 씀. 겹치면 서로 끊어서 차례로만 함.
- **창 없는 녹화:** 화면을 찍지 않고 뷰어가 받은 카메라 영상·소리를 브라우저 안에서 저장함. 모니터를 꺼도 되고, 뷰어의 버튼이나 PC 의 다른
  소리가 안 들어감. PC 가 절전이면 안 됨.
- **상시 녹화는 서버 PC 만:** GitHub 약관이 저장소의 소프트웨어와 무관한 일을 GitHub 서버에서 돌리는 것과 지나친 부담을 주는 것을
  금지하고, 어기면 계정을 정지할 수 있다고 적음. GitHub 는 수업 때 PC 가 녹화하지 않는 경우에만 녹화함. 이것도 같은 조항에 걸릴 수 있음.

## 필요한 시크릿(러너)
- `ALFRED_SESSION_B64`: 로컬에서 저장한 Google 로그인 세션(base64). `login` + `session-secret`.
- `ALFRED_EXPECT_ACCOUNT` / `ALFRED_EXPECT_DEVICE`: 신원 게이트 기대값. 3단계가 같이 올림(위 참고).
- 업로드 토큰(릴리스 쓰기): 업로더(`secrets.py`)는 env **`GITHUB_TOKEN`**(없으면 `GH_TOKEN`/
  `GITHUB_PAT`)를 읽는다. 워크플로의 Upload 단계가 `GITHUB_TOKEN = secrets.SYNCNOTE_GITHUB_TOKEN
  || secrets.GITHUB_TOKEN` 로 넣는다 — 전용 PAT 시크릿 `SYNCNOTE_GITHUB_TOKEN` 이 있으면 그걸,
  없으면 Actions 자동 토큰(같은 레포 릴리스 쓰기엔 `permissions: contents: write` 로 충분)을 쓴다.
  (주의: env 이름을 `SYNCNOTE_GITHUB_TOKEN` 으로만 두면 업로더가 못 읽는다 — 반드시 `GITHUB_TOKEN`.)
- `ALFRED_EMAIL` / `ALFRED_PASSWORD`: 에뮬레이터 Alfred 로그인(단계 2).
- (선택) `ALFRED_APK_URL`: 설치할 APK 위치(Play Store 설치는 Google 계정 필요).

## 관련 코드
- `src/syncnote/alfred/capture.py` — 클라우드 녹화(열기·대기·녹화·검사).
- `src/syncnote/alfred/pipeline.py` — `backend` 별 ffmpeg 입력(gdigrab/dshow ↔ x11grab/pulse).
- `src/syncnote/alfred/__main__.py` — `record` / `upload` 진입점(업로드는 OS 무관).
- `src/syncnote/alfred/upload.py` — `alfred-<날짜>` 릴리스 업로드(재사용).
- `.github/workflows/alfred-cloud-capture.yml` — 클라우드 녹화 워크플로(WIP, 수동 실행).
