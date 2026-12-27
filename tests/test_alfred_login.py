"""Alfred 로그인 가져오기: 평소 브라우저 → 안 되면 전용 창 → 다음부터 전용 폴더. 실패해도 예전 세션은 그대로."""

from __future__ import annotations

import json
import os
import shutil
import threading

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from syncnote.alfred import login as L
from syncnote.alfred import viewer as V

URL = "https://alfred.camera/webapp/viewer/"


def good(email="me@a.b", device="cam1", cookies=1):
    ls = [{"name": "ac.email", "value": email}, {"name": "ac.viewer.device.resource", "value": device}]
    return {"cookies": [{"name": f"c{n}", "domain": ".alfred.camera"} for n in range(cookies)],
            "origins": [{"origin": "https://alfred.camera", "localStorage": ls}]}


NONE = {"cookies": [], "origins": []}


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """브라우저 둘 다 있는 PC. grab · by_hand 를 바꿔 끼우고 부른 순서를 적음."""
    log = []
    monkeypatch.setattr(V, "exe_path", lambda b: tmp_path / b)
    monkeypatch.setattr(V, "pick_browser", lambda c="auto", p="Default": "chrome" if c in ("", "auto") else c)
    monkeypatch.setattr(V, "copy_chrome_profile", lambda s, p, d: d.mkdir(parents=True))
    monkeypatch.setattr(V, "has_alfred_login", lambda *_: False)
    log_say = []
    monkeypatch.setattr(L, "_say", log_say.append)

    class PC:
        state, calls, say, answers = tmp_path / "s" / "alfred_session.json", log, log_say, []

        def run(self, *answers, **kw):
            self.answers = list(answers)
            log.clear()
            return L.run(L.Want(URL), self.state, wait=1, copy=True, **kw)
    p = PC()

    def grab(want, *, browser, folder, **kw):
        log.append(f"grab {browser} {'own' if L.OWN in str(folder) else 'usual'}")
        a = p.answers.pop(0)
        if isinstance(a, str):
            raise L.Failed(a)
        return a

    def by_hand(want, *, browser, folder, limit):
        log.append(f"hand {browser}")
        folder.mkdir(parents=True, exist_ok=True)
        a = p.answers.pop(0) if p.answers and p.answers[0] == "닫지 않음" else ""
        if a:
            raise L.Failed(a)
    monkeypatch.setattr(L, "grab", grab)
    monkeypatch.setattr(L, "by_hand", by_hand)
    return p


def test_the_usual_browser_is_enough_when_it_works(pc):
    assert pc.run(good()) == 0 and pc.calls == ["grab chrome usual"]
    assert json.loads(pc.state.read_text(encoding="utf-8")) == good()
    assert not list(pc.state.parent.glob("*copy*")) and not list(pc.state.parent.glob("*.new"))


def test_failure_falls_back_to_the_own_window_and_is_remembered(pc):
    assert pc.run("로그인 안 됨", good()) == 0
    assert pc.calls == ["grab chrome usual", "hand chrome", "grab chrome own"]
    assert pc.run(good("me@a.b", "cam2")) == 0 and pc.calls == ["grab chrome own"]             # 다음부터는 바로
    assert pc.run("로그인이 풀림", good()) == 0 and pc.calls == ["grab chrome own", "hand chrome", "grab chrome own"]


def test_when_everything_fails_the_old_session_stays(pc):
    pc.run(good())
    old = pc.state.read_bytes()
    assert pc.run("안 됨", "닫지 않음") == 1 and pc.state.read_bytes() == old
    assert any("그대로 두었습니다" in x for x in pc.say)
    assert pc.run("안 됨", "창은 닫았지만 로그인 안 함") == 1 and pc.state.read_bytes() == old
    assert not (pc.state.parent / L.OWN / "chrome" / L.MARK).exists()


