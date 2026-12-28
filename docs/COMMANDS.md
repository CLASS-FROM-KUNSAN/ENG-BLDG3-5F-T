# 명령어 · 정규화 구조 · 완전 삭제

이 문서는 세 가지를 한곳에 모읍니다.
1. **무엇을 실행하나** — 진입점과 전체 명령어 트리.
2. **정규화된 구조** — 어디에 무엇이 설치·생성되고, 어떻게 스스로 복구되는가.
3. **완전 삭제** — 라이브러리·레지스트리·작업 스케줄러 등록을 어떻게 지우는가.

설치 자체는 [SETUP.md](SETUP.md), 스크립트 규칙은 [SCRIPTS.md](SCRIPTS.md), 설정값은
[CONFIG.md](CONFIG.md) 를 보세요. 여기서는 겹치는 부분은 링크로 넘깁니다.

---

## 1. 어떻게 실행하나 (진입점)

**세 가지 길이 있고, 전부 같은 코드를 부릅니다.**

1. **`scripts\*.bat` 더블클릭 (권장 — 사람용).**
   `_common.bat` 이 파이썬을 고르고(`_find_python`), `PYTHONPATH=src`·UTF-8·실행정책을
   맞춘 뒤 해당 `python -m syncnote …` 를 부릅니다. 끝나면 `pause` 로 멈춰 메시지를 볼 수 있습니다.
2. **작업 스케줄러 (자동).** 로그온/시간 트리거가 `hidden.vbs → *.bat` 를 창 없이 돌립니다
   (4장 참조).
3. **직접 CLI (고급/디버그).** PowerShell 에서:
   ```powershell
   $env:PYTHONPATH = "src"        # src-layout — 설치(pip install) 하지 않습니다
   py -m syncnote <명령> [옵션]    # py 는 런처. .venv 를 쓰려면 .venv\Scripts\python.exe
   py -m syncnote.alfred <명령>    # Alfred 독립 채널
   ```
   > **정규화 규칙:** 스크립트 안에서는 `python`/`py` 를 직접 부르지 않고, `_find_python` 이 고른
   > `%PY%` 만 씁니다(기기마다 python/py/python3 가 다르고, MS Store 가짜 python.exe 가 잡히는
   > 문제 때문 — [SCRIPTS.md](SCRIPTS.md) 규칙 2, [SETUP.md](SETUP.md) "파이썬 실행 규칙").

---

## 2. 명령어 트리

### 2.1 `python -m syncnote` — 강의 녹화·수집 본체

| 명령 | 하는 일 | 감싸는 `.bat` |
|------|---------|--------------|
| `doctor` | 환경·전제조건 점검(+빠진 작업 자동 등록) | `doctor.bat` |
| `devices` | 오디오 장치 목록 | `devices.bat` |
| `audio-check` | 소리 입출력 단계별 점검(마이크가 실제로 들어오는지) | `audio_check.bat` |
| `config` | 설정(config.toml) 검증 | — |
| `secrets` | 비밀번호/토큰 관리(Windows 자격 증명 관리자) | `set_password.bat` |
| `tasks` `status`\|`ensure` | 작업 스케줄러 등록 확인 / 지금 등록 | (자동) |
| `update` | 레포 업데이트(`git pull origin main`) — 녹화 중이 아닐 때만 | `update.bat` |
| `incidents` `status`\|`flush` | 실패·오류 이슈 대기열 보기 / 지금 올리기 | — |
| `remote-ops` | 소유자가 GitHub 로 올린 **서명된** 원격 git 계획 실행 | `remote_ops.bat` |
| `eclass` `probe`\|`sync` | 페이지 구조 탐색(디버그) / 자료 수집 후 릴리스 업로드 | `eclass_probe.bat`·`eclass_sync.bat` |
| `record` `start` | 지금 바로 녹화 | `record_now.bat` |
| `record` `schedule` | 시간표대로 대기하다 녹화 | `record_schedule.bat` |
| `record` `watch` | 프로그램이 뜨면 자동 녹화 | `record_watch.bat` |
| `record` `guard` | 녹화 중이 아닐 때 남은 파일을 확인해 못 올린 것 올림 | `record_guard.bat` |
| `record` `recover` | 녹화 중 꺼져 남은 조각을 파일로 만들어 올림 | — |
| `record` `remux` | 소리만 녹음해 둔 것을 ffmpeg 없이 파일로 | — |
| `timetable` `edit` | 시간표·설정 편집기(PySide6 GUI) | `timetable_edit.bat` |
| `transcribe` `queue`\|`warmup` | 전사 대기열 처리 / 모델 미리 받기 | `transcribe_run.bat` |
| `stream` `start`\|`schedule`\|`link`\|`cleanup` | 실시간 송출 시작/예약/링크/정리 | `stream_now.bat`·`stream_schedule.bat` |
| `audio` `record`\|`tools` | 화면 없이 소리만 녹음 / 녹음 도구 점검 | `record_audio.bat` |
| `backup` `home`\|`prune` | 홈 백업 / 오래된 백업 정리 | `home_backup.bat`·`home_prune.bat` |
| `activity` `gate`\|`export`\|`watch-acrobat` | 활동 로그 무결성 게이트 / 복호 내보내기 / Acrobat 감시 | `activity_host.bat` |
| `upload` | 쌓인 녹화·자료를 릴리스로 올림 | — |

