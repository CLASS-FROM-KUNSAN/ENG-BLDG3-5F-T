# Alfred 클라우드 녹화 (PC 없이 깃허브에서)

## 왜
HUM-4F 같은 교실은 **PC 물리 마이크가 없고**, 안드로이드 폰의 **Alfred 카메라**가 영상·음성
소스입니다. 지금 syncnote 의 Alfred 채널은 **PC 에서** Alfred 뷰어 창을 `gdigrab`(영상) +
VB-CABLE `dshow`(오디오)로 캡처합니다. 그래서 **PC 가 꺼지면 아무것도 녹화/업로드되지
않습니다**(폰은 켜져 있어도). 이를 **PC 없이 클라우드(GitHub Actions)에서** 돌게 하는 것이
목표입니다.

## 선택한 접근 (사용자 결정)
**Alfred 앱은 그대로 두고**, 클라우드가 **Android 에뮬레이터**로 Alfred 뷰어를 띄워 그 화면을
캡처합니다. 즉 "PC 의 뷰어 캡처"를 클라우드 에뮬레이터로 옮깁니다.

```
폰(Alfred 카메라, 온라인) ──Alfred 클라우드──▶ [GitHub Actions 러너]
                                                 Android 에뮬레이터(Alfred 뷰어 로그인·라이브뷰)
                                                 → x11grab(영상)+pulse(오디오) → 조각 mkv
                                                 → python -m syncnote.alfred upload → GitHub 릴리스
```

- **cron 트리거**로 수업 시간마다 깨어나 **≤6h**(Actions 작업 한도) 녹화 후 업로드하고 종료.
- 업로드는 **이미 OS 무관**(`alfred upload` = GitHub REST). 바뀌는 건 **캡처 입력뿐**:
  `alfred.backend = "linux"` → `x11grab`(에뮬레이터 X 디스플레이) + `pulse`(에뮬레이터 오디오).
  (코드: `src/syncnote/alfred/pipeline.py` 의 `video_input`/`audio_input`.)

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

## 필요한 시크릿(러너)
- `SYNCNOTE_GITHUB_TOKEN`: 업로드용 토큰(릴리스 쓰기). CI 에서 `python -m syncnote secrets
  set github` 로 넣거나 업로더가 env 로 읽게.
- `ALFRED_EMAIL` / `ALFRED_PASSWORD`: 에뮬레이터 Alfred 로그인(단계 2).
- (선택) `ALFRED_APK_URL`: 설치할 APK 위치(Play Store 설치는 Google 계정 필요).

## 관련 코드
- `src/syncnote/alfred/pipeline.py` — `backend` 별 ffmpeg 입력(gdigrab/dshow ↔ x11grab/pulse).
- `src/syncnote/alfred/__main__.py` — `record` / `upload` 진입점(업로드는 OS 무관).
- `src/syncnote/alfred/upload.py` — `alfred-<날짜>` 릴리스 업로드(재사용).
- `.github/workflows/alfred-cloud-capture.yml` — 클라우드 녹화 워크플로(WIP, 수동 실행).
