"""GitHub 의 감시(alfred/watch.py): PC 가 꺼져 있거나 녹화하지 않을 때만, 수업이 끝날 때까지."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from syncnote.alfred import gate, watch
from syncnote.recorder import schedule as sched

ROOT = Path(__file__).resolve().parents[1]
MON = datetime(2026, 3, 2)
TT = (sched.parse([{"name": "x", "day": "mon", "start": "10:00", "end": "11:00"}, {"name": "y", "day": "mon", "start": "11:10", "end": "12:00"}]),
      set(), 0.0, 0.0, "merge")


def at(h, m=0):
    return MON + timedelta(hours=h, minutes=m)


class Pc:
    """녹화 PC. on·rec·alfred 는 (언제부터, 언제까지) 목록."""

    def __init__(self, now, on=(), rec=(), alfred=(), rest=(), broken=()):
        self.now, self.on, self.rec, self.alfred, self.rest, self.broken = now, on, rec, alfred, rest, broken
        self.fresh, self.ok, self.pc, self.start, self.end, self.log, self.told = True, True, {}, {}, {}, [], []

    def hit(self, spans, t=None):
        t = t or self.now
        return any(a <= t < b for a, b in spans)

    def __call__(self):
        self.ok = not self.hit(self.broken)
        if self.ok and self.hit(self.on):
            t = self.now.isoformat()
            self.pc = {"at": t, "alfred": "on" if self.hit(self.alfred) else "rest" if self.hit(self.rest) else ""}
            begin = at(10) if self.now < at(11) else at(11, 10)
            if self.hit(self.rec):
                self.start = {"class": begin.isoformat(), "at": next(max(a, begin) for a, b in self.rec if a <= self.now < b).isoformat(), "seen": t}
            elif self.start and self.end.get("at", "") < self.start["at"]:
                self.end = {"class": self.start["class"], "at": t}
        return TT, self.start, self.end

    def sleep(self, s):
        self.now += timedelta(seconds=s)

    def record(self, minutes, begin, halt):
        began, stop = self.now, self.now + timedelta(minutes=minutes)
        while self.now < stop:
            self.now += timedelta(seconds=20)
            if halt():
                break
        self.log.append((f"{began:%H:%M}", f"{self.now:%H:%M}", f"{begin:%H:%M}"))
        return 0

    def run(self, **kw):
        code = watch.guard(self, self.record, lambda k, t: self.told.append((k, t)), clock=lambda: self.now, sleep=self.sleep, say=lambda _t: None, **kw)
        return code, self.log


ALL = [(at(0), at(24))]


def test_a_healthy_pc_is_watched_to_the_end_without_recording():
    pc = Pc(at(9, 40), on=ALL, rec=[(at(10), at(11)), (at(11, 10), at(12))])
    assert pc.run() == (0, []) and pc.now >= at(12) and pc.told == []            # 이어지는 수업까지 지켜봄


def test_a_dead_pc_is_replaced_two_minutes_after_the_start():
    pc = Pc(at(9, 40))
    assert pc.run() == (0, [("10:02", "11:00", "10:00"), ("11:12", "12:00", "11:10")])
    assert len(pc.told) == 2 and "대신 녹화합니다" in pc.told[0][1]


def test_a_pc_that_dies_and_returns_in_the_middle():
    pc = Pc(at(9, 40), on=[(at(0), at(10, 20)), (at(10, 40), at(24))], rec=[(at(10), at(10, 20)), (at(10, 40), at(11)), (at(11, 10), at(12))])
    code, log = pc.run()
    assert code == 0 and len(log) == 1
    assert "10:24" <= log[0][0] <= "10:27" and "10:40" <= log[0][1] <= "10:41"          # 꺼지면 이어받고, 돌아오면 멈추고 다시 지켜봄


def test_the_pcs_own_alfred_goes_first():
    lone = Pc(at(9, 50), on=ALL, alfred=[(at(10, 3), at(11)), (at(11, 13), at(12))])
    assert lone.run() == (0, [])                                                # PC 의 Alfred 가 하고 있으면 겹치지 않음
    stuck = Pc(at(9, 50), on=ALL)
    assert stuck.run()[1][0][0] == "10:06"                                      # 살아 있는데 아무것도 못 하면 6분 뒤
    gave_up = Pc(at(9, 50), on=ALL, rest=[(at(10, 4), at(11))])
    assert gave_up.run()[1][0][0] == "10:04"                                    # 포기했다고 알리면 바로


def test_a_short_github_outage_is_not_a_dead_pc():
    pc = Pc(at(9, 50), on=ALL, rec=[(at(10), at(11)), (at(11, 10), at(12))], broken=[(at(10, 10), at(10, 18))])
    assert pc.run() == (0, [])


def test_alert_only_and_failures():
    off = Pc(at(9, 50))
    assert off.run(allow=False) == (0, []) and "대신 녹화하지 않습니다" in off.told[0][1]
    bad = Pc(at(9, 50))
    bad.record = lambda *_a: 1
    assert bad.run()[0] == 1 and bad.now >= at(11)                              # 못 해도 끝까지 다시 해 봄

    def broken(_k, _t):
        raise OSError
    pc = Pc(at(9, 50))
    watch.guard(pc, pc.record, broken, clock=lambda: pc.now, sleep=pc.sleep, say=lambda _t: None)
    assert pc.log                                                               # 알리지 못해도 녹화는 함


def test_look_ahead():
    alive = {"at": at(8, 58).isoformat()}
    assert watch.check(TT, {}, at(8, 30)) == (True, "")                         # PC 가 꺼져 있으면 오늘 수업까지 남음(다음 기회가 없을 수 있음)
    assert watch.check(TT, {"at": at(8, 29).isoformat()}, at(8, 30)) == (False, "")
    assert watch.check(TT, {}, at(-3)) == (False, "")                           # 전날 밤에는 안 남음
    stay, text = watch.check(TT, {}, at(9))
    assert stay and "03-02 10:00" in text and "온 적이 없습니다" in text and " x " not in text
    assert watch.check(TT, alive, at(9)) == (False, "") and watch.check(TT, {"at": at(9, 5).isoformat()}, at(9, 6)) == (True, "")
    assert "08:58" in watch.check(TT, alive, at(9, 10))[1]
    assert watch.check(TT, {"at": at(9, 29).isoformat()}, at(9, 30)) == (True, "")
    assert watch.check(TT, {}, at(10, 30))[0] and watch.check(([], set(), 0, 0, "merge"), {}, at(9)) == (False, "")


class Gh:
    def __init__(self):
        self.issues, self.comments, self.runs = [], [], []

    def pages(self, path, limit=10):
        return [i for i in self.issues if i["state"] == "open"] if path.startswith("issues?") else self.comments

    def get(self, _path):
        return {"workflow_runs": self.runs}

    def post(self, path, d):
        if path == "issues":
            self.issues.append({"number": len(self.issues) + 1, "state": "open", **d})
        else:
            self.comments.append(d)

    def patch(self, _path, d):
        self.issues[-1].update(d)


def test_one_issue_one_note_per_class():
    gh = Gh()
    i = watch.Issue(gh)
    i.tell("a", "첫째")
    i.tell("a", "첫째")
    i.tell("b", "둘째")
    i.tell("b", "둘째")
    assert len(gh.issues) == 1 and len(gh.comments) == 1
    i.close()
    assert gh.issues[0]["state"] == "closed"
    i.close()
    i.tell("c", "셋째")
    assert len(gh.issues) == 2


def test_ten_minutes_early_on_github_too():
    early = (*TT[:2], 10.0, *TT[3:])
    pc = Pc(at(9, 30))
    pc_call = pc.__call__
    read = lambda: (early, *pc_call()[1:])  # noqa: E731
    read.fresh, read.ok, read.pc = True, True, {}
    watch.guard(read, pc.record, lambda k, t: pc.told.append(t), clock=lambda: pc.now, sleep=pc.sleep, say=lambda _t: None)
    assert pc.log[0][0] == "09:52"                                              # 10:00 수업, PC 꺼짐
    assert "10:00 수업을 녹화할 시간(09:50부터)" in pc.told[0]                       # 사람에게는 진짜 수업 시각
    assert "10:00 수업이 곧 시작" in watch.check(early, {}, at(9, 55))[1]
    assert watch.check(early, {}, at(8, 46))[1] and not watch.check(early, {}, at(8, 40))[1]


def test_a_dead_pc_is_covered_until_the_last_class_of_the_day():
    day = (sched.parse([{"name": "x", "day": "mon", "start": f"{h}:00", "end": f"{h}:50"} for h in (10, 14, 17)]), set(), 0.0, 0.0, "merge")
    pc, woke = Pc(at(9, 30), on=[(at(0), at(9, 40))]), []
    call = pc.__call__

    def read():
        _tt, a, b = call()
        read.pc = pc.pc
        return day, a, b
    read.fresh, read.ok, read.pc = True, True, {}

    def go():
        return watch.guard(read, pc.record, lambda *_a: None, clock=lambda: pc.now, sleep=pc.sleep, say=lambda _t: None,
                           relay=lambda: woke.append(f"{pc.now:%H:%M}"))
    assert go() == 0 and [x[0] for x in pc.log] == ["10:02", "14:02"] and len(woke) == 1, (pc.log, woke)
    while pc.now < at(17, 50):
        go()
    assert pc.log[-1][:2] == ("17:02", "17:50")                                 # 넘겨받은 실행이 마지막 수업까지


def test_only_one_run_guards():
    gh, now = Gh(), datetime(2026, 3, 2, 1, 0)
    gh.runs = [{"id": 5, "run_started_at": "2026-03-02T00:30:00Z"}, {"id": 9, "run_started_at": "2026-03-02T01:00:00Z"}]
    assert watch.busy(gh, "w", 9, now) and not watch.busy(gh, "w", 5, now)
    assert not watch.busy(gh, "w", 9, now + timedelta(hours=5))                 # 6시간 제한 전에 이어받을 준비


def test_the_workflows_fit_together():
    yaml = pytest.importorskip("yaml")
    w = yaml.safe_load((ROOT / ".github/workflows/alfred-class-watch.yml").read_text(encoding="utf-8"))
    c = yaml.safe_load((ROOT / ".github/workflows/alfred-cloud-capture.yml").read_text(encoding="utf-8"))
    assert w["jobs"]["guard"]["uses"].endswith("alfred-cloud-capture.yml") and w["jobs"]["guard"]["with"] == {"watch": True}
    on = c.get("on", c.get(True))
    assert on["workflow_call"]["inputs"]["dry_run"]["default"] == "false" and on["workflow_dispatch"]["inputs"]["dry_run"]["default"] == "true"
    assert c["jobs"]["capture"]["concurrency"]["cancel-in-progress"] is False
    assert set(c["permissions"]) <= set(w["permissions"])                       # 부르는 쪽 권한이 모자라면 실행이 시작되지 않음
    rec = next(s for s in c["jobs"]["capture"]["steps"] if s.get("id") == "rec")
    assert gate.ALIVE_VAR in rec["env"] and "$WATCH" in rec["run"]


def test_the_reader_tells_no_permission_from_no_variable():
    import test_alfred_auto as a
    h = a.Http()
    r = gate.reader("o/r", {"ALFRED_VARS_TOKEN": "t"}, http=h)
    h.store[gate.ALIVE_VAR] = json.dumps({"at": "x"})
    r()
    assert r.fresh and r.ok and r.pc == {"at": "x"}
    assert not gate.reader("o/r", {"ALFRED_VARS_TOKEN": "t"}, http=a.Http(deny=True)).fresh