각 명령의 옵션은 `py -m syncnote <명령> -h` 로 봅니다.

### 2.2 `python -m syncnote.alfred` — Alfred 독립 채널(폰 카메라)

강의 녹화와 **완전 분리**된 별도 진입점·전용 락입니다([ALFRED_CLOUD.md](ALFRED_CLOUD.md)).

| 명령 | 하는 일 |
|------|---------|
| `gui` | **관리 창(PySide6)** — 아래 전부를 버튼으로 (`scripts\alfred_admin.bat`) |
| `doctor` | Alfred 설정·전제조건 점검(enabled면 신원 필수값도) |
| `record` `[--minutes N]` | 뷰어/화면 → 조각 mkv (녹화만) |
| `relay` | VB-CABLE → icecast `/alfred` (중계만) |
| `run` `[--minutes N]` | 녹화 + 중계 + 주기 업로드 |
| `upload` `[--dry-run]` | 쌓인 조각을 `alfred-YYYY-MM-DD` 릴리스로 |
| `login` `--real-chrome [--copy-profile] [--wait N]` | 창 브라우저로 로그인해 세션 저장 |
| `verify-session` `[--require]` | 세션이 지정 계정/기기인지 **정확 일치** 검증(신원 게이트) |
| `view` `--headful` | (CI) 저장 세션으로 라이브뷰 유지 |
| `session-secret` `--set` | 세션을 base64 로 GitHub 시크릿(`ALFRED_SESSION_B64`)에 올림 |

### 2.3 사람이 더블클릭하는 `.bat` (요약)

`setup.bat`(최초 설치) · `doctor.bat`(점검) · `devices.bat` · `audio_check.bat` ·
`set_password.bat`(비번/토큰) · `timetable_edit.bat`(시간표·설정 GUI, 관리자 권한) ·
`alfred_admin.bat`(Alfred 관리 창, 관리자 권한) · `record_now.bat` · `stream_now.bat` ·
`update.bat` · `install_ffmpeg.bat` · `open_data_folder.bat`. 자세한 목록·규칙은
[SCRIPTS.md](SCRIPTS.md).

---

## 3. 정규화된 구조

핵심 생각: **필요한 모든 것을 스스로 담고(self-contained), 지워지면 스스로 되돌린다
(self-healing).** 그래서 교실 PC 에서 Python·git·라이브러리가 사라져도 창·UAC 없이 복구됩니다.

### 3.1 어디에 무엇이 있나

