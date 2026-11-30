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
from pathlib import Path

from .sox_fetch import download as _verified_download

# VB-Audio 공식 CABLE 드라이버 팩. 2026-11-30 직접 받아 확인한 값(설치는 안 함):
#   https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip
VBCABLE_URL = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip"
VBCABLE_SHA256 = "b950e39f01af1d04ea623c8f6d8eb9b6ea5c477c637295fabf20631c85116bfb"
VBCABLE_SIZE = 1_318_877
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


def install(*, run: Callable = subprocess.run, say: Callable[[str], None] = _say,
            platform: str = sys.platform, download: Callable = _verified_download) -> str:
    """없으면 받아서 조용히 설치. 반환: 'present' | 'installed' | 'skip' | 'pending-reboot'.

    예외를 던지지 않습니다(설치가 안 돼도 다른 설정 과정을 막지 않도록) — 실패는 안내로.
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
        say("VB-CABLE(가상 오디오 케이블)를 VB-Audio 에서 받습니다(약 1.3MB)...")
        zip_path = work / "vbcable.zip"
        download(zip_path, url=VBCABLE_URL, sha256=VBCABLE_SHA256, size=VBCABLE_SIZE)
        setup = _extract_setup(zip_path, work / "x")
        say("설치 중(조용히) — Windows 가 드라이버 설치를 한 번 물어볼 수 있습니다...")
        # -i 설치, -h 창 숨김. 드라이버라 관리자 + 서명 확인이 필요할 수 있습니다.
        run([str(setup), "-i", "-h"], timeout=180, creationflags=_NO_WINDOW)
        if installed(run=run, platform=platform):
            say("VB-CABLE 설치 완료('CABLE Output' 장치 생김).")
            return "installed"
        say("설치는 했지만 아직 'CABLE Output' 이 안 보입니다 — 재부팅 뒤에 보일 수 있습니다.")
        return "pending-reboot"
    except Exception as exc:                 # noqa: BLE001 — 설치 실패가 setup 전체를 막지 않게
        say(f"VB-CABLE 설치를 끝내지 못했습니다: {exc}\n  {WIN_HINT}")
        return "skip"
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m syncnote.vbcable_fetch",
                                description="VB-CABLE 가상 오디오 케이블 설치(Alfred 채널용)")
    p.add_argument("--check", action="store_true", help="설치 여부만 확인(설치 안 함)")
    args = p.parse_args(argv)
    if args.check:
        print("CABLE Output 있음" if installed() else "CABLE Output 없음")
        return 0 if installed() else 1
    out = install()
    return 0 if out in ("present", "installed") else 0  # 설치 실패도 setup 을 막지 않음


if __name__ == "__main__":
    sys.exit(main())
