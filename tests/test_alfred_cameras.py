"""카메라 목록 읽기 · 고르기 · 적용(alfred/cameras.py)과 신원 게이트. 값은 모두 가짜."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from syncnote.alfred import cameras as C
from syncnote.alfred import identity as I
from syncnote.alfred import login, viewer

UID, VIEWER = "u-1/가", "ivuu31WebViewerABCDEF010000"
LIST = {"devices": [{"jid": "u-1/ivuu31CamA", "label": "앞문", "device": "SM-A"}, {"jid": "u-1/ivuu31CamB", "label": "뒷문", "device": "SM-B"},
                    {"jid": "u-1/ivuu31CamC", "label": "뒷문", "device": "SM-C"}, {"label": "ID 없음"}, "이상한 것"]}
TOML = '# 메모\n[alfred]\nenabled = true   # 켬\nexpect_account = ""\n'


def session(email="tester@example.com", uid=UID, origin="https://alfred.camera"):
    ls = {"fc.email": email, "rc.appUserId": "app-user-0001", "ac.viewer.device.resource": VIEWER,
          I.AUTH_KEY: json.dumps({"auth": {"uid": uid, "email": email, "firebaseUid": "f"}})}
    return {"cookies": [], "origins": [{"origin": origin, "localStorage": [{"name": k, "value": v} for k, v in ls.items()]}]}


@pytest.fixture
def pc(tmp_path):
    s, t = tmp_path / "alfred_session.json", tmp_path / "config.toml"
    s.write_text(json.dumps(session()), encoding="utf-8")
    t.write_text(TOML, encoding="utf-8")
    (tmp_path / C.FILE).write_text(json.dumps({"at": 1.0, "uid": UID, "email": "tester@example.com", "cameras": C.parse(LIST)}), encoding="utf-8")
    return s, t


def test_reading_the_list_the_viewer_gets():
    rows = C.parse(LIST)
    assert [(r["name"], r["model"]) for r in rows] == [("앞문", "SM-A"), ("뒷문", "SM-B"), ("뒷문", "SM-C")]
    assert C.parse({"devices": []}) == [] == C.parse({"x": 1}) == C.parse(None)
    assert C.is_list("https://api.my-alfred.com/v2.5/device/camera?ctype=3") and not C.is_list("https://x/v2.5/camera/1/status")


def test_what_the_screens_get_has_no_real_ids(pc):
    s, _t = pc
    o = C.options(s, "", "")
    text = json.dumps(o, ensure_ascii=False)
    assert not any(x in text for x in ("ivuu31Cam", "tester@", "app-user-0001", UID)) and "te…@example.com" in text
    assert o["read"] and len({c["text"] for c in o["cameras"]}) == 3            # 이름이 같으면 구분할 말을 붙임
    assert "tester@example.com" in json.dumps(C.options(s, "", "", full=True))      # 이 PC 의 창에서는 그대로


def test_applying_writes_only_two_lines_and_points_the_session_at_the_camera(pc):
    s, t = pc
    o = C.options(s, "", "")
    assert C.apply(t, s, o["accounts"][0]["key"], o["cameras"][1]["key"]) == "뒷문"
    assert t.read_text(encoding="utf-8") == ('# 메모\n[alfred]\nenabled = true   # 켬\nexpect_account = "tester@example.com"\n'
                                             'expect_device = "u-1/ivuu31CamB"\n')
    who = I.session_identity(s)
    assert who.camera == "u-1/ivuu31CamB" and who.device == VIEWER
    ls = {i["name"]: i["value"] for i in json.loads(s.read_text(encoding="utf-8"))["origins"][0]["localStorage"]}
    # 웹뷰어가 읽는 이름과 모양 그대로(encodeURIComponent)
    assert ls["ac.viewer.ui.dashboard_layout"] == "1"
    assert json.loads(ls["ac.viewer.ui.dashboard_tile_order.u-1%2F%EA%B0%80"]) == {"mode": "custom", "customIds": ["u-1/ivuu31CamB"]}
    assert I.verify(who, expect_account="TESTER@example.com", expect_device="u-1/ivuu31CamB") == []
    done = C.options(s, "tester@example.com", "u-1/ivuu31CamB")
    assert done["applied"] and done["camera"] == o["cameras"][1]["key"]


def test_only_what_was_read_can_be_applied(pc):
    s, t = pc
    o = C.options(s, "", "")
    for a, c in (("", o["cameras"][0]["key"]), (o["accounts"][0]["key"], "u-1/ivuu31CamA"), (o["accounts"][0]["key"], C.key("다른 카메라"))):
        with pytest.raises(C.Failed):
            C.apply(t, s, a, c)
    assert t.read_text(encoding="utf-8") == TOML


def test_a_list_from_another_account_is_not_offered(pc):
    s, _t = pc
    s.write_text(json.dumps(session("other@example.com", "u-2")), encoding="utf-8")
    o = C.options(s, "", "")
    assert not o["read"] and o["cameras"] == []


def test_the_gate_compares_the_camera_not_the_browser():
    plain = I.of_state(session())
    assert "카메라" in I.verify(plain, expect_device="u-1/ivuu31CamA")[0]             # 고른 적 없으면 통과 못 함
    assert I.verify(plain, expect_device=VIEWER) == []                              # 예전 설정은 당장 막지 않음(경고만)
    assert "브라우저의 ID" in I.verify(plain, expect_device=VIEWER.replace("ABC", "FFF"))[0]
    assert I.is_viewer_id("u-1/" + VIEWER) and not I.is_viewer_id("u-1/ivuu31CamA")
    st = session()
    assert I.choose(st, "x") and I.of_state(st).camera == "x"
    st["origins"][0]["localStorage"] = [i | {"value": "4"} if i["name"] == I.LAYOUT_KEY else i for i in st["origins"][0]["localStorage"]]
    assert I.of_state(st).camera == ""                                             # 여러 대를 띄우는 배치면 고른 것이 아님
    assert not I.choose({"origins": []}, "x")


def test_after_a_new_login_the_same_camera_is_kept(pc, monkeypatch):
    s, _t = pc
    monkeypatch.setattr(C, "scan", lambda p, url: C.parse(LIST))
    said = []
    C.after_login(s, url="", device="u-1/ivuu31CamA", say=said.append)
    assert I.session_identity(s).camera == "u-1/ivuu31CamA" and "카메라 3대" in " ".join(said)
    monkeypatch.setattr(C, "scan", lambda p, url: (_ for _ in ()).throw(C.Failed("안 됨")))
    C.after_login(s, url="", device="", say=said.append)                            # 실패해도 예외 없이 알리기만
    assert "안 됨" in said[-1]


def test_the_cloud_gets_the_new_expectations_too(monkeypatch):
    calls = []
    monkeypatch.setattr(viewer.subprocess, "run", lambda cmd, **k: calls.append((cmd, k["input"])))
    viewer.expect_to_secrets("a@b.c", "u/cam", repo="o/r")
    assert [c[0][3] for c in calls] == [I.ENV_ACCOUNT, I.ENV_DEVICE] and [c[1] for c in calls] == ["a@b.c", "u/cam"]
    assert not any("a@b.c" in c[0] or "u/cam" in c[0] for c in calls)               # 값은 명령줄에 안 남음
    calls.clear()
    viewer.expect_to_secrets("", "", repo="o/r")
    assert calls == []


# ── 진짜 브라우저로: 가짜 웹뷰어가 스스로 부르는 응답을 옆에서 읽음 ──────────────
PAGE = """<!doctype html><title>v</title><script>
const auth=JSON.parse(localStorage.getItem('ALFRED_WEB_VIEWER_SETTINGS')||'{}').auth;
if(!auth)location.href='/webapp/viewer/login';
else setTimeout(async()=>{const d=await(await fetch('/v2.5/device/camera?ctype=3')).json();
 const o=JSON.parse(localStorage.getItem('ac.viewer.ui.dashboard_tile_order.'+encodeURIComponent(auth.uid))||'{}');
 const pick=(o.customIds||[]).find(i=>d.devices.some(c=>c.jid===i));document.title=pick||(d.devices[0]||{}).jid||'none'},300);