```
<레포>  (예: C:\Program Files\<PC-이름>, git clone 위치)
  src\syncnote\...        앱 코드(src-layout — pip 설치 안 함, PYTHONPATH=src 로 씀)
  scripts\...             진입점 .bat / .ps1
  config.toml            설정(git 에 안 올라감 — 각 PC 에서 만듦)
  .venv\                 가상환경(시스템/번들 파이썬으로 만듦)
  .python\python\        번들 파이썬(시스템 파이썬이 없을 때 setup 이 받아 둠)
  tools\ffmpeg\bin\      번들 ffmpeg (있으면 _common 이 PATH 에 올림)
  tools\git\             번들 MinGit (git 이 지워졌을 때)

%LOCALAPPDATA%\sync-note\             ← 기본 data_dir 이자 복구 런타임의 집
  runtime\.venv\          사용자쓰기 복구 가상환경 (레포 .venv 를 못 쓸 때)
  runtime\.python\python\ 사용자쓰기 복구 파이썬
  eclass\<학기>\<과목>\<메뉴>\   수집 자료
  recordings\<날짜>\<세션>\      녹화
  transcripts\<날짜>\<세션>\     전사
  alfred\                        Alfred 조각(강의와 분리)
  logs\  state\  tmp\            로그 · 상태(락/스탬프/세션) · 임시
  tools\git\                     updater 가 받은 MinGit(런타임 복구용)
```

> `data_dir` 기본값은 `%LOCALAPPDATA%\sync-note`(설정 `general.data_dir` 로 바꿀 수 있음).
> 그래서 **데이터와 복구 런타임이 같은 폴더(`%LOCALAPPDATA%\sync-note`) 아래**에 있습니다 —
> 삭제할 때 참고(5장).

### 3.2 파이썬 선택 순서 (`_find_python.bat` — 정규화의 핵심)

"어느 파이썬을 쓰나" 를 **한 곳에서** "실제로 돌고 ≥3.10" 기준으로 정합니다. 순서:

1. `SYNCNOTE_PYTHON` (사용자 지정, 전체 경로/명령)
2. 레포 `.python\python\python.exe` (번들)
3. 사용자 `%LOCALAPPDATA%\sync-note\runtime\.python\python\python.exe` (번들, 복구)
4. 그걸로 만든 `.venv`: 레포 `.venv\Scripts\python.exe` → 없으면 사용자 `runtime\.venv\…`

(시스템 `python`/`py -3`/`python3`/`py` 도 후보지만, `Python` 만 찍고 실패하는 MS Store
가짜 python.exe 는 자동으로 걸러집니다.)

### 3.3 스스로 되돌리는 복구(정규화 로직)

모든 복구는 **사용자쓰기 위치 + 멱등(idempotent) + 관리자/UAC 없음**입니다. `_common.bat`
(모든 스크립트가 먼저 부름)이 상태를 보고 필요할 때만 실행합니다.

| 무엇이 없어지면 | 어떻게 되돌리나 | 코드 |
|----------------|----------------|------|
| 시스템 파이썬이 지워져 `.venv` 가 안 돎 | 번들 파이썬을 받아 `%LOCALAPPDATA%\…\runtime` 에 `.venv` 재생성 | `scripts\repair_env.ps1`, `bootstrap_python.ps1` |
| git 프로그램이 지워짐 | MinGit 을 `data_dir\tools\git` 에 받아 PATH 에 올림 | `src\syncnote\git_fetch.py` |
| `.venv` 가 깨짐(다른 PC 에서 복사 등) | 옆으로 치우고 새로 만듦(`.venv.broken-*` 는 정리) | `setup.bat`, `repair_env.ps1` |
| 라이브러리(패키지)가 빠짐 | `requirements.txt` 로 다시 설치 | `setup.bat` |

관련 설계·교차검증은 [SETUP.md](SETUP.md)·커밋 이력(복구 PR) 참조.

---

## 4. 등록되는 것 (작업 스케줄러 · 레지스트리 · 자격증명)

### 4.1 작업 스케줄러 — 폴더 `\Sync Note\`

`scripts\register_tasks.ps1` 이 등록합니다(자동: `doctor`/`setup`/시간표 저장 때 확인).
**로그온한 경우에만 실행**이라 보통 관리자 권한이 필요 없습니다.

등록되는 작업 이름(최대 12개, 설정에 따라 일부만):
`EclassSync` · `RecordSchedule` · `RecordWatch` · `RecordGuard` · `TranscribeQueue` ·
`HomeBackup` · `HomePrune` · `TerminalAudio` · `StreamSchedule` · `AlfredAuto` · `AutoUpdate` · `RemoteOps`.

- 확인: `py -m syncnote tasks status`
- 지금 등록: `py -m syncnote tasks ensure`
- 자동 확인 끄기: 환경변수 `SYNCNOTE_NO_TASK_CHECK=1`

### 4.2 레지스트리 — 이 프로젝트가 바꾸는 값은 둘뿐

