"""Alfred 를 지금 켜도 되는지. PC 가 수업을 직접 녹화하면 Alfred 는 쉬고, 안 하고 있으면 대신 녹화.

녹화 PC 가 GitHub 저장소 변수 다섯 개에 알리고(1분마다 살핌), PC 의 Alfred 와 GitHub 의 Alfred 가 같은 판단을 함:

  ALFRED_TIMETABLE     수업 요일·시각과 쉬는 날. 바뀌면 올림. 과목명·교수·강의실은 넣지 않음(공개 저장소의 실행 기록에 나올 수 있음)
  ALFRED_PRE_MINUTES   수업 몇 분 전부터 녹화하는지(config.toml 의 recording.pre_roll_minutes). 1분마다
  ALFRED_CLASS_START   {"class": 수업 시작, "at": 녹화를 시작한 때, "seen": 마지막으로 녹화 중임을 본 때}. 녹화 중에는 1분마다
  ALFRED_CLASS_END     {"class": 수업 시작, "at": 녹화가 끝난 때}

  ALFRED_PC_ALIVE      {"at": 마지막으로 살아 있던 때(1분마다), "alfred": PC 의 Alfred 가 on(녹화 중) · rest(포기) · ""}

  아래의 '수업 시작'은 이 여유 시간만큼 당긴 시각. 10분이면 09:50 에 시작한 것으로 보고 판단함.

  수업 시간이 아님                                → 상관 안 함(상시 녹화 가능)
  이 수업의 시작이 올라왔고 4분 안에 살아 있었음      → pc   (Alfred 금지)
  끝난 지 2분이 안 됨(강의 녹화가 곧 다시 시작할 수 있음) → pc
  수업이 시작된 지 2분이 안 됨                       → wait (Alfred 금지, PC 를 기다림)
  그 밖                                          → go   (PC 가 안 하고 있음 → Alfred 가 녹화)

"seen" 이 있어야 녹화 중에 PC 가 꺼진 것을 알 수 있음. 시작만 적으면 꺼진 뒤에도 '녹화 중'으로 보임.
시각은 모두 한국 시간(워크플로는 TZ=Asia/Seoul).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from ..logging_setup import get as get_logger
from ..recorder import schedule as sched

log = get_logger("alfred.gate")

TIMETABLE, START, END = "ALFRED_TIMETABLE", "ALFRED_CLASS_START", "ALFRED_CLASS_END"
ALIVE_VAR = "ALFRED_PC_ALIVE"
PRE_VAR, PRE_DEFAULT = "ALFRED_PRE_MINUTES", 10.0
GRACE = timedelta(minutes=2)
ALIVE = timedelta(minutes=4)            # 1분마다 올리는 것이 두세 번 늦어도 넘김


def _when(d: dict, k: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(d.get(k) or ""))
    except ValueError:
        return None


def decide(begin: datetime, now: datetime, start: dict, end: dict) -> str:
    """begin 에 시작한 수업에서 지금 Alfred 는: pc(금지) · wait(기다림) · go(녹화)."""
    key = begin.isoformat()
    if start.get("class") == key:
        at, seen, done = _when(start, "at"), _when(start, "seen"), _when(end, "at") if end.get("class") == key else None
        if done and at and done >= at:
            if now - done < GRACE:
                return "pc"
        elif seen and now - seen < ALIVE:
            return "pc"
    return "wait" if now - begin < GRACE else "go"


# -- 시간표 ------------------------------------------------------------------
def pack(slots, off: set[date], post: float, policy: str) -> str:
    """시간표 변수의 값. 요일과 시각만."""
    return json.dumps({"slots": sorted([s.day, s.start, s.end] for s in slots), "off": sorted(d.isoformat() for d in off),
                       "post": post, "overlap": policy}, separators=(",", ":"))


def minutes(text) -> float:
    """여유 시간 변수의 값. 비었거나 이상하면 기본값."""
    try:
        v = float(str(text).strip())
    except ValueError:
        return PRE_DEFAULT
    return v if 0 <= v <= 720 else PRE_DEFAULT


def unpack(text: str, pre="") -> tuple:
    """→ (수업들, 쉬는 날, pre, post, policy). 비었거나 깨졌으면 수업 없음."""
    try:
        d = json.loads(text or "{}")
        slots = sched.parse([{"name": "수업", "day": a, "start": b, "end": c} for a, b, c in d.get("slots", [])])
        return slots, sched.holidays(d.get("off", [])), minutes(pre if str(pre).strip() else d.get("pre", "")), float(d.get("post", 0)), str(d.get("overlap") or sched.DEFAULT_POLICY)
    except (ValueError, TypeError, AttributeError):
        log.error("시간표 변수를 읽지 못했습니다. 수업이 없는 것으로 봅니다.")
        return [], set(), 0.0, 0.0, sched.DEFAULT_POLICY


def class_time(w) -> datetime:
    """녹화 창(sched.Occurrence)의 진짜 수업 시작. 사람에게 보여 줄 때."""
    return min((c[1] for c in w.classes), default=w.start)


def current(slots, off, pre, post, policy, now: datetime) -> datetime | None:
    """지금 수업 시간이면 그 시작."""
    w = sched.next_window(slots, now=now, pre_roll_min=pre, post_roll_min=post, skip_days=off, policy=policy) if slots else None
    return w.start if w and w.start <= now else None


# -- 녹화 PC: 지금 무엇을 녹화하는지 적음 ------------------------------------------
class Tracker:
    """강의 녹화 잠금(recording.lock)을 보고 이 수업의 시작·끝을 적음. 파일에도 남겨 다시 켜져도 이어짐."""

    def __init__(self, path: Path):
        self.path, self.start, self.end = Path(path), {}, {}
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self.start, self.end = dict(d["start"]), dict(d["end"])
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def tick(self, begin: datetime | None, lock: str, now: datetime) -> None:
        """lock: live(녹화 중) · dead(녹화하다 꺼짐) · none."""
        now_s, was = now.isoformat(timespec="seconds"), (dict(self.start), dict(self.end))
        open_ = bool(self.start) and self.end.get("at", "") < self.start.get("at", "")
        if lock == "live" and begin:
            key = begin.isoformat()
            if open_ and self.start.get("class") == key:
                self.start["seen"] = now_s
            else:
                self.start = {"class": key, "at": now_s, "seen": now_s}
        elif lock == "none" and open_:                  # 정상으로 끝남. dead 면 그대로 두어 seen 이 낡게 함
            self.end = {"class": self.start["class"], "at": now_s}
        if (self.start, self.end) != was:
            tmp = self.path.with_suffix(".tmp")
            try:
                tmp.write_text(json.dumps({"start": self.start, "end": self.end}), encoding="utf-8")
                tmp.replace(self.path)
            except OSError as exc:
                log.debug("수업 기록을 적지 못함: %s", exc)


def lock_state(path: Path) -> str:
    from ..recorder import lock as rec_lock
    info = rec_lock.read(path)
    return "none" if info is None else "dead" if rec_lock._stale(info) else "live"


# -- GitHub 변수 --------------------------------------------------------------
class Variables:
    """저장소 변수 읽기·쓰기. 토큰에 Variables 권한이 있어야 함(클래식 토큰은 repo)."""

    API = "https://api.github.com"

    def __init__(self, repo: str, token: str, *, http=None):
        import requests
        self.repo, self.http = repo, http or requests.Session()
        self.http.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
        self.sent: dict[str, str] = {}
        self._told = ""

    def _url(self, name: str = "") -> str:
        return f"{self.API}/repos/{self.repo}/actions/variables" + (f"/{name}" if name else "")

    def put(self, name: str, value: str, *, always: bool = False) -> bool:
        """바뀐 것만 올림. always 면 같아도 다시(GitHub 에서 손으로 고친 값을 되돌림)."""
        if self.sent.get(name) == value and not always:
            return True
        try:
            r = self.http.patch(self._url(name), json={"name": name, "value": value}, timeout=15)
            if r.status_code == 404:                    # 아직 없음(권한이 없어도 404 일 수 있음 → 만들기에서 드러남)
                r = self.http.post(self._url(), json={"name": name, "value": value}, timeout=15)
            why = "" if r.status_code in (201, 204) else f"응답 {r.status_code}"
            if r.status_code in (401, 403, 404):
                why += ". GitHub 토큰에 이 저장소의 Variables 쓰기 권한이 필요합니다"
        except Exception as exc:  # noqa: BLE001 — 인터넷이 끊겨도 녹화는 계속
            why = type(exc).__name__
        if why:
            if why != self._told:                       # 1분마다 같은 말을 되풀이하지 않게
                log.error("GitHub 변수 %s 를 올리지 못했습니다: %s", name, why)
            self._told = why
            return False
        self._told, self.sent[name] = "", value
        return True

    def get(self, name: str) -> str | None:
        """값. 아직 없는 변수는 ''. 못 읽으면 None."""
        try:
            r = self.http.get(self._url(name), timeout=15)
        except Exception:  # noqa: BLE001
            return None
        return str(r.json().get("value", "")) if r.status_code == 200 else "" if r.status_code == 404 else None

    def readable(self) -> bool:
        """토큰이 이 저장소의 변수를 읽을 수 있는가(권한이 없으면 변수 하나하나는 '없음' 으로만 보임)."""
        try:
            return self.http.get(self._url(), timeout=15).status_code == 200
        except Exception:  # noqa: BLE001
            return False


def _obj(text: str | None) -> dict:
    try:
        d = json.loads(text or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def reader(repo: str, env=os.environ, *, http=None) -> Callable[[], tuple[tuple, dict, dict]]:
    """(GitHub 에서) 부를 때마다 (시간표, 시작, 끝). 토큰이 있으면 새로 읽고, 없으면 실행을 시작할 때의 값."""
    seen = {n: env.get(n, "") for n in (TIMETABLE, PRE_VAR, START, END, ALIVE_VAR)}
    token = env.get("ALFRED_VARS_TOKEN", "")
    v = Variables(repo, token, http=http) if token else None
    if v and not v.readable():
        v = None

    def read():
        read.ok = True
        if v:
            for n in seen:
                got = v.get(n)
                read.ok = read.ok and got is not None
                seen[n] = seen[n] if got is None else got
        read.pc = _obj(seen[ALIVE_VAR])
        return unpack(seen[TIMETABLE], seen[PRE_VAR]), _obj(seen[START]), _obj(seen[END])
    read.fresh, read.ok, read.pc = v is not None, True, {}
    return read
