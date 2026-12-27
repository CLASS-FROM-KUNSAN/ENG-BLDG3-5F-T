"""화면 실시간 중계. 녹화와 따로 돕니다.

녹화기(recorder/video.py)와 ffmpeg 도, 파일도, 잠금도 나눠 쓰지 않습니다. 그래서 녹화가 없어도, 녹화 중에도
같이 돌고, 여기서 난 오류가 녹화나 소리 중계를 멈추지 않습니다. 화면을 고르는 규칙만 녹화기 것을 빌립니다.

  - **보는 사람이 있을 때만** ffmpeg 를 띄우고, 마지막 사람이 나가면 LINGER 초 뒤에 끕니다.
  - Windows 에서는 우선순위를 낮춰 띄웁니다 — CPU 가 모자라면 중계가 끊기지, 녹화가 끊기지 않게.
  - 형식은 MJPEG(그림의 연속). 아이폰 Safari 를 포함해 브라우저가 플러그인 없이 바로 그립니다.
  - 느린 사람은 건너뛴 그림을 받지 않고 늘 가장 새 그림을 받습니다. 화면이 그대로면 보내지 않습니다.
  - 그래도 못 따라오는 사람은 작은 그림(SMALL)으로 옮깁니다. 그 사람만 옮기고, 잠시 뒤 다시 크게 보내 봅니다.
    작은 그림은 ffmpeg 를 하나 더 띄우므로 느린 사람이 있는 동안만 돕니다.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace

from ..logging_setup import get as get_logger

log = get_logger("stream.screen")

LINGER = 10.0                # 마지막 사람이 나간 뒤 이만큼 더 돌림(새로고침마다 다시 띄우지 않게)
KEEPALIVE = 2.0              # 화면이 그대로여도 이 간격으로는 다시 보냄(끊긴 접속을 알아채게)
STALL = 15.0                 # 첫 그림이든 다음 그림이든 이만큼 안 나오면 멈춘 것으로 보고 다시 띄움
SMALL = {"width": 640, "fps": 2, "quality": 10}
SLOW = 0.6                   # 그림 한 장을 보내는 데 이보다 걸리면(초) 느린 것으로 셈
SLOW_MAX = 3                 # 느린 그림이 이만큼 이어지면 작은 그림으로
TRY_BIG = (30.0, 600.0)      # 작은 그림에서 다시 크게 보내 볼 때까지(초). 또 느리면 두 배씩 늘림
MAX_FRAME = 16 * 1024 * 1024
SOI, EOI = b"\xff\xd8", b"\xff\xd9"


@dataclass
class ScreenSettings:
    enabled: bool = False
    fps: int = 5
    width: int = 1280
    quality: int = 6
    monitor: int = 0
    window_title: str = ""
    draw_mouse: bool = True
    max_viewers: int = 3


def command(s: ScreenSettings, *, exe: str | None = None, input_args: list[str] | None = None) -> list[str]:
    if input_args is None:
        from pathlib import Path

        from ..recorder.video import VideoRecorder

        # 늘 gdigrab: 녹화가 ddagrab 을 쓰고 있어도 겹치지 않고, 모니터를 좌표로 정확히 고름
        input_args = VideoRecorder(out_dir=Path(), backend="gdigrab", fps=s.fps, window_title=s.window_title,
                                   monitor=s.monitor, draw_mouse=s.draw_mouse)._input_args()
    if exe is None:
        from ..recorder.ffmpeg_util import find_ffmpeg
        exe = find_ffmpeg()
    # 원본보다 크게 늘리지 않음. 쉼표는 필터 문법과 겹쳐 \, 로 적음
    scale = [f"scale=min({int(s.width)}\\,iw):-2:flags=bilinear"] if s.width > 0 else []
    return [exe, "-hide_banner", "-loglevel", "error", "-nostdin", *input_args,
            "-an", "-vf", ",".join([*scale, "format=yuvj420p"]), "-r", str(s.fps),
            "-c:v", "mjpeg", "-q:v", str(s.quality), "-threads", "2", "-f", "image2pipe", "pipe:1"]


def split_frames(read: Callable[[], bytes]) -> Iterator[bytes]:
    """이어진 JPEG 들을 한 장씩. (JPEG 본문의 FF 는 FF00 으로 적히므로 FFD9 는 끝에만 나옵니다.)"""
    buf = b""
    while data := read():
        buf += data
        while True:
            start = buf.find(SOI)
            if start < 0:
                buf = buf[-1:]                       # 표시가 두 덩어리에 걸쳤을 수 있음
                break
            end = buf.find(EOI, start + 2)
            if end < 0:
                buf = buf[start:]
                if len(buf) > MAX_FRAME:
                    raise ValueError("그림 한 장이 너무 큽니다")
                break
            yield buf[start:end + 2]
            buf = buf[end + 2:]


@dataclass
class Screen:
    """보는 사람이 있는 동안만 화면을 잡아 가장 새 그림 한 장을 들고 있음."""

    settings: ScreenSettings
    build: Callable[[ScreenSettings], list[str]] = command
    linger: float = LINGER
    stall: float = STALL
    retry: tuple[float, float] = (2.0, 30.0)
    viewers: int = 0
    _resting: int = 0                 # viewers 가운데 작은 그림을 보고 있는 사람
    total_viewers: int = 0
    closed: bool = False
    error: str = ""
    _seq: int = 0
    _frame: bytes = b""
    _proc: subprocess.Popen | None = None
    _thread: threading.Thread | None = None
    _left_at: float = 0.0
    _small: Screen | None = None
    _cond: threading.Condition = field(default_factory=threading.Condition)

    # -- 보는 사람 ----------------------------------------------------------
    def watch(self) -> View | None:
        """한 사람 몫. 자리가 없으면 None."""
        return View(self) if self.join() else None

    def small(self) -> Screen:
        """느린 사람에게 보낼 작은 그림. 자리는 원래 화면에서 세므로 여기서는 세지 않음."""
        with self._cond:
            if self._small is None:
                s = self.settings
                self._small = replace(self, settings=replace(
                    s, width=min(s.width or SMALL["width"], SMALL["width"]), fps=min(s.fps, SMALL["fps"]),
                    quality=max(s.quality, SMALL["quality"]), max_viewers=0),
                    viewers=0, _resting=0, total_viewers=0, closed=self.closed, error="", _seq=0, _frame=b"", _proc=None, _thread=None,
                    _left_at=0.0, _small=None, _cond=threading.Condition())
            return self._small

    def join(self) -> bool:
        with self._cond:
            if self.closed or (self.settings.max_viewers > 0 and self.viewers >= self.settings.max_viewers):
                return False
            self.viewers += 1
            self.total_viewers += 1
            self._wake()
        return True

    def _wake(self) -> None:
        if self._thread is None and not self.closed:
            self._thread = threading.Thread(target=self._run, name="stream-screen", daemon=True)
            self._thread.start()

    def rest(self, on: bool) -> None:
        """자리는 그대로 두고, 이 크기의 그림이 필요 없어짐(on) · 다시 필요함."""
        with self._cond:
            self._resting += 1 if on else -1
            self._left_at = time.monotonic()
            if not on:
                self._wake()

    def leave(self) -> None:
        with self._cond:
            self.viewers -= 1
            self._left_at = time.monotonic()

    def next(self, seen: int, timeout: float = KEEPALIVE) -> tuple[int, bytes] | None:
        """seen 다음의 가장 새 그림. timeout 동안 새것이 없으면 지금 것을 다시, 끝났으면 None."""
        with self._cond:
            self._cond.wait_for(lambda: self.closed or self._seq != seen, timeout)
            return None if self.closed else (self._seq, self._frame)

    # -- 잡기 ---------------------------------------------------------------
    def _wanted(self) -> bool:
        return not self.closed and (self.viewers > self._resting or time.monotonic() - self._left_at < self.linger)

    def _run(self) -> None:
        wait = self.retry[0]
        while True:
            with self._cond:
                if not self._wanted():
                    self._thread, self._frame = None, b""    # 나간 뒤의 화면을 다음 사람에게 보이지 않게
                    self._seq += 1
                    return
            began = time.monotonic()
            why = self._capture()
            if time.monotonic() - began > 60:
                wait = self.retry[0]
            with self._cond:
                if not self._wanted():
                    continue
                if why != self.error:
                    log.warning("화면 중계가 끊겨 다시 시도합니다(녹화·소리에는 영향 없음): %s", why)
                self.error = why
                self._cond.wait_for(lambda: not self._wanted(), wait)
            wait = min(wait * 2, self.retry[1])

    def _capture(self) -> str:
        """ffmpeg 한 번. 끝난 이유."""
        try:
            flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                     | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if os.name == "nt" else 0
            proc = subprocess.Popen(self.build(self.settings), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, creationflags=flags)
        except Exception as exc:  # noqa: BLE001 — ffmpeg 없음, 모니터 번호 틀림 등
            return f"{type(exc).__name__}: {exc}"
        self._proc = proc
        alive = [time.monotonic()]
        done = threading.Event()

        def watch() -> None:
            """읽기가 막혀 있어도 아무도 안 보거나 멈췄으면 끔."""
            while not done.wait(0.5):
                if not self._wanted() or time.monotonic() - alive[0] > self.stall:
                    proc.kill()
                    return

        threading.Thread(target=watch, name="stream-screen-watch", daemon=True).start()
        why = "ffmpeg 종료"
        try:
            for frame in split_frames(lambda: proc.stdout.read1(65536)):
                alive[0] = time.monotonic()
                if frame == self._frame:
                    continue
                with self._cond:
                    self._frame, self.error = frame, ""
                    self._seq += 1
                    self._cond.notify_all()
            if time.monotonic() - alive[0] > self.stall:
                why = "그림이 나오지 않음"
        except (OSError, ValueError) as exc:
            why = str(exc)
        finally:
            done.set()
            proc.kill()
            proc.wait()
            proc.stdout.close()
            self._proc = None
        return why

    @property
    def running(self) -> bool:
        return self._proc is not None

    def close(self) -> None:
        with self._cond:
            self.closed = True
            self._cond.notify_all()
            t, small = self._thread, self._small
        if small is not None:
            small.close()
        if t is not None:
            t.join(timeout=5)


class View:
    """보는 사람 한 명. 회선에 맞춰 큰 그림과 작은 그림을 오감."""

    def __init__(self, big: Screen) -> None:
        self.big, self.now, self._was = big, big, None
        self._seen = self._slow = self._n = 0
        self._stuck = False
        self._wait, self._since = TRY_BIG[0], time.monotonic()

    def next(self, timeout: float) -> tuple[int, bytes] | None:
        """(번호, 그림). 번호는 크기를 바꿔도 겹치지 않음."""
        if self.now is not self.big and time.monotonic() - self._since > self._wait:
            self._move(self.big)
        elif self.now is not self.big and self.now.error:      # 작은 그림을 못 띄움. 느려도 큰 그림이 나음
            self._stuck = True
            self._move(self.big)
        got = self.now.next(self._seen, timeout)
        if got is None:
            return None
        if got[0] != self._seen:
            self._seen, self._n = got[0], self._n + 1
        return self._n, got[1]

    def took(self, sec: float) -> None:
        """그림 한 장을 보내는 데 걸린 시간."""
        self._slow = self._slow + 1 if sec > SLOW else 0
        if self.now is self.big and not self._stuck and self._slow >= SLOW_MAX:
            if time.monotonic() - self._since < TRY_BIG[0] and self._was is not None:
                self._wait = min(self._wait * 2, TRY_BIG[1])         # 크게 보내 봤더니 또 느림
            elif self._was is not None:
                self._wait = TRY_BIG[0]
            self._move(self.big.small())

    def _move(self, to: Screen) -> None:
        if to is self.big:
            self.big.rest(False)
            self.now.leave()
        elif to.join():
            self.big.rest(True)
        else:
            return
        self._was, self.now = self.now, to
        self._seen = self._slow = 0
        self._since = time.monotonic()

    def close(self) -> None:
        if self.now is not self.big:
            self.now.leave()
            self.big.rest(False)
        self.big.leave()
