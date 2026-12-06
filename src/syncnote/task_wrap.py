"""사용자가 직접 등록한 Scheduled Task 가 로그온 때 **검은 터미널 창을 번쩍이지 않게** 감싼다.

배경: 교실 PC 에는 운영자가 직접 만든 작업(예: AutoDriveBackup — D:\\DriveBackup 로 복사)이
`powershell.exe -File ...` 로 등록돼 있는 경우가 있다. `-WindowStyle Hidden` 플래그가 빠지면
로그온마다 검은 PowerShell 창이 번쩍인다. 우리 자체 작업은 `wscript.exe hidden.vbs` 로 감싸
창이 안 뜨는데, 운영자의 외부 작업은 그 가공을 거치지 않는다.

이 모듈은 doctor 가 그런 외부 작업을 **조용히** 발견해 `hidden.vbs` 로 감싼다. 어느 드라이브
(D:\\, C:\\, …) 위치에 있든 자동 탐색하고, `hidden.vbs` 를 그 .ps1 바로 옆에 두어 자기 완결.

idempotent: 이미 감싸져 있으면 아무 것도 안 함.

안전장치:
- 기본 Allowlist 는 `AutoDriveBackup` 만. 임의의 외부 작업을 다 건드리지 않음.
- `powershell.exe` / `pwsh.exe` / `cmd.exe` 가 Execute 인 Exec Action 만 감쌈. 그 외는 pass.
- 리포의 `scripts/hidden.vbs` 를 소스로 쓰므로 syncnote 가 설치된 레포에서만 돈다.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ALLOWLIST: tuple[str, ...] = ("AutoDriveBackup",)


@dataclass
class WrapResult:
    checked: bool = True
    wrapped: list[str] = field(default_factory=list)
    error: str = ""


def ensure_wrapped(repo: Path | None = None, *,
                   allowlist: tuple[str, ...] = DEFAULT_ALLOWLIST,
                   run: Callable[..., subprocess.CompletedProcess] | None = None,
                   ) -> WrapResult:
    """외부 사용자 작업을 hidden.vbs 로 감싼다. 이미 감싸져 있으면 no-op.

    Windows 외에선 아무것도 안 하고 checked=False 로 돌려줌 (호출자가 조용히 무시 가능)."""
    import sys

    if sys.platform != "win32":
        return WrapResult(checked=False)
    from .tasks import _powershell, repo_root
    _run = run or _powershell

    rp = Path(repo or repo_root())
    script = rp / "scripts" / "wrap_user_tasks.ps1"
    vbs = rp / "scripts" / "hidden.vbs"
    if not script.exists() or not vbs.exists():
        return WrapResult(checked=False, error="wrap_user_tasks.ps1 또는 hidden.vbs 가 없음")

    args = ["-File", str(script), "-VbsSource", str(vbs), "-Allowlist", *list(allowlist)]
    try:
        cp = _run(args, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return WrapResult(checked=False, error=f"PowerShell 실행 실패: {exc}")
    out = (cp.stdout or b"") + (cp.stderr or b"")
    text = out.decode("utf-8", "replace")
    wrapped = [ln.split(":", 1)[1].split("(", 1)[0].strip()
               for ln in text.splitlines() if ln.startswith("wrapped: ")]
    if cp.returncode != 0:
        return WrapResult(checked=False, error=f"rc={cp.returncode} {text[:200]}",
                          wrapped=wrapped)
    return WrapResult(checked=True, wrapped=wrapped)
