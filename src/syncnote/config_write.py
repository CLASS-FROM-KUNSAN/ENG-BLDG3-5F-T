"""config.toml 쓰기. 모든 저장(웹 설정·시간표·스위치·카메라, PC 의 창)이 이 길 하나를 지남.

저장소가 C:\\Program Files 아래에 있으면 낮은 권한으로 도는 작업(관리 서버)은 그 **폴더**에 새 파일을 못 만듦. 예전에는 늘 폴더에
.bak 과 .tmp 를 만들어서 저장이 통째로 실패했고, 안내는 "파일이 열려 있는지 확인" 뿐이었음(2026-12-28).

  1. 보통: 폴더에 임시 파일을 쓰고 바꿔치기(중간에 꺼져도 온전함)
  2. 폴더에 못 쓰면: 원본을 데이터 폴더에 남기고, 파일 **안을** 고쳐 씀. 실패하면 원본으로 되돌림
  3. 파일에도 못 쓰면: 까닭을 가려 WriteFailed(.why). 권한 때문이면 서버 PC 에서 doctor.bat 이 이 파일 하나만 열어 줌(allow)
"""

from __future__ import annotations

import errno
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

from .logging_setup import get as get_logger

log = get_logger("config_write")

FIX = "서버 PC에서 scripts\\doctor.bat 을 한 번 실행하고, 뜨는 창에서 '예'를 누르세요. 이 파일에만 쓰기를 허락합니다."


class WriteFailed(OSError):
    """저장하지 못함. why 는 사람에게 보여 줄 까닭과 할 일(경로·사용자 이름 없음)."""

    def __init__(self, why: str, code: str = "other"):
        super().__init__(why)
        self.why, self.code = why, code


class WriteDenied(WriteFailed, PermissionError):
    """원래 PermissionError 였던 것. 그것을 기다리는 쪽도 그대로 받음."""


def _held(path: Path) -> WriteFailed:
    return WriteDenied(f"다른 프로그램이 {path.name} 을 붙잡고 있습니다. 서버 PC에서 이 파일을 연 창을 닫고 다시 하세요.", "open")


def explain(path: Path, exc: OSError) -> WriteFailed:
    win = getattr(exc, "winerror", None)
    if win in (32, 33):
        return _held(path)
    if exc.errno == errno.ENOSPC or win in (39, 112):
        return WriteFailed("서버 PC의 디스크가 가득 찼습니다. 공간을 비우고 다시 하세요.", "full")
    if isinstance(exc, PermissionError):
        try:
            st = path.stat()
            locked = bool(getattr(st, "st_file_attributes", 0) & 1) or not st.st_mode & stat.S_IWUSR
        except OSError:
            locked = False
        if locked:
            return WriteDenied(f"{path.name} 이 '읽기 전용' 으로 돼 있습니다. 서버 PC에서 파일 속성의 읽기 전용을 푸세요.", "readonly")
        return WriteDenied(f"관리 서버의 계정에 {path.name} 을 고칠 권한이 없습니다. {FIX}", "denied")
    return WriteFailed(f"서버 PC에서 {path.name} 에 쓰지 못했습니다({type(exc).__name__}{f' {win or exc.errno}' if win or exc.errno else ''}).")


def backup_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    return (Path(base) / "sync-note" if base else Path.home() / ".sync-note") / "config-backup"


def _backup(p: Path, original: bytes) -> None:
    try:
        p.with_name(p.name + ".bak").write_bytes(original)
    except OSError:
        d = backup_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / (p.name + ".bak")).write_bytes(original)


def _inside(p: Path, data: bytes) -> None:
    with p.open("r+b") as f:
        f.write(data)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())


