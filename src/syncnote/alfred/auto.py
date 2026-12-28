"""서버 PC 가 스스로 녹화를 시작(`alfred auto`). 작업 스케줄러의 AlfredAuto 가 로그온 때 띄움.

  수업 시간   PC 가 그 수업을 강의 녹화로 찍고 있으면 Alfred 는 쉼. 시작하지 않았거나 끊겼으면 Alfred 가 대신 녹화(gate.py)
  상시 시간   [alfred] auto_hours = "09:00-21:00" 이면 수업이 아닌 그 시간에도. 수업이 시작되면 멈춤
  방법 1      이 PC 에서 창 없이 녹화(tap.py). 끊기면 간격을 두고 다시
  방법 2      auto_github = true 이고 수업 중 PC 의 Alfred 도 두 번 이어 실패하면 GitHub 의 감시(watch.py)를 깨우고,
              그 수업이 끝날 때까지 PC 의 Alfred 는 쉼

그동안 1분마다 시간표와 수업 녹화의 시작·끝을 GitHub 변수에 알림(Reporter).

**한 번에 하나만** 카메라를 봄: 무료 계정은 동시 시청이 1명이고 셋이 같은 로그인 세션을 써서, 겹치면 서로 끊음.
PC 가 꺼져 있으면 두 방법 다 시작할 수 없음.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..logging_setup import get as get_logger
from ..recorder import schedule as sched
from . import gate

log = get_logger("alfred.auto")

LONG_MIN = 180                              # 상시 녹화는 이만큼마다 화면을 새로 엶(브라우저를 하루 종일 쓰지 않게)
WAITS = (30, 60, 120, 300, 600)             # 실패한 뒤 다시 하기까지(초)
HAND_OVER_AFTER = 2                         # 수업 중 이만큼 이어 실패하면 GitHub 로
SELF_EXIT_SEC = 8 * 3600                    # 작업 스케줄러의 12시간 제한에 수업 중 끊기지 않게, 이 뒤에 수업이 없을 때 스스로 끝냄
NO_RETRY_ELSEWHERE = (3, 4)                 # 다른 카메라 · 세션 문제: 같은 세션을 쓰는 GitHub 에서도 똑같이 안 됨


@dataclass(frozen=True)
class Plan:
    kind: str                               # class | always
    end: datetime
    key: str = ""


def hours(text: str) -> tuple[int, int] | None:
    """'09:00-21:00' → (540, 1260). 비었으면 None, 틀리면 ValueError."""
    text = str(text or "").strip()
    if not text:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*[-~]\s*(\d{1,2}):(\d{2})", text)
    a, b = (int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])) if m else (0, 0)
    if not m or not 0 <= a < b <= 24 * 60 or int(m[2]) > 59 or int(m[4]) > 59:
        raise ValueError(f'alfred.auto_hours 는 "09:00-21:00" 꼴이어야 합니다: {text!r}')
    return a, b


def plan(slots, off: set[date], span: tuple[int, int] | None, now: datetime, *, pre: float = 0, post: float = 0,
         policy: str = sched.DEFAULT_POLICY, start: dict | None = None, end: dict | None = None,
         anyday: bool = False) -> tuple[Plan | None, datetime]:
    """(지금 녹화할 것, 다음에 볼 시각). start·end 는 PC 가 알린 이 수업의 녹화 시작·끝."""
    nxt = sched.next_window(slots, now=now, pre_roll_min=pre, post_roll_min=post, skip_days=off, policy=policy) if slots else None
    if nxt and nxt.start <= now:
        if gate.decide(nxt.start, now, start or {}, end or {}) != "go":
            return None, now + timedelta(seconds=20)
        return Plan("class", nxt.end, nxt.start.isoformat()), nxt.end
    soon = nxt.start if nxt else now + timedelta(days=1)
    if span and (anyday or now.date() not in off):
        day = datetime.combine(now.date(), datetime.min.time())
        a, b = day + timedelta(minutes=span[0]), day + timedelta(minutes=span[1])
        if a <= now < b:
            until = min(b, soon, now + timedelta(minutes=LONG_MIN))        # 수업이 시작되면 멈춤
            if until - now > timedelta(seconds=20):
                return Plan("always", until), until
        elif now < a:
            soon = min(soon, a)
    return None, soon


def dispatch(repo: str) -> bool:
    """GitHub 의 감시 워크플로를 깨움(이미 지키고 있으면 스스로 물러남). 됐으면 True."""
    from .. import secrets
    env, tok = dict(os.environ), secrets.get("github", required=False)
    if tok:
        env["GH_TOKEN"] = tok
    try:
        cp = subprocess.run(["gh", "workflow", "run", "alfred-class-watch.yml", "--repo", repo], capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=60, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        log.error("GitHub 녹화를 시작시키지 못했습니다: %s", exc)
        return False
    if cp.returncode:
        log.error("GitHub 녹화를 시작시키지 못했습니다: %s", (cp.stderr or "").strip()[:200])
    return cp.returncode == 0


def loop(load: Callable, record: Callable[[float, Plan], int], hand_over: Callable[[], bool], *, once: bool = False,
         clock: Callable[[], datetime] = datetime.now, sleep: Callable[[float], None] = time.sleep,
         status: Callable[[str], None] = lambda _s: None) -> int:
    """load() → (켜짐, 수업들, 쉬는 날, 상시 시간, pre, post, policy, GitHub 사용, 시작, 끝). 매번 다시 읽어 시간표를 고치면 바로 반영."""
    began, fails, tried, rest = clock(), 0, set(), None
    while True:
        on, slots, off, span, pre, post, policy, github, start, end = load()
        if rest and clock() >= rest:
            rest = None
            status("")
        now = clock()
        if not on:
            log.info("Alfred 자동 녹화가 꺼져 있습니다.")
            return 0
        p, again = plan(slots, off, span, now, pre=pre, post=post, policy=policy, start=start, end=end)
        if (now - began).total_seconds() > SELF_EXIT_SEC and not (p and p.kind == "class"):
            return 0                                        # 작업 스케줄러가 1분 안에 다시 띄움
        if rest and now < rest:                             # GitHub 가 이 수업을 맡는 중
            sleep(min(30.0, (rest - now).total_seconds()))
            continue
        if p is None:
            fails = 0
            if once:
                return 0
            sleep(max(1.0, min(30.0, (again - now).total_seconds())))
            continue
        left = (p.end - now).total_seconds()
        if left < 20:
            sleep(max(1.0, left))
            continue
        code = record(left / 60, p)
        if once:
            return code
        if code == 0:
            fails = 0
            continue
        fails += 1
        now = clock()
        left = (p.end - now).total_seconds()
        if (github and p.kind == "class" and fails >= HAND_OVER_AFTER and code not in NO_RETRY_ELSEWHERE
                and p.key not in tried and left > 300):
            tried.add(p.key)
            if hand_over():
                log.warning("이 PC 에서 녹화가 안 돼 남은 수업을 GitHub 에 맡겼습니다.")
                rest, fails = p.end, 0
                status("rest")
                continue
        sleep(max(1.0, min(WAITS[min(fails, len(WAITS)) - 1], left)))


def cloud(read: Callable, record: Callable[[float, Plan], int], minutes: float, *, clock: Callable[[], datetime] = datetime.now,
          sleep: Callable[[float], None] = time.sleep, say: Callable[[str], None] = print) -> int:
    """(GitHub) minutes 동안, 허락될 때만 녹화. PC 가 수업을 녹화하는 동안은 기다리고, 안 하면 바로 시작."""
    stop, last, got, told = clock() + timedelta(minutes=minutes), 0, False, False
    while (left := (stop - clock()).total_seconds()) > 20:
        now, ((slots, off, pre, post, policy), start, end) = clock(), read()
        p, again = plan(slots, off, (0, 24 * 60), now, pre=pre, post=post, policy=policy, start=start, end=end, anyday=True)
        if p is None:
            if not told:
                say("[alfred] 수업 시간입니다. PC 가 녹화 중이거나 곧 시작할 수 있어 기다립니다.")
                told = True
            if not getattr(read, "fresh", True):            # 새로 읽을 수 없으면 수업이 끝날 때까지 알 방법이 없음
                begin = gate.current(slots, off, pre, post, policy, now)
                if begin and gate.decide(begin, now, start, end) == "pc":
                    return last if last and not got else 0
            sleep(max(1.0, min(30.0, left, (again - now).total_seconds())))
            continue
        told, room = False, min(left, (p.end - now).total_seconds())
        if room < 20:
            sleep(max(1.0, room))
            continue
        last = record(room / 60, p)
        got = got or last == 0
        if last in NO_RETRY_ELSEWHERE:
            return last
        if last:
            sleep(max(1.0, min(60.0, (stop - clock()).total_seconds())))
    return 0 if got else last


ARM = timedelta(minutes=50)                 # 녹화 시작(수업 10분 전) 50분 전 = 수업 1시간 전에 GitHub 의 감시를 깨움
ARM_AGAIN = timedelta(minutes=5)            # 깨우지 못했으면 이만큼 뒤 다시


class Reporter(threading.Thread):
    """1분마다: 강의 녹화가 도는지 보고 수업의 시작·끝을 적고, 바뀐 것을 GitHub 변수로. 수업 1시간 전에는 GitHub 의 감시를 깨움."""

    def __init__(self, settings: Callable, lock_path, tracker: gate.Tracker, variables: gate.Variables | None, every: float = 60,
                 wake: Callable[[], bool] | None = None):
        super().__init__(daemon=True, name="alfred-report")
        self.settings, self.lock_path, self.tracker, self.variables, self.every = settings, lock_path, tracker, variables, every
        self.alfred, self._wake = "", threading.Event()
        self.arm, self._armed, self._tried = wake, "", None

    def status(self, what: str) -> None:
        """PC 의 Alfred 상태가 바뀜 → 기다리지 않고 바로 알림(GitHub 와 겹치지 않게)."""
        if what != self.alfred:
            self.alfred = what
            self._wake.set()

    def once(self, now: datetime | None = None) -> None:
        now = now or datetime.now()
        slots, off, pre, post, policy = self.settings()
        begin = gate.current(slots, off, pre, post, policy, now)
        self.tracker.tick(begin, gate.lock_state(self.lock_path), now)
        if self.variables:
            self.variables.put(gate.ALIVE_VAR, json.dumps({"at": now.isoformat(timespec="seconds"), "alfred": self.alfred}, separators=(",", ":")))
            self.variables.put(gate.PRE_VAR, f"{pre:g}", always=True)
            self.variables.put(gate.TIMETABLE, gate.pack(slots, off, post, policy))
            for name, d in ((gate.START, self.tracker.start), (gate.END, self.tracker.end)):
                if d:
                    self.variables.put(name, json.dumps(d, separators=(",", ":")))

        self._arm(slots, off, pre, post, policy, now)

    def _arm(self, slots, off, pre, post, policy, now: datetime) -> None:
        """수업마다 한 번. GitHub 의 예약은 몇 시간씩 늦어서, PC 가 살아 있을 때 미리 깨워 둠."""
        w = sched.next_window(slots, now=now, pre_roll_min=pre, post_roll_min=post, skip_days=off, policy=policy) if slots and self.arm else None
        if w is None or w.start - now > ARM or self._armed == w.start.isoformat():
            return
        if self._tried and now - self._tried < ARM_AGAIN:
            return
        self._tried = now
        if self.arm():
            self._armed, self._tried = w.start.isoformat(), None
            log.info("GitHub 의 감시를 깨웠습니다(%s 수업).", f"{gate.class_time(w):%H:%M}")

    def run(self) -> None:
        while True:
            try:
                self.once()
            except Exception:  # noqa: BLE001 — 알리기가 실패해도 녹화는 계속
                log.exception("수업 상태를 알리지 못했습니다")
            self._wake.wait(self.every)
            self._wake.clear()