1. **PowerShell 실행 정책** → `RemoteSigned`
   (`scripts\exec_policy.ps1`. `CurrentUser` 는 항상, 관리자로 실행되면 `LocalMachine` 도.
   `.ps1` 을 돌릴 수 없는 정책일 때만 바꿈. 키: `HKCU:\Software\Microsoft\PowerShell\1\
   ShellIds\Microsoft.PowerShell\ExecutionPolicy`.)
2. **마이크 접근 허용** → `ConsentStore\microphone` 의 `Value = "Allow"`
   (`src\syncnote\recorder\devices.py` `enable_mic_permission`. 이미 Allow 면 건드리지 않음.
   키: `…\CapabilityAccessManager\ConsentStore\microphone`(HKCU/HKLM) 및 그 `\NonPackaged`.)

> 그 밖에 자동시작용 `Run` 키 등은 쓰지 않습니다(자동 실행은 작업 스케줄러만 씀).
> TPM/SecureBoot 레지스트리는 **읽기만** 합니다(`activity\gate.py`).

### 4.3 자격증명 — Windows 자격 증명 관리자(keyring)

비밀번호/토큰은 파일이 아니라 자격 증명 관리자에 저장됩니다(eclass 비번, GitHub 토큰, icecast
등). `set_password.bat` / `py -m syncnote secrets` 로 관리합니다.

---

## 5. 완전 삭제 (uninstall)

> 아래는 **되돌릴 수 없는 삭제**입니다. 녹화·전사·수집 자료가 `data_dir` 에 있으니, 지우기
> 전에 옮겨 두세요. PowerShell 에서 순서대로 실행합니다.

**① 자동 실행 중지 + 작업 전부 삭제**
```powershell
# 권장: 등록 스크립트의 제거 모드(폴더째 정리)
powershell -ExecutionPolicy Bypass -File scripts\register_tasks.ps1 -Remove

# 또는 수동(스크립트가 없을 때) — \Sync Note\ 아래 전부 해제
Get-ScheduledTask -TaskPath "\Sync Note\" -ErrorAction SilentlyContinue |
  Unregister-ScheduledTask -Confirm:$false
```

**② 레지스트리 되돌리기 (선택 — 둘 다 무해하므로 그대로 둬도 됨)**
```powershell
# PowerShell 실행 정책을 원래(미설정)로
Set-ExecutionPolicy Undefined -Scope CurrentUser  -Force
Set-ExecutionPolicy Undefined -Scope LocalMachine -Force   # 관리자 PowerShell 에서만

# 마이크 접근은 설정 > 개인정보 보호 > 마이크 에서 되돌리거나, 값으로:
#   Set-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone' Value Deny
```

**③ 자격증명 삭제 (자격 증명 관리자)**
```powershell
# 저장한 항목 보기/삭제: 제어판 > 자격 증명 관리자 > Windows 자격 증명
#   프로젝트가 쓰는 keyring 서비스명은 "sync-note" 입니다:
cmdkey /list | Select-String sync-note
```

**④ 파일 · 런타임 · 데이터 삭제**
```powershell
# 복구 런타임 + 데이터(기본 data_dir 이 같은 폴더) — 녹화/전사/수집물까지 사라짐!
Remove-Item -Recurse -Force "$env:LOCALAPPDATA\sync-note"

# 레포 폴더(앱 코드 + .venv + .python + tools\ffmpeg + tools\git + config.toml)
#   관리자 권한이 필요할 수 있음(C:\Program Files 아래면).
Remove-Item -Recurse -Force "<레포 경로>"
# data_dir 을 general.data_dir 로 딴 데 지정했다면 그 폴더도 함께 삭제.
```

**⑤ 외부 설치물 (선택 — 다른 앱도 쓸 수 있으니 확인 후)**
```powershell
# Playwright 브라우저
Remove-Item -Recurse -Force "$env:LOCALAPPDATA\ms-playwright"
# VB-CABLE / Tailscale 은 Windows '앱 제거' 또는:
winget uninstall VB-CABLE
winget uninstall Tailscale.Tailscale
```

삭제 후 확인: `Get-ScheduledTask -TaskPath "\Sync Note\"` 가 아무것도 없으면 작업 등록이
깨끗이 지워진 것입니다.