def test_choices(pc):
    assert pc.run("안 됨", source="usual") == 1 and pc.calls == ["grab chrome usual"]
    assert pc.run(good(), source="own", browser="edge") == 0 and pc.calls == ["hand edge", "grab edge own"]
    assert pc.run(good()) == 0 and pc.calls == ["grab edge own"]                               # 자동은 되는 쪽으로
    assert pc.run(good(), browser="chrome") == 0 and pc.calls == ["grab chrome usual"]         # 직접 고른 것이 먼저
    assert L.forget(pc.state) == 0 and not (pc.state.parent / L.OWN).exists() and pc.state.exists()


def test_what_counts_as_logged_in():
    w = L.Want(URL)
    assert w.problem(good(), URL) == "" and w.problem(good(cookies=0), URL) == ""
    assert "로그인" in w.problem(NONE, URL)
    for at in ("https://accounts.google.com/x", "https://alfred.camera/webapp/login", "https://notalfred.camera.evil/x"):
        assert w.problem(good(), at)
    assert L.Want(URL, "other@a.b").problem(good(), URL) and L.Want(URL, "", "cam9").problem(good(), URL)
    assert not L.Want(URL, "ME@a.b", "cam1").problem(good(), URL)


class Clock:
    t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


@pytest.mark.parametrize("handed_over", [False, True])
def test_waiting_ends_only_when_the_window_is_closed(tmp_path, monkeypatch, handed_over):
    """관리자 권한이면 브라우저가 권한 낮은 새 프로세스로 넘기고 띄운 것은 바로 끝남 — 잠금 파일로 봐야 함."""
    monkeypatch.setattr(V, "exe_path", lambda b: Path("browser"))
    monkeypatch.setattr(L, "_say", lambda t: None)
    c, seen = Clock(), []

    class P:
        def poll(self):
            return 0 if handed_over or c.t > 65 else None
    monkeypatch.setattr(L, "in_use", lambda f: 5 <= c.t < 60)
    L.by_hand(L.Want(URL), browser="edge", folder=tmp_path / "own", popen=lambda a, **k: seen.append(a) or P(), sleep=c.sleep, now=c)
    assert 60 <= c.t < 70
    a = seen[0]
    assert f"--user-data-dir={tmp_path / 'own'}" in a and a[-1] == URL
    assert not any("automation" in x or "remote-debugging" in x for x in a)                    # 사람이 쓰는 창은 자동화 없이
    prefs = tmp_path / "own" / "Default" / "Preferences"
    assert json.loads(prefs.read_text(encoding="utf-8"))["session"]["restore_on_startup"] == 1
    prefs.write_text("{}", encoding="utf-8")
    L.keep_going(tmp_path / "own")
    assert prefs.read_text(encoding="utf-8") == "{}"                                           # 브라우저가 쓰던 것은 안 건드림
    c.t = 0
    monkeypatch.setattr(L, "in_use", lambda f: True)
    with pytest.raises(L.Failed, match="닫지 않음"):
        L.by_hand(L.Want(URL), browser="edge", folder=tmp_path / "own", popen=lambda a, **k: P(), sleep=c.sleep, now=c)
    c.t = 0
    monkeypatch.setattr(L, "in_use", lambda f: False)
    if handed_over:
        with pytest.raises(L.Failed, match="열리지 않음"):
            L.by_hand(L.Want(URL), browser="edge", folder=tmp_path / "own", popen=lambda a, **k: P(), sleep=c.sleep, now=c)