</script><canvas width=700 height=1200></canvas>"""


@pytest.fixture
def site():
    pytest.importorskip("playwright.sync_api")

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            js = self.path.startswith("/v2.5/")
            body = (json.dumps(LIST) if js else "로그인" if "login" in self.path else PAGE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json" if js else "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://alfred.camera.localhost:{srv.server_address[1]}"
    srv.shutdown()


def test_scan_in_a_real_browser(site, tmp_path):
    s = tmp_path / "alfred_session.json"
    s.write_text(json.dumps(session(origin=site)), encoding="utf-8")
    before = s.read_bytes()
    try:
        rows = C.scan(s, url=site + "/webapp/viewer/", wait=15)
    except C.Failed as exc:
        if "브라우저를 열지" in str(exc) or "Executable" in str(exc):
            pytest.skip("브라우저 없음")
        raise
    assert [r["name"] for r in rows] == ["앞문", "뒷문", "뒷문"] and C.options(s, "", "")["read"]
    assert s.read_bytes() == before                         # 로그인 토큰이 없는 상태로는 세션을 덮어쓰지 않음
    # 고른 뒤 같은 세션을 새 브라우저로 열면 그 카메라가 뜸
    C.put_in_session(s, "u-1/ivuu31CamB")
    with viewer._sync_playwright() as pw:
        b = C._open(pw, True)
        page = b.new_context(storage_state=str(s)).new_page()
        page.goto(site + "/webapp/viewer/")
        page.wait_for_function("document.title!=='v'")
        assert page.title() == "u-1/ivuu31CamB"
        b.close()
    # 고른 카메라가 계정에서 사라졌으면 다른 카메라를 보여 주지 않고 닫음
    C.put_in_session(s, "u-1/gone")
    with pytest.raises(RuntimeError, match="계정에 없어"):
        viewer.open_live_view(url=site + "/webapp/viewer/", state_path=s, keep_sec=2, headless=True)


def test_a_session_that_is_logged_out_says_so(site, tmp_path):
    s = tmp_path / "alfred_session.json"
    s.write_text(json.dumps({"cookies": [], "origins": []}), encoding="utf-8")
    with pytest.raises(C.Failed, match="풀렸습니다|브라우저를 열지"):
        C.scan(s, url=site + "/webapp/viewer/", wait=15)


def test_login_no_longer_needs_the_camera():
    w = login.Want("https://alfred.camera/webapp/viewer/", "tester@example.com")
    assert w.problem(session(), "https://alfred.camera/webapp/viewer/") == ""
