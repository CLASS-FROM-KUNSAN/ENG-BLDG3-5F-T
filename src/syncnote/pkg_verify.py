"""requirements.txt 의 핵심 패키지를 실제로 import 해 '반쪽 설치' 를 잡는다.

배경(docs/RESILIENCE.md): pip 가 'Requirement already satisfied' 로 응답해도 실제 패키지
디렉터리가 사라져 있을 수 있다(dist-info 만 남은 케이스; 수동 삭제·Windows 업데이트 손상
등). 이 모듈은 설치 후 **실제로 import 가 되는지** 로 검증하고, 실패하면 pip --force-reinstall
로 그 패키지만 다시 깐다.

CLI:
  python -m syncnote.pkg_verify          # 그냥 상태만 (rc 0 전부 OK, rc 1 실패 있음)
  python -m syncnote.pkg_verify --heal   # 실패한 것만 force-reinstall 로 재설치, 재검증

ASCII 콘솔 안전(cp949). `doctor` 의 "파이썬 패키지" 섹션과 같은 사용자 눈높이.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

# requirements.txt 의 핵심 — 하나라도 못 import 하면 녹음·업로드 중 어느 한 길이 깨짐.
# (playwright/faster_whisper/PySide6 는 핵심이 아니고 용량 크므로 제외 — 그쪽은 선택 기능.)
CRITICAL: tuple[tuple[str, str], ...] = (
    # (import 이름, pip 패키지명)
    ("requests",     "requests"),
    ("keyring",      "keyring"),
    ("numpy",        "numpy"),
    ("soundcard",    "soundcard"),
    ("psutil",       "psutil"),
    ("cryptography", "cryptography"),
    ("imageio_ffmpeg", "imageio-ffmpeg"),     # ffmpeg 자동 제공 (핫패스 자가복구의 1순위)
)


@dataclass
class Failure:
    import_name: str
    pip_name: str
    reason: str                               # ImportError/ModuleNotFoundError/기타


def verify(critical: tuple[tuple[str, str], ...] = CRITICAL,
           import_fn: Callable = __import__) -> list[Failure]:
    """돌아가는 Python 안에서 각 패키지를 import 해 본다. 실패 목록만 돌려줌(비어 있으면 성공)."""
    failures: list[Failure] = []
    for mod, pkg in critical:
        try:
            import_fn(mod)
        except ImportError as exc:
            failures.append(Failure(mod, pkg, f"ImportError: {exc}"))
        except Exception as exc:              # noqa: BLE001 — 다른 로드 오류도 '반쪽'
            failures.append(Failure(mod, pkg, f"{type(exc).__name__}: {exc}"))
    return failures


def heal(failures: list[Failure], *, run: Callable = subprocess.run,
         py: str = sys.executable, timeout: float = 900) -> list[Failure]:
    """실패한 패키지만 pip --force-reinstall 로 다시 깐다. 그래도 import 못 하는 것만 반환."""
    if not failures:
        return []
    pkgs = sorted({f.pip_name for f in failures})
    print(f"[pkg-verify] force-reinstall: {', '.join(pkgs)}", flush=True)
    try:
        run([py, "-m", "pip", "install", "--disable-pip-version-check",
             "--force-reinstall", "--no-deps", *pkgs], timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[pkg-verify] pip 실행 실패: {exc}", flush=True)
        return failures
    # 재검증 — 캐시된 '사라진 모듈' 기억을 비운 뒤 다시.
    for f in failures:
        sys.modules.pop(f.import_name, None)
    return verify()


def _print_failures(failures: list[Failure]) -> None:
    for f in failures:
        print(f"  [X] {f.import_name:<16} ({f.pip_name}) -> {f.reason}", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="핵심 pip 패키지 import 검증 + 선택적 force-reinstall")
    ap.add_argument("--heal", action="store_true",
                    help="실패한 패키지만 --force-reinstall 로 재설치 후 다시 검증")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    failures = verify()
    if not failures:
        print("[pkg-verify] 핵심 패키지 전부 OK", flush=True)
        return 0
    print(f"[pkg-verify] {len(failures)}개 반쪽 설치/손상 패키지 발견:", flush=True)
    _print_failures(failures)
    if not args.heal:
        return 1
    still = heal(failures)
    if not still:
        print("[pkg-verify] --force-reinstall 후 전부 OK", flush=True)
        return 0
    print(f"[pkg-verify] 재설치 후에도 {len(still)}개 실패:", flush=True)
    _print_failures(still)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
