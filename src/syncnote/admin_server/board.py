"""잠김 안내판(notice.py)을 따로 띄우고, 지금 포트에 있는 것이 안내판인지 가려냄."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from ..logging_setup import get as get_logger
from . import notice

log = get_logger("admin_server.board")


def here(host: str, port: int) -> bool:
    """그 포트에서 답하는 것이 안내판인가. 관리 서버로 착각하면 본체가 '이미 실행 중' 이라며 뜨지 않음."""
    try:
        with socket.create_connection((host, port), timeout=2) as s:
            s.sendall(b"GET / HTTP/1.0\r\n\r\n")
            return notice.MARK in s.recv(300)
    except OSError:
        return False


class Board:
    def __init__(self, host: str, port: int, lock: Path, pair: Callable[[], tuple[str, str]], *, exe: str = "",
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> None:
        self.host, self.port, self.lock, self.pair, self.popen = host, port, lock, pair, popen
        self.exe = exe if exe and Path(exe).is_file() else sys.executable
        self.proc: subprocess.Popen | None = None

    def show(self, locked: dict | None) -> None:
        """잠겨 있고 아직 안 떠 있으면 띄움. 실패해도 잠금에는 영향이 없음(문이 닫힌 채 안내만 없음)."""
        if locked is None or (self.proc is not None and self.proc.poll() is None) or here(self.host, self.port):
            return
        reason, at = locked.get("reason"), locked.get("at")
        why = "person" if reason == "user_lock" else "unknown" if reason in ("unknown", "unreadable", None) else "auto"
        argv = [self.exe, "-I", "-S", str(Path(notice.__file__).resolve()), "--host", self.host, "--port", str(self.port),
                "--until", str(self.lock), "--why", why, "--since", str(at if isinstance(at, int) and 0 < at < 2 ** 40 else 0)]
        crt, key = self.pair()
        if crt and key:
            argv += ["--crt", crt, "--key", key]
        # 토큰이 환경 변수에 있을 수 있으므로 Windows 가 꼭 쓰는 것만 넘김
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TZ")}
        quiet = {"env": env, "cwd": tempfile.gettempdir(), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                 "stderr": subprocess.DEVNULL, "close_fds": True}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if sys.platform != "win32":
            quiet["start_new_session"] = True
        for more in (getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), 0):      # 본체가 끝나도 남게. 허락되지 않으면 그냥
            try:
                self.proc = self.popen(argv, creationflags=flags | more, **quiet)
                log.info("잠김 안내판을 띄웠습니다")
                return
            except OSError as exc:
                log.warning("잠김 안내판을 띄우지 못했습니다: %s", exc)

    def leave(self, *, sec: float = 10.0) -> None:
        """잠금이 풀린 뒤, 안내판이 포트를 돌려줄 때까지 기다림."""
        end = time.monotonic() + sec
        while here(self.host, self.port) and time.monotonic() < end:
            time.sleep(0.2)
