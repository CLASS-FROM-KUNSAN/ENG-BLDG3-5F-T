# 자가복구 (resilience)

교실 PC 가 로그온만 되면 수업 녹음·업로드가 자동으로 시작되고, 중요한 것이 **지워져도**
사람 개입 없이 다시 서는 설계. UAC·관리자 프롬프트 없이 사용자 영역(`%LOCALAPPDATA%\sync-note`)에서
완결됩니다.

## 지금까지 구현된 복구 사다리

| 삭제된 것 | 트리거 | 복구 흐름 | 검증 |
|---|---|---|---|
| `.venv` | `_common.bat` → `repair_env.ps1` | `bootstrap_python.ps1` 로 python-build-standalone 3.12.16 받아 `%LOCALAPPDATA%\sync-note\runtime\.venv` 재구축 → `requirements.txt` 설치 | 실기 hum-3f-1331 녹색 |
| Python 설치 전체 | 위와 동일 | 번들 CPython 으로 복구 venv. Windows `py.exe` launcher 는 있어야 함 | 실기 hum-3f-1331 녹색 (Python311 폴더 숨김 → 복구) |
| git | `python -m syncnote.git_fetch` (updater 가 자동 호출) | pinned MinGit 2.56 zip (SHA-256) 받아 리포 `tools/git` 로 설치 | 실기 hum-3f-1331 녹색 (`C:\Program Files\Git` 숨김 → 복구) |
| ffmpeg / SoX | `ffmpeg_fetch.pip_install` → `winget` → `ffmpeg_fetch.auto`(GitHub release) | 다단 폴백 | 운영 중 실측 OK |

## 아직 구상 단계 — pip 패키지 손상 + winget 부재

### 실패 패턴 (Windows 10 19044·오래된 교실 PC 에서 관측 가능)

| 원인 | pip 증상 | winget 증상 |
|---|---|---|
| 사내망 SSL MITM (학교 프록시) | `CERTIFICATE_VERIFY_FAILED` | `0x80072EFE` |
| TLS 1.2 비강제 (`SchUseStrongCrypto` 미설정) | 핸드쉐이크 중단 | 동일 |
| App Installer 미설치 (Win10 1809 이전) | — | `winget` 명령 없음 |
| Microsoft Store 비활성 (IT 정책) | — | `msstore` 소스 없음 |
| embeddable Python → `ensurepip` 없음 | `No module named pip` | — |
| 프록시 미설정 | 타임아웃 | 타임아웃 |

### Step 0 — 진단 (이번 PR 에서 구현, `pkg_diag.py`)

doctor 에 "패키지 복구 능력(진단)" 섹션 추가. 각 단계를 짧게 찔러만 보고 결과만 돌려줍니다
(수정 금지). 측정:

- `python -m pip --version` 실행 가능 여부
- `pip install --dry-run pip` 으로 PyPI TLS 왕복
- urllib 로 pypi.org / github.com HEAD (Tier 2/3 전제조건)
- `winget --version` + `winget source list` (msstore·winget 소스)
- `HTTP(S)_PROXY` 환경변수 (호스트만, 자격증명 가림)
- `.NET SchUseStrongCrypto` 레지스트리

**데이터 수집 목적**. 어느 PC 에서 어떤 실패 패턴이 나오는지 알게 되면 Step 1–6 중 실제로 필요한
사다리만 구현.

### Step 1–6 — 복구 사다리 (아직 구현 전; 각 단계 독립)

1. **pip 자체 치유** — `pip install --upgrade pip`, cache purge, TLS1.2 강제.
2. **pip 보강** (`ensurepip` → pinned `get-pip.py`).
3. **SSL 우회 (사용자 결정 필요)** — `--trusted-host` 플래그. 보안 완화라 config 플래그로만.
4. **오프라인 wheel 번들 fallback** — GitHub Releases 에 핵심 wheel 미러 (SHA-256 pin),
   `pip install --no-index --find-links` 로 설치. `ffmpeg_fetch` 와 같은 패턴.
5. **winget 대체 경로** (외부 도구 전용) — 실패 시 GitHub Releases 에서 직접 zip. ffmpeg/sox/git 는
   이미 구현됨. Tailscale 은 공식 MSI URL 로 추가 필요.
6. **안내 후 정지** — `incidents` 에 `PACKAGE.HEAL.FAILED(pkg, reason, tried=[...])` 기록, doctor 가 빨갛게.

### 구현 전 확인

Step 1–6 을 전부 만들 필요는 없을 수 있음. Step 0 진단을 세 PC 에서 돌려서 실제로 어떤
실패 패턴이 관측되는지 본 뒤 그에 맞춰 짓는다.

## 설계 원칙 (전체 공통)

