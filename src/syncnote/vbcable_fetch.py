"""VB-CABLE 가상 오디오 케이블 설치(Alfred 독립 채널용). setup.bat·alfred doctor 가 씁니다.

    python -m syncnote.vbcable_fetch

Alfred 뷰어의 소리를 '가짜 마이크'로 돌려 ffmpeg 가 읽게 하는 가상 오디오 드라이버입니다.
winget 에 없어서 VB-Audio 공식 zip 을 직접 받습니다(크기·SHA-256 을 확인하고, 다르면
쓰지 않습니다 — 받다 만 파일·임시 폴더는 지웁니다). ffmpeg·SoX 와 같은 '필수 라이브러리
자동 설치' 흐름의 하나입니다 — 운영자가 손으로 깔지 않아도 됩니다.

  0) 이미 'CABLE Output' 장치가 있으면 끝(ffmpeg 의 dshow 목록으로 확인)
  1) 공식 zip 다운로드 → 확인 → 압축 풀기 → VBCABLE_Setup_x64.exe -i -h (조용히 설치)
  2) 다시 장치 확인

드라이버 설치라 **관리자 권한**이 필요합니다(설치는 setup.bat 이 관리자로 부릅니다).
Windows 가 서명을 처음 한 번 확인하는 창이 뜰 수 있고, 가끔 재부팅 뒤에야 장치가 보입니다.
Windows 가 아니면 설치하지 않고 안내만 합니다.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .logging_setup import get as get_logger
from .sox_fetch import download as _verified_download

log = get_logger("vbcable")


@dataclass(frozen=True)
class Candidate:
    """검증된 다운로드 후보 하나(주소 + 크기 + SHA-256)."""

    label: str
    url: str
    sha256: str
    size: int


# VB-Audio 공식 CABLE 드라이버 팩. winget 에 없어 공식 서버에서 직접 받습니다.
# 정규화 폴백: 앞에서부터 받아 '크기·SHA-256 이 맞는 첫 후보' 를 씁니다. 하나가 실패(망·끊김·
# SHA 불일치·URL 이동)하면 다음 후보로 넘어가고, 모두 실패하면 아무것도 설치하지 않고 시스템을
# 그대로 둡니다(받다 만 파일·임시폴더는 지움). 검증 안 된 파일은 절대 설치하지 않습니다.
# 값은 2026-11-30 각 zip 을 직접 받아 확인한 것(설치는 안 함).
CANDIDATES: tuple[Candidate, ...] = (
    Candidate("Pack45", "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip",
              "b950e39f01af1d04ea623c8f6d8eb9b6ea5c477c637295fabf20631c85116bfb", 1_318_877),
    Candidate("Pack43", "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack43.zip",
              "66fd0a4d9f4896ff41632b7e3d53892c085c4561f53e8ae8d0f0bc10eedd1cdd", 1_139_147),
)
# 이전 이름 호환(테스트·외부 참조)
VBCABLE_URL = CANDIDATES[0].url
VBCABLE_SHA256 = CANDIDATES[0].sha256
VBCABLE_SIZE = CANDIDATES[0].size

SETUP_EXE = "VBCABLE_Setup_x64.exe"
DEVICE_HINT = "CABLE Output"            # 설치되면 dshow 녹음 장치 목록에 이 이름이 보임
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

WIN_HINT = ("VB-CABLE 자동 설치는 Windows 전용입니다. 수동: "
            "https://vb-audio.com/Cable/ 에서 받아 VBCABLE_Setup_x64.exe 실행.")


def _say(msg: str) -> None:
    print(msg, flush=True)


def _dshow_text(run: Callable = subprocess.run) -> str:
    """ffmpeg 의 dshow 장치 목록(표준에러로 나옵니다). ffmpeg 가 없으면 ''."""
    try:
        from .recorder.ffmpeg_util import find_ffmpeg
        ff = find_ffmpeg()
    except Exception:
        return ""
    try:
        proc = run([ff, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=30, creationflags=_NO_WINDOW)
    except Exception:
        return ""
    return (proc.stderr or "") + (proc.stdout or "")


def installed(*, run: Callable = subprocess.run, platform: str = sys.platform) -> bool:
    """'CABLE Output' 녹음 장치가 보이면 설치된 것."""
    if not platform.startswith("win"):
        return False
    return DEVICE_HINT.lower() in _dshow_text(run).lower()


def _extract_setup(zip_path: Path, into: Path) -> Path:
    """zip 을 풀고 VBCABLE_Setup_x64.exe 경로. 바깥을 가리키는 경로가 있으면 거부(zip-slip)."""
    into.mkdir(parents=True, exist_ok=True)
    base = into.resolve()
    with zipfile.ZipFile(zip_path) as z:
        for m in z.namelist():
            t = (base / m).resolve()
            if t != base and base not in t.parents:
                raise OSError(f"압축 안 경로가 바깥을 가리킴: {m}")
        z.extractall(base)
    hits = sorted(base.glob(f"**/{SETUP_EXE}"))
    if not hits:
        raise OSError(f"압축 안에 {SETUP_EXE} 가 없습니다")
    return hits[0]


def _is_admin() -> bool:
    if os.name != "nt":
        return os.geteuid() == 0 if hasattr(os, "geteuid") else True
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _fetch_verified(work: Path, candidates, download: Callable,
                    say: Callable[[str], None]) -> tuple[Path | None, list[str]]:
    """후보를 앞에서부터 받아 '검증에 성공한 첫 후보'의 setup exe 경로를 돌려줍니다.

    정규화 폴백/롤백: 한 후보가 실패(망·끊김·크기/SHA 불일치·압축 이상)하면 그 후보가 만든
    파일을 지우고(롤백) 다음 후보로 넘어갑니다. 전부 실패하면 (None, 사유들). 검증 안 된
    파일은 절대 넘기지 않습니다.
    """
    reasons: list[str] = []
    zip_path = work / "vbcable.zip"
    xdir = work / "x"
    for c in candidates:
        # 이전 후보의 흔적을 지우고 시작(정규화 — 깨끗한 상태에서 다음 시도)
        zip_path.unlink(missing_ok=True)
        shutil.rmtree(xdir, ignore_errors=True)
        try:
            say(f"VB-CABLE({c.label})를 VB-Audio 에서 받습니다...")
            download(zip_path, url=c.url, sha256=c.sha256, size=c.size)
            return _extract_setup(zip_path, xdir), reasons
        except Exception as exc:             # noqa: BLE001 — 이 후보만 실패, 다음으로
            reasons.append(f"{c.label}: {exc}")
            log.warning("VB-CABLE %s 실패 — 다음 후보로: %s", c.label, exc)
            zip_path.unlink(missing_ok=True)  # 받다 만 것 정리(롤백)
            shutil.rmtree(xdir, ignore_errors=True)
    return None, reasons


def install(*, run: Callable = subprocess.run, say: Callable[[str], None] = _say,
            platform: str = sys.platform, download: Callable = _verified_download,
            candidates=CANDIDATES) -> str:
    """없으면 받아서 조용히 설치. 예외를 던지지 않습니다(설치가 안 돼도 setup 을 안 막음).

    반환:
      'present'         이미 설치돼 있음
      'installed'       방금 설치해 'CABLE Output' 장치 생김
      'pending-reboot'  설치는 했지만 아직 장치가 안 보임(재부팅 뒤 보일 수 있음)
      'failed-download' 모든 다운로드 후보 실패 — 시스템은 그대로(아무것도 설치/변경 안 함)
      'failed-install'  검증된 파일로 설치를 돌렸으나 설치 프로그램이 실패
      'skip'            Windows 가 아님 / 관리자 아님
    """
    if not platform.startswith("win"):
        say(WIN_HINT)
        return "skip"
    if installed(run=run, platform=platform):
        say("VB-CABLE 가 이미 설치돼 있습니다('CABLE Output' 장치 있음).")
        return "present"
    if not _is_admin():
        say("VB-CABLE 설치에는 관리자 권한이 필요합니다 — setup.bat·doctor.bat 을 관리자로 실행하세요.")
        return "skip"
    work = Path(tempfile.mkdtemp(prefix="vbcable-"))
    try:
        setup, reasons = _fetch_verified(work, candidates, download, say)
        if setup is None:
            # 모든 후보 실패: 시스템을 전혀 건드리지 않았습니다(임시폴더만 아래 finally 에서 정리).
            say("VB-CABLE 자동 설치 실패 — 모든 다운로드 후보가 실패했습니다(시스템은 그대로):")
            for r in reasons:
                say("  - " + r)
            say("  " + WIN_HINT)
            return "failed-download"
        say("설치 중(조용히) — Windows 가 드라이버 설치를 한 번 물어볼 수 있습니다...")
        try:
            # -i 설치, -h 창 숨김. 드라이버라 관리자 + 서명 확인이 필요할 수 있습니다.
            run([str(setup), "-i", "-h"], timeout=180, creationflags=_NO_WINDOW)
        except Exception as exc:             # noqa: BLE001 — 설치 실행 실패도 setup 을 안 막음
            say(f"VB-CABLE 설치 프로그램 실행 실패: {exc}\n  {WIN_HINT}")
            return "failed-install"
        if installed(run=run, platform=platform):
            say("VB-CABLE 설치 완료('CABLE Output' 장치 생김).")
            return "installed"
        say("설치는 했지만 아직 'CABLE Output' 이 안 보입니다 — 재부팅 뒤에 보일 수 있습니다.")
        return "pending-reboot"
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m syncnote.vbcable_fetch",
                                description="VB-CABLE 가상 오디오 케이블 설치(Alfred 채널용)")
    p.add_argument("--check", action="store_true", help="설치 여부만 확인(설치 안 함)")
    args = p.parse_args(argv)
    if args.check:
        ok = installed()
        print("CABLE Output 있음" if ok else "CABLE Output 없음")
        return 0 if ok else 1
    install()                    # 반환값과 무관하게 0 — 설치 실패가 setup 을 막지 않음
    return 0


if __name__ == "__main__":
    sys.exit(main())
