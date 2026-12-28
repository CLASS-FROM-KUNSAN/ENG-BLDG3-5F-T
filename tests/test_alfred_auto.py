"""서버 PC 자동 녹화: 언제 녹화할지(auto.py)와 창 없는 녹화(tap.py)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

import test_alfred_capture as fake
from syncnote.alfred import auto, cameras, capture, gate, tap
from syncnote.recorder import lock as rec_lock
from syncnote.recorder import schedule as sched
from syncnote.recorder import watcher

site = fake.site
MON = datetime(2026, 3, 2, 8, 0)
SLOTS = sched.parse([{"name": "가", "day": "mon", "start": "10:00", "end": "11:00"}])


def at(h, m=0):
    return MON.replace(hour=h, minute=m)


def test_hours():
    assert auto.hours("") is None and auto.hours("09:00-21:00") == (540, 1260) == auto.hours("9:00 ~ 21:00")
    for bad in ("9-21", "21:00-09:00", "09:70-10:00", "항상"):
        with pytest.raises(ValueError):
            auto.hours(bad)


def test_class_comes_before_always_and_holidays_are_off():
    span = (540, 1260)
    assert auto.plan(SLOTS, set(), None, at(9)) == (None, at(10))
    p, _ = auto.plan(SLOTS, set(), None, at(10, 30))
    assert (p.kind, p.end) == ("class", at(11))
    p, _ = auto.plan(SLOTS, set(), span, at(9))
    assert (p.kind, p.end) == ("always", at(10))                    # 수업이 시작되면 멈춤
    assert auto.plan(SLOTS, set(), span, at(10, 1))[0] is None        # PC 의 강의 녹화를 기다림
    p, _ = auto.plan(SLOTS, set(), span, at(11))
    assert (p.kind, p.end) == ("always", at(14))                    # 3시간마다 새로
    assert auto.plan(SLOTS, set(), span, at(20))[0].end == at(21)
    assert auto.plan(SLOTS, set(), span, at(21))[0] is None
    assert auto.plan(SLOTS, set(), span, at(8)) == (None, at(9))
    assert auto.plan(SLOTS, {date(2026, 3, 2)}, span, at(10, 30))[0] is None
    assert auto.plan([], set(), None, at(10))[0] is None


class World:
    """시계·녹화·GitHub 를 흉내 냄."""

    def __init__(self, start, codes, *, github=False, span=None, stop=None, accept=True, report=None):
        self.now, self.codes, self.log, self.github, self.span, self.accept = start, list(codes), [], github, span, accept
        self.stop, self.report = stop or at(11, 30), report or (lambda _now: ({}, {}))

    def load(self):
        return (self.now < self.stop, SLOTS, set(), self.span, 0, 0, sched.DEFAULT_POLICY, self.github, *self.report(self.now))

    def record(self, minutes, _p):
        code = self.codes.pop(0) if self.codes else 0
        self.log.append((f"{self.now:%H:%M}", round(minutes), code))
        self.now += timedelta(minutes=minutes if code == 0 else 1)
        return code

    def hand(self):
        self.log.append(("github",))
        return self.accept

    def sleep(self, s):
        self.now += timedelta(seconds=s)

    def run(self):
        assert auto.loop(self.load, self.record, self.hand, clock=lambda: self.now, sleep=self.sleep) == 0
        return self.log


def test_records_the_class_and_retries_when_it_breaks():
    assert World(at(9, 58), [0]).run() == [("10:02", 58, 0)]             # PC 가 시작하지 않은 것을 2분 보고
    log = World(at(10), [1, 1, 0]).run()
    assert [x[2] for x in log] == [1, 1, 0] and log[-1][1] > 48


def test_github_takes_over_once_and_the_pc_rests():
    log = World(at(10), [1, 1, 1, 1], github=True).run()
    assert [x[0] for x in log].count("github") == 1 and log[-1][0] == "github"          # 넘긴 뒤 그 수업에는 PC 가 안 봄
    refused = World(at(10), [1, 1, 0], github=True, accept=False).run()
    assert refused[-1][2] == 0                                                          # 못 넘기면 PC 가 계속
    wrong = World(at(10), [3] * 50, github=True).run()
    assert "github" not in [x[0] for x in wrong]                                        # 같은 세션이라 넘겨도 똑같음


def test_always_hours_restart_after_a_break():
    log = World(at(9), [1, 0, 0, 0], span=(540, 1260), stop=at(11, 10)).run()
    assert log[0] == ("09:00", 60, 1) and log[1][2] == 0 and ("10:02", 58, 0) in log


def iso(h, m=0, s=0):
    return at(h, m).replace(second=s).isoformat()


def test_alfred_rests_only_while_the_pc_really_records():
    key = iso(10)
    on = {"class": key, "at": iso(10), "seen": iso(10, 30)}
    d = lambda now, s=on, e=None: gate.decide(at(10), now, s, e or {})  # noqa: E731
    assert d(at(10, 31)) == "pc" and d(at(10, 35)) == "go"                              # 녹화하다 PC 가 꺼지면 4분 뒤 대신
    assert gate.decide(at(10), at(10, 1), {}, {}) == "wait" and gate.decide(at(10), at(10, 3), {}, {}) == "go"
    done = {"class": key, "at": iso(10, 30)}
    assert d(at(10, 31), on, done) == "pc" and d(at(10, 33), on, done) == "go"          # 끝났는데 다시 시작 안 하면
    again = {"class": key, "at": iso(10, 31), "seen": iso(10, 40)}
    assert d(at(10, 41), again, done) == "pc"                                           # 끝났다가 다시 시작
    old = {"class": "2026-02-23T10:00:00", "at": "2026-02-23T10:00:00", "seen": iso(10, 30)}
    assert d(at(10, 31), old) == "go"                                                   # 지난주 수업의 값
    assert d(at(10, 31), {"class": key, "seen": "깨짐"}) == "go"


def test_pc_recording_the_class_keeps_alfred_off():
    ok = World(at(9), [0] * 9, span=(540, 1260), stop=at(11, 10),
               report=lambda now: ({"class": iso(10), "at": iso(10), "seen": now.isoformat()}, {}) if now >= at(10) else ({}, {})).run()
    assert [x[0] for x in ok] == ["09:00", "11:00"]                                     # 수업 동안은 안 켬


def test_tracker_and_reporter(tmp_path):
    sent = []

    class Vars:
        def put(self, name, value, *, always=False):
            sent.append((name, value))
    lock = tmp_path / "recording.lock"
    tr = gate.Tracker(tmp_path / "c.json")
    rep = auto.Reporter(lambda: (SLOTS, {date(2026, 3, 9)}, 0, 0, "merge"), lock, tr, Vars())
    rep.once(at(9))
    assert json.loads(sent.pop(0)[1]) == {"at": iso(9), "alfred": ""} and sent.pop(0) == (gate.PRE_VAR, "0")
    assert sent == [(gate.TIMETABLE, '{"slots":[["mon","10:00","11:00"]],"off":["2026-03-09"],"post":0,"overlap":"merge"}')]
    assert "가" not in sent[0][1]                                                       # 과목명은 안 올림
    with rec_lock.hold(lock, "x", "schedule"):
        rep.once(at(10))
        rep.once(at(10, 5))
        assert tr.start == {"class": iso(10), "at": iso(10), "seen": iso(10, 5)} and tr.end == {}
    rep.once(at(10, 6))
    assert tr.end == {"class": iso(10), "at": iso(10, 6)} and gate.Tracker(tmp_path / "c.json").end == tr.end
    with rec_lock.hold(lock, "x", "schedule"):
        rep.once(at(10, 7))
    assert tr.start["at"] == iso(10, 7)
    lock.write_text(json.dumps({"pid": 999999, "started_at": 1.0, "create_time": 1.0}), encoding="utf-8")      # 녹화하다 꺼짐
    rep.once(at(10, 20))
    assert tr.start["seen"] == iso(10, 7) and tr.end["at"] == iso(10, 6)                # 끝났다고 하지 않음
    assert {n for n, _v in sent} == {gate.TIMETABLE, gate.START, gate.END, gate.ALIVE_VAR, gate.PRE_VAR}


class Http:
    """GitHub 변수 API 흉내."""

    def __init__(self, deny=False):
        self.headers, self.store, self.calls, self.deny = {}, {}, [], deny

    def _r(self, code, body=None):
        return type("R", (), {"status_code": code, "json": lambda _s: body})()

    def patch(self, url, json, timeout):
        self.calls.append("patch")
        if json["name"] not in self.store or self.deny:
            return self._r(404)
        self.store[json["name"]] = json["value"]
        return self._r(204)

    def post(self, url, json, timeout):
        self.calls.append("post")
        if self.deny:
            return self._r(403)
        self.store[json["name"]] = json["value"]
        return self._r(201)

    def get(self, url, timeout):
        n = url.rsplit("/", 1)[1]
        if n == "variables":
            return self._r(403 if self.deny else 200, {})
        return self._r(200, {"value": self.store[n]}) if n in self.store else self._r(404)


def test_variables_are_created_then_changed_and_only_when_different(caplog):
    h = Http()
    v = gate.Variables("o/r", "t", http=h)
    assert v.put("A", "1") and v.put("A", "1") and v.put("A", "2") and h.calls == ["patch", "post", "patch"] and v.get("A") == "2"
    bad = gate.Variables("o/r", "비밀토큰", http=Http(deny=True))
    assert not bad.put("A", "1") and not bad.put("A", "1") and bad.get("A") == ""
    said = [r.getMessage() for r in caplog.records if "Variables 쓰기 권한" in r.getMessage()]
    assert len(said) <= 1 and "비밀토큰" not in caplog.text


def test_ten_minutes_before_is_the_default_and_goes_to_github(tmp_path):
    from syncnote import config as C
    assert C.DEFAULTS["recording"]["pre_roll_minutes"] == 10 == gate.PRE_DEFAULT
    pre = lambda text, v="": gate.unpack(text, v)[2]  # noqa: E731
    tt = gate.pack(SLOTS, set(), 3, "merge")
    assert '"pre"' not in tt                                                            # 값은 한 곳에만
    assert (pre(tt), pre(tt, "7.5"), pre(tt, "0"), pre(tt, "엉뚱"), pre(tt, "-3")) == (10, 7.5, 0, 10, 10)
    h = Http()
    v = gate.Variables("o/r", "t", http=h)
    tr = gate.Tracker(tmp_path / "c.json")
    now = [10.0]
    rep = auto.Reporter(lambda: (SLOTS, set(), now[0], 3, "merge"), tmp_path / "recording.lock", tr, v)
    rep.once(at(9))
    h.store[gate.PRE_VAR] = "1"                                                         # GitHub 에서 손으로 고침
    rep.once(at(9, 1))
    assert h.store[gate.PRE_VAR] == "10"                                                # 1분 안에 config.toml 의 값으로
    now[0] = 15.0
    rep.once(at(9, 2))
    assert h.store[gate.PRE_VAR] == "15"
    read = gate.reader("o/r", {"ALFRED_VARS_TOKEN": "t"}, http=h)
    assert read()[0][2] == 15


def test_the_pc_wakes_the_watch_an_hour_before_each_class(tmp_path):
    woke, ok = [], [False, True, True]
    two = sched.parse([{"name": "가", "day": "mon", "start": "10:00", "end": "11:00"}, {"name": "나", "day": "mon", "start": "13:00", "end": "14:00"}])
    now = [at(8, 30)]

    def wake():
        woke.append(f"{now[0]:%H:%M}")
        return ok.pop(0)
    rep = auto.Reporter(lambda: (two, set(), 10.0, 3.0, "merge"), tmp_path / "recording.lock", gate.Tracker(tmp_path / "c.json"), None, wake=wake)
    while now[0] < at(14):
        rep.once(now[0])
        now[0] += timedelta(minutes=1)
    assert woke == ["09:00", "09:05", "12:00"]                                          # 실패하면 5분 뒤 다시, 수업마다 한 번


def test_a_broken_config_does_not_empty_the_timetable(tmp_path):
    import types

    from syncnote.alfred import __main__ as M
    toml = tmp_path / "config.toml"
    good = (f'[general]\ndata_dir = "{(tmp_path / "d").as_posix()}"\n[recording]\npre_roll_minutes = 7\n[[recording.timetable]]\n'
            'name = "x"\nday = "mon"\nstart = "10:00"\nend = "11:00"\n[alfred]\nenabled = true\n')
    toml.write_text(good, encoding="utf-8")
    M._LAST_GOOD.clear()
    a = types.SimpleNamespace(config=str(toml))
    first = M._auto_settings(a)
    assert len(first[1]) == 1 and first[4] == 7.0
    toml.write_text(good.replace("[recording]", "[[[recording"), encoding="utf-8")
    assert M._auto_settings(a) == first
    toml.write_text(good.replace("= 7", "= 12"), encoding="utf-8")
    assert M._auto_settings(a)[4] == 12.0
    M._LAST_GOOD.clear()


def test_everything_starts_ten_minutes_early():
    p = lambda now: auto.plan(SLOTS, set(), None, now, pre=10)[0]  # noqa: E731
    assert p(at(9, 49)) is None and p(at(9, 51)) is None and p(at(9, 52)).kind == "class"       # PC 를 2분 기다린 뒤, 수업 8분 전


def test_the_cloud_asks_before_and_waits_for_the_pc():
    h = Http()
    h.store = {gate.TIMETABLE: gate.pack(SLOTS, set(), 0, "merge"), gate.PRE_VAR: "0"}
    read, log, now = gate.reader("o/r", {"ALFRED_VARS_TOKEN": "t"}, http=h), [], [at(9, 50)]

    def tick(s):
        now[0] += timedelta(seconds=s)
        if at(10) <= now[0] < at(10, 30):                       # PC 는 10:30 에 꺼짐
            h.store[gate.START] = json.dumps({"class": iso(10), "at": iso(10), "seen": now[0].isoformat()})

    def record(m, p):
        log.append((f"{now[0]:%H:%M}", p.kind, round(m)))
        now[0] += timedelta(minutes=m)
        tick(0)
        return 0
    assert auto.cloud(read, record, 90, clock=lambda: now[0], sleep=tick, say=lambda _t: None) == 0
    assert [x[:2] for x in log] == [("09:50", "always"), ("10:33", "class"), ("11:00", "always")] or log[1][0] in ("10:34",), log
    stale = gate.reader("o/r", {gate.TIMETABLE: h.store[gate.TIMETABLE], gate.PRE_VAR: "0", gate.START: json.dumps({"class": iso(10), "at": iso(10), "seen": iso(10, 9)})})
    assert auto.cloud(stale, lambda *_a: pytest.fail("PC 가 녹화 중"), 30, clock=lambda: at(10, 10), sleep=tick, say=lambda _t: None) == 0
    assert auto.cloud(gate.reader("o/r", {}), lambda _m, _p: 3, 30, clock=lambda: at(9), say=lambda _t: None) == 3


def test_a_hidden_browser_is_not_a_person(monkeypatch):
    psutil = pytest.importorskip("psutil")

    class P:
        def __init__(self, name, args=(), up=()):
            self.info, self._n, self._a, self._up = {"name": name}, name, list(args), list(up)

        def name(self):
            return self._n

        def cmdline(self):
            return self._a

        def parents(self):
            return self._up
    hidden = P("chrome.exe", ["chrome.exe", "--headless=new"])
    tab = P("chrome.exe", ["chrome.exe", "--type=renderer"], [hidden, P("node.exe")])
    monkeypatch.setattr(psutil, "process_iter", lambda _a: [hidden, tab, P("Zoom.exe")])
    assert watcher._running_processes() == {"zoom.exe"}
    monkeypatch.setattr(psutil, "process_iter", lambda _a: [hidden, tab, P("chrome.exe", ["chrome.exe"])])
    assert watcher._running_processes() == {"chrome.exe"}


def test_the_task_is_planned_only_when_alfred_is_on(tmp_path):
    from syncnote import tasks as T
    from syncnote import updater
    c = tmp_path / "config.toml"
    for text, want in (("[alfred]\nenabled = true\n", True), ("[alfred]\nenabled = true\nauto_pc = false\n", False), ("[alfred]\n", False)):
        c.write_text(text, encoding="utf-8")
        T._reset_plan_cache()
        flags, names = T.optional_plan(tmp_path)
        assert ("-Alfred" in flags, "AlfredAuto" in names) == (want, want)
    root = Path(__file__).resolve().parents[1]
    ps = (root / "scripts/register_tasks.ps1").read_text(encoding="utf-8-sig")
    assert "[switch]$Alfred" in ps and ps.count('"AlfredAuto"') == 2
    assert (root / "scripts" / updater.TASK_BATS["AlfredAuto"]).is_file()


def probe(f: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width", "-of", "json", str(f)],
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout
    d = json.loads(out)
    return {"sec": float(d["format"]["duration"]), "kinds": sorted(s["codec_type"] for s in d["streams"]),
            "w": next(s["width"] for s in d["streams"] if s["codec_type"] == "video")}


@pytest.mark.parametrize("mode", ["", "stall"])
def test_recording_without_a_window(site, tmp_path, monkeypatch, capsys, mode):
    pytest.importorskip("playwright.sync_api")
    exe = shutil.which("ffmpeg")
    if not exe or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg 없음")
    s, folder = tmp_path / "alfred_session.json", tmp_path / "alfred"
    folder.mkdir()
    s.write_text(json.dumps({"cookies": [], "origins": [{"origin": site, "localStorage": [
        {"name": "ALFRED_WEB_VIEWER_SETTINGS", "value": json.dumps({"auth": {"uid": "u-1"}})}]}]}), encoding="utf-8")
    cameras.put_in_session(s, "u-1/B")
    monkeypatch.setattr(capture, "STALL_SEC", 3.0)
    code = capture.run(url=f"{site}/webapp/viewer/?m={mode}", state_path=s, minutes=0.7 if mode else 0.4, folder=folder, exe=exe, headless=True, ready=16,
                       start=lambda page: tap.Tap(page, folder, exe, segment_sec=9 if not mode else 600),
                       stop=lambda t: t.stop() if t is not None and t.poll() is None else None)
    out = fake.said(capsys)
    files = sorted(folder.glob("*.mkv"))
    got = [probe(f) for f in files]
    assert code == 0 and len(files) >= 2, out                               # 시간이 되거나(9초) 다시 붙으면 새 파일
    assert all(g["kinds"] == ["audio", "video"] and g["w"] == 480 for g in got), got
    if not mode:
        assert 23 <= sum(g["sec"] for g in got) <= 34, got                  # 빈틈 없이 조금 겹침
    peak = re.search(r"가장 큰 소리: (-?\d+) dB", out)
    assert peak and int(peak[1]) > -10, out
    assert not list((folder / tap.WORK).iterdir())                          # 쓰다 만 것이 안 남음


def test_pieces_left_by_a_crash_are_saved(tmp_path):
    exe = shutil.which("ffmpeg")
    if not exe:
        pytest.skip("ffmpeg 없음")
    work = tmp_path / tap.WORK
    work.mkdir()
    subprocess.run([exe, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=6:s=64x64", "-f", "matroska", str(work / "1772400000_1.part")], check=True)
    whole = (work / "1772400000_1.part").read_bytes()
    (work / "1772400000_1.part").write_bytes(whole[: len(whole) * 3 // 4])           # 쓰다가 꺼짐
    (work / "1772400100_2.part").write_bytes(b"")
    assert tap.salvage(tmp_path, exe) == 1
    assert len(list(tmp_path.glob("alfred_*.mkv"))) == 1 and not list(work.iterdir())
