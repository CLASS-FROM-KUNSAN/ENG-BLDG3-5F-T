"""사용자 자체 설치된 백업 도구(ResticDriveBackup) 가 Scheduled Task 에 **등록돼 있지 않으면**
doctor 가 조용히 등록해 준다.

배경: 교실 PC 운영자가 `D:\\Tools\\Register-AutoBackupTask.ps1` 과 `ResticDriveBackup.ps1`
쌍을 두고도 Task 등록 명령을 잊고 떠나는 경우가 있다. 그러면 백업이 **한 번도 돌지 않는다**
— 로그도 없어 발견이 늦는다. 쌍이 디스크에 **어디에** 있든 찾아내 등록한다.

idempotent:
- Scheduled Task 이미 있으면 no-op.
- 쌍이 디스크에 없으면 no-op.
- 관리자 권한이 없으면 등록 안 하고 '등록 필요' 로 조용히 보고(UAC 프롬프트는 안 띄움).

실행자는 `scripts/ensure_user_backup_task.ps1`. 이 모듈은 그 결과 한 줄을 읽어 상태로 매핑.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass
class RegisterResult:
    """돌려줄 상태 하나: 등록됨/등록 필요(관리자)/쌍 없음(no-op)/이미 있음/오류."""
    state: str                       # 'registered' | 'needs-admin' | 'not-found' | 'already' | 'error'
    detail: str = ""


def ensure_user_backup_task(repo: Path | None = None, *,
                            run: Callable[..., subprocess.CompletedProcess] | None = None,
                            ) -> RegisterResult:
    """ResticDriveBackup Task 가 없으면 조용히 등록 시도. Windows 외는 no-op."""
    import sys

    if sys.platform != "win32":
        return RegisterResult("not-found")           # 플랫폼 밖은 그냥 조용히
    from .tasks import _powershell, repo_root
    _run = run or _powershell

    rp = Path(repo or repo_root())
    script = rp / "scripts" / "ensure_user_backup_task.ps1"
    if not script.exists():
        return RegisterResult("error", f"없음: {script}")

    try:
        cp = _run(["-File", str(script)], timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        return RegisterResult("error", f"PowerShell 실행 실패: {exc}")
    out = ((cp.stdout or b"") + (cp.stderr or b"")).decode("utf-8", "replace").strip()
    if cp.returncode != 0:
        return RegisterResult("error", f"rc={cp.returncode} {out[:200]}")
    if not out:
        return RegisterResult("already")             # 이미 등록됨 — 조용한 no-op
    first = out.splitlines()[0].strip()
    if first.startswith("registered:"):
        return RegisterResult("registered", first.split(":", 1)[1].strip())
    if first.startswith("needs-admin:"):
        return RegisterResult("needs-admin", first.split(":", 1)[1].strip())
    if first == "not-found":
        return RegisterResult("not-found")           # 쌍이 디스크에 없음 — 할 일 없음
    if first.startswith("register-failed"):
        return RegisterResult("error", first)
    return RegisterResult("error", first[:200])
