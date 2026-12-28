"""GitHub 에서 녹화 PC 를 지켜봄(.github/workflows/alfred-class-watch.yml). PC 가 꺼져 있어도 돎.

  깨우기          : **녹화 PC 가** 수업 1시간 전에 이 워크플로를 실행시켜 둠(auto.Reporter). 그 뒤 PC 가 꺼져도 GitHub 가 지킴.
                    GitHub 의 예약은 믿을 수 없음: 이 저장소 실측(2026-12)으로 "5분마다" 가 하루 4번쯤만 돌고 2.8~17.6시간 늦음
  미리 보기(check) : 깨우거나 예약이 돌 때 잠깐. 1시간 5분 안에 수업이 있는데 PC 신호가 없으면 이슈로 알림. 곧 수업이 있거나, PC 가 꺼져 있고
                    오늘 남은 수업이 있으면(다음 기회가 없을 수 있음) 지키기로 넘김
  (수업 시작 = 여유 시간 ALFRED_PRE_MINUTES 만큼 당긴 시각. 10분이면 10:00 수업은 09:50)
  지키기(guard)    : 수업이 시작되고 2분 뒤부터 **끝날 때까지** 20초마다 PC 가 녹화 중인지 봄.
                    안 하고 있으면 대신 녹화하고, PC 가 시작하면 멈추고 다시 지켜봄. 이어지는 수업도 계속하고,
                    PC 가 꺼져 있으면 오늘 마지막 수업까지 남음(시간이 다 되면 다음 실행에 넘김)

**PC 가 먼저:** PC 의 Alfred 도 같은 때에 대신 녹화하려 함. 무료 계정은 한 번에 한 명만 볼 수 있어 둘이 겹치면 서로 끊음.
그래서 PC 가 살아 있으면 PC 의 Alfred 에게 6분을 주고, PC 의 Alfred 가 녹화 중이면 맡겨 둠. PC 가 포기했다고 알리면(rest) 바로 이어받음.

PC 의 상태를 새로 읽을 수 없으면(토큰 없음·권한 없음) 녹화하지 않고 실패로 끝남 — 모르는 채로 켜면 PC 와 겹침.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..recorder import schedule as sched
from . import gate

CODE = "ALFRED-PC-SILENT"
TITLE = f"[Alfred 감시] {CODE} — 녹화 PC 확인 필요"
AHEAD = timedelta(minutes=65)
STAY = timedelta(minutes=55)
PC_FIRST = timedelta(minutes=6)
BLIND = timedelta(minutes=10)               # GitHub 를 이만큼까지 못 읽어도 마지막에 본 대로
MAX_MIN = 320


def _next(tt: tuple, now: datetime):
    slots, off, pre, post, policy = tt
    return sched.next_window(slots, now=now, pre_roll_min=pre, post_roll_min=post, skip_days=off, policy=policy) if slots else None


def alive(pc: dict, now: datetime) -> bool:
    at = gate._when(pc, "at")
    return bool(at) and now - at < gate.ALIVE + timedelta(minutes=2)        # 작업이 다시 뜨는 사이(1분쯤)를 넘김


def _worth_waiting(w, pc: dict, now: datetime) -> bool:
    """이 수업까지 켜진 채로 기다릴지. PC 가 살아 있으면 다음 수업 전에 PC 가 다시 깨워 줌."""
    return w.start - now <= STAY or (w.start.date() == now.date() and not alive(pc, now))


# -- 미리 보기 ----------------------------------------------------------------
def check(tt: tuple, pc: dict, now: datetime) -> tuple[bool, str]:
    """(지키기로 넘길지, 알릴 말)."""
    w = _next(tt, now)
    if w is None:
        return False, ""
    say = ""
    if not alive(pc, now) and w.start - now <= AHEAD:
        real = gate.class_time(w)
        when = f"{real:%m-%d %H:%M}"
        at = gate._when(pc, "at")
        seen = f"마지막 신호는 {at:%m-%d %H:%M} 입니다." if at else "신호가 온 적이 없습니다."
        say = (f"{when} 수업이 {'진행 중인데' if real <= now else '곧 시작하는데'} 녹화 PC 의 신호가 없습니다. {seen}\n\n"
               "- PC 가 켜져 있고 로그온돼 있는지, 인터넷이 되는지 보세요.\n"
               "- `scripts\\doctor.bat` 으로 `AlfredAuto` 작업과 GitHub 토큰(Variables 쓰기 권한)을 확인하세요.\n")
    return _worth_waiting(w, pc, now), say


class Issue:
    """알림 이슈 하나. 같은 수업에는 한 번만 적고, PC 가 돌아오면 닫음. 과목명은 적지 않음."""

    def __init__(self, gh):
        self.gh = gh

    def _open(self) -> dict | None:
        return next((i for i in self.gh.pages("issues?state=open&sort=created&direction=desc", limit=3)
                     if i.get("title") == TITLE and "pull_request" not in i), None)

    def tell(self, key: str, text: str) -> None:
        mark, now = f"<!-- alfred-watch {key} -->", self._open()
        if now is None:
            self.gh.post("issues", {"title": TITLE, "body": f"{text}\n{mark}"})
            return
        said = [now.get("body") or "", *(c.get("body") or "" for c in self.gh.pages(f"issues/{now['number']}/comments", limit=3))]
        if not any(mark in s for s in said):
            self.gh.post(f"issues/{now['number']}/comments", {"body": f"{text}\n{mark}"})

    def close(self) -> None:
        now = self._open()
        if now:
            self.gh.post(f"issues/{now['number']}/comments", {"body": "녹화 PC 의 신호가 정상입니다. 닫습니다."})
            self.gh.patch(f"issues/{now['number']}", {"state": "closed", "state_reason": "completed"})


def busy(gh, workflow: str, run_id: int, now_utc: datetime) -> bool:
    """먼저 시작한 같은 워크플로가 지키는 중인가. 5시간이 넘었으면 곧 끝나므로 이어받을 준비를 함."""
    runs = (gh.get(f"actions/workflows/{workflow}/runs?status=in_progress&per_page=50") or {}).get("workflow_runs", [])
    for r in runs:
        began = datetime.fromisoformat(str(r.get("run_started_at") or r.get("created_at")).replace("Z", "+00:00")).replace(tzinfo=None)
        if int(r["id"]) < run_id and now_utc - began < timedelta(hours=5):
            return True
    return False


# -- 지키기 -------------------------------------------------------------------
def decide(begin: datetime, now: datetime, start: dict, end: dict, pc: dict, covered: datetime | None) -> str:
    """pc(PC 가 맡음) · wait · go(여기서 녹화). covered: PC 가 맡고 있는 것을 마지막으로 본 때."""
    v = gate.decide(begin, now, start, end)
    if v != "go":
        return v
    if not alive(pc, now) or pc.get("alfred") == "rest":
        return "go"
    if pc.get("alfred") == "on":
        return "pc"
    return "wait" if now - max(begin, covered or begin) < PC_FIRST else "go"


def guard(read: Callable, record: Callable, notify: Callable[[str, str], None], *, allow: bool = True, minutes: float = MAX_MIN,
          clock: Callable[[], datetime] = datetime.now, sleep: Callable[[float], None] = time.sleep,
          say: Callable[[str], None] = print, relay: Callable[[], object] | None = None) -> int:
    """수업이 끝날 때까지 지킴. record(분, 수업 시작, halt) → 0 이면 녹화함. relay: 시간이 다 됐는데 수업이 남았으면 다음 실행을 깨움."""
    stop, covered, blind, last, got, shown = clock() + timedelta(minutes=minutes), None, None, 0, False, ""
    v = "early"

    def look() -> tuple[str, object]:
        nonlocal covered, blind
        now = clock()
        tt, start, end = read()
        if not getattr(read, "ok", True):
            blind = blind or now
            if now - blind < BLIND:
                return "blind", None
        else:
            blind = None
        w = _next(tt, now)
        if w is None or not (w.start <= now or _worth_waiting(w, read.pc, now)):
            return "done", None
        if w.start > now:
            return "early", w
        v = decide(w.start, now, start, end, read.pc, covered)
        if v == "pc":
            covered = now
        return v, w

    def halt() -> str:
        return "PC 가 이 수업을 녹화하기 시작함" if look()[0] == "pc" else ""

    words = {"early": "수업 시작을 기다립니다.", "pc": "PC 가 녹화하고 있습니다. 계속 지켜봅니다.", "wait": "PC 가 시작하는지 봅니다.",
             "go": "PC 가 녹화하지 않습니다.", "blind": "GitHub 변수를 읽지 못했습니다. 다시 읽습니다."}
    while (left := (stop - clock()).total_seconds()) > 20:
        v, w = look()
        if v == "done":
            break
        if v != shown:
            say(f"[alfred] {clock():%H:%M:%S} {words[v]}")
            shown = v
        if v != "go":
            sleep(min(20.0, left))
            continue
        room = min(left, (w.end - clock()).total_seconds())
        try:
            notify(w.start.isoformat() + " start", f"{gate.class_time(w):%m-%d %H:%M} 수업을 녹화할 시간({w.start:%H:%M}부터)인데 PC 가 녹화하고 있지 않습니다. "
                   + ("GitHub 가 Alfred 카메라로 대신 녹화합니다." if allow else "대신 녹화하지 않습니다(ALFRED_CLOUD_RECORD=off)."))
        except Exception as exc:  # noqa: BLE001 — 알리기가 안 돼도 녹화는 함
            say(f"[alfred] [!] 이슈로 알리지 못했습니다: {type(exc).__name__}")
        if not allow or room < 20:
            sleep(min(20.0, left))
            continue
        last = record(room / 60, w.start, halt)
        got, shown = got or last == 0, ""
        if last:
            say(f"[alfred] [!] 녹화하지 못했습니다(코드 {last}). 1분 뒤 다시 봅니다.")
            sleep(min(300.0 if last in (3, 4) else 60.0, left))
    if v != "done" and relay:
        say("[alfred] 한 번에 지킬 수 있는 시간이 다 돼 다음 실행에 넘깁니다.")
        relay()
    return 0 if got else last


def main() -> int:
    """미리 보기. 표준 라이브러리만."""
    from .. import repo_target
    from ..watchdog import GitHub
    now, env = datetime.now(), os.environ
    tt, pc = gate.unpack(env.get(gate.TIMETABLE, ""), env.get(gate.PRE_VAR, "")), gate._obj(env.get(gate.ALIVE_VAR, ""))
    stay, text = check(tt, pc, now)
    gh = GitHub(repo_target.slug(), env.get("GITHUB_TOKEN", ""))
    w = _next(tt, now)
    print(f"수업 {len(tt[0])}개 · 다음 수업 {f'{gate.class_time(w):%m-%d %H:%M}({w.start:%H:%M}부터 녹화)' if w else '없음'} · PC 신호 {'있음' if alive(pc, now) else '없음'} · "
          f"{'지키기 시작' if stay else '아직'}")
    code = 0
    try:
        if text:
            print("::warning::녹화 PC 의 신호가 없습니다")
            Issue(gh).tell(w.start.isoformat() + " ahead", text)
        elif alive(pc, now) and not (w and w.start <= now):      # 수업 중에 난 알림은 수업이 끝난 뒤에 닫음
            Issue(gh).close()
    except Exception as exc:  # noqa: BLE001 — 알리지 못해도 지키기는 시작해야 함
        print(f"::error::이슈로 알리지 못했습니다: {exc}")
        code = 0 if stay else 1
    if stay:
        try:
            if busy(gh, "alfred-class-watch.yml", int(env.get("GITHUB_RUN_ID") or 0), datetime.now(timezone.utc).replace(tzinfo=None)):
                print("먼저 시작한 실행이 지키고 있습니다.")
                stay = False
        except Exception as exc:  # noqa: BLE001 — 모르면 줄을 서서 기다림(concurrency)
            print(f"다른 실행을 확인하지 못했습니다: {exc}")
    if env.get("GITHUB_OUTPUT"):
        with Path(env["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as f:
            f.write(f"stay={json.dumps(stay)}\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
