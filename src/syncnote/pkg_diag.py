"""pip·winget 접근성과 TLS·프록시 상태를 doctor 가 눈으로 볼 수 있게 — Step 0 진단.

설계 배경(docs/RESILIENCE.md 로 분리 예정):
Windows 10 19044 처럼 오래된 교실 PC 에서는 pip 또는 winget 이 **왜** 안 되는지 눈에 보이지
않아 복구 로직을 짓기 전에 데이터 수집부터 해야 한다. 이 모듈은 각 단계를 짧게 찔러보고
(네트워크 왕복 포함) 결과를 doctor 가 읽을 수 있는 (mark, detail) 쌍으로 돌려준다.

**원칙**: 진단은 수정하지 않는다. 설치 시도, 캐시 삭제, 레지스트리 변경 전부 금지. 결과만.

측정:
- `python -m pip --version` 실행 가능
- `pip install --dry-run` 이 PyPI 를 TCP+TLS 로 왕복할 수 있는가 (실제 설치 안 함; 패키지:
  pip 자신 → 항상 최신 메타만 받고 종료)
- `winget --version` 실행 가능
- `winget source list` 가 msstore 소스를 살려 두고 있는가
- urllib 로 pypi.org 에 HEAD — TLS/프록시 상태
- HTTP_PROXY / HTTPS_PROXY 환경 변수

ASCII only (Windows cp949 콘솔 안전).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class Probe:
    """진단 한 가지 결과. mark 는 O/-/X/!."""
    name: str
    mark: str
    detail: str


_PY = sys.executable
_T = 10            # 초: 각 외부 호출 타임아웃. 교실 PC 에서 doctor 를 느리게 만들지 않게.


def _run(args: list[str], *, run: Callable = subprocess.run, timeout: float = _T) -> tuple[int, str]:
    """cmd 를 짧게 돌리고 (rc, 합친 출력). 예외도 rc=1 로 포장."""
    try:
        cp = run(args, capture_output=True, timeout=timeout, check=False)
    except (FileNotFoundError, subprocess.SubprocessError, OSError) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    out = (cp.stdout or b"") + (cp.stderr or b"")
    return cp.returncode, out.decode("utf-8", "replace").strip()


def pip_runs(run: Callable = subprocess.run) -> Probe:
    """python -m pip --version 실행 가능한가 (ensurepip 가 들어있는가)."""
    rc, out = _run([_PY, "-m", "pip", "--version"], run=run)
    if rc == 0 and "pip" in out.lower():
        first = out.splitlines()[0] if out else "pip"
        return Probe("pip 실행", "O", first)
    if "No module named pip" in out:
        return Probe("pip 실행", "X", "ensurepip 없음 — python -m ensurepip --upgrade")
    return Probe("pip 실행", "X", out or f"rc={rc}")


def pip_reaches_pypi(run: Callable = subprocess.run) -> Probe:
    """pip 가 PyPI 까지 TLS 왕복할 수 있는가. dry-run 으로 실제 설치 없이 메타만.

    대상 패키지: pip 자신 — 어떤 Python 에도 있고 다운로드 크기 거의 0.
    """
    rc, out = _run([_PY, "-m", "pip", "install", "--dry-run", "--quiet",
                    "--disable-pip-version-check", "pip"], run=run, timeout=30)
    if rc == 0:
        return Probe("pip -> PyPI", "O", "정상(dry-run 왕복 성공)")
    low = out.lower()
    if "certificate_verify_failed" in low or "ssl" in low:
        return Probe("pip -> PyPI", "X", "SSL/인증서 실패 — 사내 프록시 또는 TLS 구버전 의심")
    if "could not find a version" in low or "no matching distribution" in low:
        return Probe("pip -> PyPI", "X", "인덱스 응답은 왔으나 메타 해석 실패")
    if "timed out" in low or "timeout" in low:
        return Probe("pip -> PyPI", "X", "타임아웃 — 네트워크 차단 또는 프록시 미설정")
    if "proxy" in low:
        return Probe("pip -> PyPI", "X", "프록시 관련 오류 — HTTP_PROXY/HTTPS_PROXY 확인")
    # unknown but not zero
    first = out.splitlines()[-1] if out else f"rc={rc}"
    return Probe("pip -> PyPI", "X", first[:140])


def winget_runs(which: Callable = shutil.which,
                run: Callable = subprocess.run) -> Probe:
    """winget 명령 자체가 설치되어 실행되는가 (Win10 19044 이전엔 기본 미설치)."""
    if which("winget") is None:
        return Probe("winget 실행", "-", "없음 — App Installer 미설치 (Win10 구버전 흔함)")
    rc, out = _run(["winget", "--version"], run=run)
    if rc == 0:
        return Probe("winget 실행", "O", out.strip() or "설치됨")
    return Probe("winget 실행", "X", out[:140] or f"rc={rc}")


def winget_sources(which: Callable = shutil.which,
                   run: Callable = subprocess.run) -> Probe:
    """winget source list — msstore 소스가 켜져 있는가. 학교 IT 가 Store 차단한 경우 비어 있음."""
    if which("winget") is None:
        return Probe("winget 소스", "-", "winget 없음")
    rc, out = _run(["winget", "source", "list"], run=run)
    if rc != 0:
        return Probe("winget 소스", "X", "조회 실패 — Store 로그인/권한 문제")
    has_msstore = "msstore" in out.lower()
    has_winget = "winget" in out.lower() and "source" not in out.lower().split("winget", 1)[0][-20:]
    parts = []
    parts.append("msstore=" + ("O" if has_msstore else "X"))
    parts.append("winget=" + ("O" if has_winget else "X"))
    mark = "O" if has_msstore and has_winget else ("-" if has_winget else "X")
    return Probe("winget 소스", mark, ", ".join(parts))


def urllib_reaches_pypi(opener: Callable = urllib.request.urlopen) -> Probe:
    """pip 가 깨져 있을 때 urllib 로 TLS 왕복 자체는 되는지 — Tier 2 fallback 의 전제조건."""
    req = urllib.request.Request("https://pypi.org/simple/pip/",
                                 method="HEAD", headers={"User-Agent": "syncnote-doctor/1"})
    try:
        with opener(req, timeout=_T) as r:
            status = getattr(r, "status", None) or r.getcode()
        if status and 200 <= status < 400:
            return Probe("urllib -> PyPI", "O", f"HTTP {status} (TLS·프록시 OK)")
        return Probe("urllib -> PyPI", "X", f"HTTP {status}")
    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", exc))
        if "certificate" in reason.lower() or "ssl" in reason.lower():
            return Probe("urllib -> PyPI", "X", f"TLS/인증서 실패: {reason[:120]}")
        return Probe("urllib -> PyPI", "X", f"네트워크 실패: {reason[:120]}")
    except Exception as exc:                 # noqa: BLE001
        return Probe("urllib -> PyPI", "X", f"{type(exc).__name__}: {str(exc)[:120]}")


def urllib_reaches_github(opener: Callable = urllib.request.urlopen) -> Probe:
    """GitHub Releases 가 닿는지 — Tier 3 wheel 미러 가능성 확인."""
    req = urllib.request.Request("https://github.com/", method="HEAD",
                                 headers={"User-Agent": "syncnote-doctor/1"})
    try:
        with opener(req, timeout=_T) as r:
            status = getattr(r, "status", None) or r.getcode()
        if status and 200 <= status < 400:
            return Probe("urllib -> GitHub", "O", f"HTTP {status}")
        return Probe("urllib -> GitHub", "X", f"HTTP {status}")
    except Exception as exc:                 # noqa: BLE001
        return Probe("urllib -> GitHub", "X", f"{type(exc).__name__}: {str(exc)[:120]}")


def proxy_env() -> Probe:
    """사내 프록시 설정 흔적. 있으면 어느 변수인지만 알림(값은 비밀일 수 있어 호스트만)."""
    names = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "NO_PROXY", "no_proxy")
    seen = {n: os.environ[n] for n in names if os.environ.get(n)}
    if not seen:
        return Probe("프록시 환경변수", "-", "없음(직결)")
    masked = []
    for n, v in seen.items():
        # scheme://host:port 만 남기고 자격증명·경로는 가림
        try:
            from urllib.parse import urlsplit
            u = urlsplit(v)
            host = u.hostname or v
            port = u.port
            masked.append(f"{n}={u.scheme}://{host}" + (f":{port}" if port else ""))
        except Exception:                     # noqa: BLE001
            masked.append(f"{n}=<?>")
    return Probe("프록시 환경변수", "!", "; ".join(masked))


def strong_crypto_registry() -> Probe:
    """Windows .NET 4 SchUseStrongCrypto 레지스트리 — TLS 1.2 를 기본으로 강제하는 스위치.

    없으면 Windows 10 구버전에서 TLS1.0 핸드쉐이크를 먼저 시도해 실패하는 사례가 있다.
    (bootstrap_python.ps1 과 같은 이유로 PowerShell 에서도 SecurityProtocol 을 손으로 올린다.)
    """
    if sys.platform != "win32":
        return Probe("TLS1.2 레지스트리", "-", "Windows 아님")
    try:
        import winreg
    except ImportError:
        return Probe("TLS1.2 레지스트리", "-", "winreg 없음(비정상 Python)")
    missing = []
    for root, path in (
            (winreg.HKEY_LOCAL_MACHINE,
             r"SOFTWARE\Microsoft\.NETFramework\v4.0.30319"),
            (winreg.HKEY_LOCAL_MACHINE,
             r"SOFTWARE\Wow6432Node\Microsoft\.NETFramework\v4.0.30319")):
        try:
            with winreg.OpenKey(root, path, 0, winreg.KEY_READ) as k:
                v, _ = winreg.QueryValueEx(k, "SchUseStrongCrypto")
                if int(v) != 1:
                    missing.append(path.rsplit("\\", 2)[-2] + "=미강제")
        except (OSError, ValueError):
            missing.append(path.rsplit("\\", 2)[-2] + "=없음")
    if not missing:
        return Probe("TLS1.2 레지스트리", "O", "SchUseStrongCrypto 강제")
    return Probe("TLS1.2 레지스트리", "!", "; ".join(missing))


def run_all() -> list[Probe]:
    """doctor 가 한번에 부르는 전체 진단. 순서는 사용자가 읽는 흐름대로."""
    return [
        pip_runs(),
        pip_reaches_pypi(),
        urllib_reaches_pypi(),
        urllib_reaches_github(),
        winget_runs(),
        winget_sources(),
        proxy_env(),
        strong_crypto_registry(),
    ]