def write(p: Path, data: bytes, original: bytes, *, backup: bool = True) -> None:
    """못 쓰면 WriteFailed."""
    from .timetable.model import _replace_with_retry
    p = Path(p)
    try:
        if original and backup:
            _backup(p, original)
        tmp = p.with_name(p.name + ".tmp")
        try:
            tmp.write_bytes(data)
        except PermissionError:
            if not original or not p.is_file():
                raise
        else:
            try:
                _replace_with_retry(tmp, p)
            except PermissionError as exc:
                # 폴더에는 쓸 수 있는데 바꿔치기만 안 됨 = 누가 파일을 열어 둠(Windows 는 이것도 '액세스 거부' 5번으로 알림).
                # 남이 쥔 파일 안을 덮어쓰지 않고 그만둠
                bad = explain(p, exc)
                raise (bad if bad.code == "readonly" else _held(p)) from exc
            return
        # 폴더에는 못 써도 파일은 고칠 수 있을 수 있음. 원본을 못 남기면 하지 않음(쓰다 꺼지면 되돌릴 것이 없음)
        if not backup:
            d = backup_dir()
            d.mkdir(parents=True, exist_ok=True)
            (d / (p.name + ".before")).write_bytes(original)
        for n in range(10):
            try:
                _inside(p, data)
                return
            except PermissionError:                     # 파일을 못 염 → 아무것도 안 바뀜. 백신이 잠깐 잡은 것일 수 있음
                if n == 9:
                    raise
                time.sleep(0.05)
            except OSError:                             # 쓰다가 실패(디스크 가득 등) → 원본으로
                _inside(p, original)
                raise
    except OSError as exc:
        bad = exc if isinstance(exc, WriteFailed) else explain(p, exc)
        log.error("설정을 저장하지 못했습니다: %s [%s errno=%s winerror=%s]", bad.why, type(exc).__name__, exc.errno,
                  getattr(exc, "winerror", None))
        raise bad from exc


def trouble(path: str | Path) -> WriteFailed | None:
    """지금 저장할 수 있는지. 파일은 바꾸지 않음."""
    p = Path(path)
    try:
        with p.open("r+b"):
            pass
    except OSError as exc:
        return explain(p, exc)
    return None


# -- 서버 PC 에서 한 번: 이 파일 하나만 쓰기 허락 ---------------------------------------
def _sid() -> str:
    from .exec_policy import _powershell
    cp = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-Command",
                         "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=60, check=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    sid = cp.stdout.strip()
    if not sid.startswith("S-1-") or not all(c.isalnum() or c == "-" for c in sid):
        raise RuntimeError("계정을 알 수 없습니다")
    return sid


def allow_command(path: Path, sid: str) -> str:
    """관리자 창에서 돌릴 PowerShell 한 줄. SID 로 적어, UAC 에서 다른 관리자로 올라가도 원래 계정에 허락됨."""
    inner = f'"{path}" /grant "*{sid}:(M)"'.replace("'", "''")
    return ("try { $p = Start-Process icacls.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden -ArgumentList '" + inner
            + "'; exit $p.ExitCode } catch { exit 1223 }")


def main() -> int:
    """doctor.bat 이 부름. 저장할 수 있으면 아무것도 안 하고, 권한이 없을 때만 UAC."""
    from .config import default_config_path
    p = default_config_path()
    if not p.is_file():
        return 0
    bad = trouble(p)
    if bad is None:
        print("설정 저장: [OK] 관리 화면에서 config.toml 을 고칠 수 있습니다.")
        return 0
    if bad.code != "denied" or sys.platform != "win32":
        print(f"설정 저장: [!] {bad.why}")
        return 1
    print("설정 저장: 이 계정에 config.toml 을 고칠 권한이 없습니다. 뜨는 창에서 '예' 를 누르면 이 파일에만 허락합니다.")
    from .exec_policy import _powershell, ps_env
    try:
        rc = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", allow_command(p, _sid())], env=ps_env(),
                            timeout=600, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"설정 저장: [!] 권한을 바꾸지 못했습니다({exc}).")
        return 1
    bad = trouble(p)
    print("설정 저장: [OK] 이제 관리 화면에서 저장됩니다." if bad is None else
          "설정 저장: [!] 창에서 '아니요' 를 눌렀습니다. 다시 실행하세요." if rc == 1223 else f"설정 저장: [!] 아직 못 고칩니다. {bad.why}")
    return 0 if bad is None else 1


if __name__ == "__main__":
    sys.exit(main())