def test_the_command_reports_failure(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace as NS

    from syncnote.alfred import __main__ as m
    got = {}
    monkeypatch.setattr(m, "_load", lambda a: ({}, NS(state=tmp_path), NS(expect_account="me@a.b", expect_device="")))
    monkeypatch.setattr(L, "run", lambda want, state, **kw: got.update(want=want, **kw) or 1)
    for argv, source in ((["login", "--real-chrome"], "auto"), (["login"], "own"), (["login", "--real-chrome", "--source", "usual"], "usual")):
        assert m.cmd_login(m.build_parser().parse_args(argv)) == 1 and got["source"] == source and got["want"].account == "me@a.b"

    def none(*a, **k):
        raise RuntimeError(V.NO_BROWSER)
    monkeypatch.setattr(L, "run", none)
    assert m.cmd_login(m.build_parser().parse_args(["login"])) == 1 and "설치" in capsys.readouterr().out


# -- 진짜 Chromium 으로: 자동화 없는 창 → 닫음 → 꺼내기 ----------------------------------------
@pytest.fixture
def fake_alfred():
    """사람이 로그인하면(human) 닫으면 사라지는 쿠키와 로컬 저장소를 남기고, 쿠키가 없으면 로그인 화면으로 보내는 곳."""
    class H(BaseHTTPRequestHandler):
        human = False

        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            ok = "sid=1" in (self.headers.get("Cookie") or "")
            if not ok and not H.human and "login" not in self.path:
                self.send_response(302)
                self.send_header("Location", "/webapp/login")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            if H.human:
                self.send_header("Set-Cookie", "sid=1; Path=/; HttpOnly")
            self.end_headers()
            self.wfile.write(b"<script>localStorage.setItem('x.email','me@a.b');localStorage.setItem('ac.viewer.device.resource','cam1');"
                             b"setTimeout(()=>window.close(),4000)</script>"
                             if H.human else b"hi")
    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield H, f"http://127.0.0.1:{s.server_address[1]}/webapp/viewer/"
    s.shutdown()


@pytest.mark.skipif(os.name == "nt" or not os.environ.get("DISPLAY") or shutil.which("true") is None, reason="창을 띄울 화면이 없음(xvfb-run 으로)")
def test_with_a_real_browser_the_session_survives_closing_the_window(tmp_path, monkeypatch, fake_alfred):
    import subprocess
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as p:
        exe = Path(p.chromium.executable_path)
    if not exe.exists():
        pytest.skip("Chromium 없음")
    H, url = fake_alfred
    monkeypatch.setattr(V, "exe_path", lambda b: exe)
    monkeypatch.setitem(V.BROWSERS["chrome"], "channel", None)
    monkeypatch.setattr(V, "pick_browser", lambda *a: "chrome")
    monkeypatch.setattr(V, "SESSION_DOMAINS", ("127.0.0.1",))
    monkeypatch.setattr(V._filter_state, "__defaults__", (("127.0.0.1",),))
    monkeypatch.setattr(L.identity, "ALFRED_ORIGIN_NEEDLE", "127.0.0.1")
    monkeypatch.setattr(L, "GIVE_UP_SEC", 3)
    real = subprocess.Popen

    def person(args, **kw):                                      # 로그인하고 창을 닫는 사람
        H.human = True
        proc = real([args[0], "--no-sandbox", *args[1:]], **kw)

        return proc
    monkeypatch.setattr(L.by_hand, "__kwdefaults__", {**L.by_hand.__kwdefaults__, "popen": person})
    state = tmp_path / "alfred_session.json"
    state.write_text("old", encoding="utf-8")
    want = L.Want(url, "me@a.b", "cam1")
    kept = L.by_hand

    def then_leave(*a, **kw):
        kept(*a, **kw)
        H.human = False
    monkeypatch.setattr(L, "by_hand", then_leave)
    assert L.run(want, state, source="own") == 0
    got = json.loads(state.read_text(encoding="utf-8"))
    assert [c["name"] for c in got["cookies"]] == ["sid"]         # 창을 닫으면 끝나는 쿠키도 남음
    assert L.run(want, state) == 0                                 # 사람 없이 전용 폴더에서 바로
    # 평소 브라우저에서 복사해 가져오기(이 폴더를 평소 폴더로 삼아)
    monkeypatch.setattr(V, "user_data_dir", lambda b="chrome": tmp_path / L.OWN / "chrome")
    assert L.run(want, state, source="usual", copy=True, wait=5) == 0