- **UAC 불필요** — 사용자 영역 복구를 1차로, 리포 쓰기는 가능할 때만.
- **단일 서비스 의존 금지** — PyPI 안 되면 GitHub, GitHub 안 되면 번들.
- **핀 + 해시** — 모든 다운로드 URL 과 SHA-256 을 코드에 핀. 서프라이즈 금지.
- **사람이 읽을 수 있는 로그** — `[pkg-heal] soundcard: pip ok` 처럼 어디서 성공·실패했는지 한 줄씩.
- **진단은 수정 아님** — Step 0 은 상태만. 자동 수정은 Step 1 부터이고 각 Step 은 이전이 실패했을 때만.

## 사용자 백업 작업 자동 등록·배포 (doctor 조용 등록)

운영자가 `Register-AutoBackupTask.ps1` + `AutoDriveBackup.ps1` (레거시 이름 `ResticDriveBackup.ps1` 도 허용) 쌍을 어느 폴더에든 심어 두고 Task 등록 명령을 잊은 경우: `AutoDriveBackup` Scheduled Task 가 아예 존재하지 않아 USB/외장 드라이브 백업이 **한 번도 돌지 않는다**. 로그가 없어 발견이 늦는다. 심지어 **쌍 자체가 없는** PC 도 있다.

`doctor` 가 지나가는 김에 `src/syncnote/task_register.py` → `scripts/ensure_user_backup_task.ps1` 을 돌려 조용히 등록 시도. 다섯 상태 분기:

| 상황 | 처리 |
|---|---|
| Task 이미 등록돼 있음 | silent no-op (출력 없음) |
| 디스크에 쌍 발견 + 관리자 | `Register-AutoBackupTask.ps1` hidden 실행 → **registered** |
| 쌍 발견 + 관리자 아님 | **needs-admin** 한 줄만 (UAC 프롬프트 금지) |
| 쌍 없음 + 관리자 | `scripts/user_backup_templates/` 에서 `C:\Tools\` 로 템플릿 **배포** + hidden 등록 → **deployed+registered** |
| 쌍 없음 + 관리자 아님 | 템플릿 배포까지만, `C:\Tools\Register-AutoBackupTask.ps1 를 관리자로 실행` 안내 → **deployed** |

### 배포 템플릿의 기본 배치

- 스크립트: `C:\Tools\AutoDriveBackup.ps1`, `C:\Tools\Register-AutoBackupTask.ps1`
- 백업 저장소: `C:\DriveBackup`
- 리포 안의 원본은 `scripts/user_backup_templates/` 에 UTF-8 BOM 으로 보관. `Copy-Item` 으로 byte-exact 배포(메모장 재저장 금지 안내 포함).

### 멀티 디스크 PC 분기

`Win32_DiskDrive` 가 2개 이상이거나, 시스템 드라이브가 아닌 고정 디스크(DriveType=3) 가 128 GB 초과면 **파티션/추가 디스크가 있다고 판단**. 그 경우 `C:\Tools\` 로 똑같이 배포하되 **`REVIEW_REQUIRED.txt`** 를 동봉해 사람이 백업 저장소 경로(`-BackupRoot D:\DriveBackup` 등)를 다시 정하도록 안내. 원칙은 C: 드라이브이지만, 추가 디스크 운영 시 `.\Tools` 방식 예외를 열어 둠.

### 구문 검사 선행

배포 직후 `[Parser]::ParseFile` 로 BOM 손상·메모장 재저장을 선제적으로 잡음. 깨진 스크립트를 스케줄러에 올리면 5 분마다 조용히 실패만 반복하므로.

doctor 출력 예:
- 등록 성공: `사용자 백업 작업 자동 등록: AutoDriveBackup (D:\Tools\Register-AutoBackupTask.ps1)`
- 배포+등록: `사용자 백업 작업 템플릿 배포 + 자동 등록: AutoDriveBackup (C:\Tools\Register-AutoBackupTask.ps1)`
- 배포만: `사용자 백업 작업 템플릿 배포됨(관리자 필요): AutoDriveBackup — ... 관리자로 실행. 파티션/추가 디스크가 있다면 REVIEW_REQUIRED.txt 를 먼저 보세요.`

## 참고

- `scripts/bootstrap_python.ps1` — python-build-standalone 다운로드 패턴 (pinned, SHA-256).
- `src/syncnote/git_fetch.py` — MinGit zip 다운로드.
- `src/syncnote/ffmpeg_fetch.py` — pip→winget→release 다단 폴백 (좋은 참고).
- `src/syncnote/sox_fetch.py` — GitHub release 직다운.
- `src/syncnote/pkg_diag.py` — Step 0 진단 (이번 PR).
