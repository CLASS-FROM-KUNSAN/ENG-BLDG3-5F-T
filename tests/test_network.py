"""느린 회선: 관리 서버와 중계가 연결을 이어 쓰고, 같은 것을 다시 보내지 않고, 밀리면 지금 것으로 건너뛰는지."""

from __future__ import annotations

import gzip
import http.client
import json
import re
import socket
import threading
import time
from dataclasses import replace

import pytest

from syncnote.admin_server import checks, core, web
from syncnote.admin_server.gate import Gatekeeper
from syncnote.admin_server.server import make_server
from syncnote.stream import hub, screen


@pytest.fixture
def admin():
    s = make_server("127.0.0.1", 0, label="PC", gatekeeper=Gatekeeper(),
                    device_check=lambda ip, fresh: checks.DeviceResult(True, ip, name="폰"),
                    student_check=lambda i, p: True, pc_check=lambda u, p: (True, u))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def ask(c, path, method="GET", body=None, **h):
    c.request(method, path, body, {k.replace("_", "-"): v for k, v in h.items()})
    r = c.getresponse()
    return r, r.read()


def test_one_connection_carries_many_requests(admin):
    c = http.client.HTTPConnection(*admin.server_address, timeout=5)
    ask(c, "/")
    sock = c.sock
    for path in ("/static/ui.css", "/api/gate", "/nothing", "/healthz", "/favicon.ico"):
        r, _ = ask(c, path)
        assert r.version == 11 and not r.will_close, path
    r, body = ask(c, "/static/ui.css", "HEAD")
    assert not body and int(r.headers["Content-Length"]) > 1000
    host = "{}:{}".format(*admin.server_address)
    r, _ = ask(c, "/api/gate/logout", "POST", "{}", Content_Type="application/json", Origin=f"http://{host}")
    assert r.status == 200 and c.sock is sock


@pytest.mark.parametrize("head", ["GET /healthz HTTP/1.1\r\nHost: a\r\nContent-Length: %d\r\n\r\n",
                                  "POST /api/gate/logout HTTP/1.1\r\nHost: a\r\nContent-Length: %d\r\n\r\n",
                                  "POST /api/gate/logout HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\nX: %d\r\n\r\n",
                                  "POST /api/gate/logout HTTP/1.1\r\nHost: a\r\nContent-Length: x%d\r\n\r\n"])
def test_an_unread_body_is_never_taken_for_the_next_request(admin, head):
    hidden = b"GET /api/overview HTTP/1.1\r\nHost: a\r\n\r\n"
    with socket.create_connection(admin.server_address, timeout=5) as s:
        s.sendall((head % len(hidden)).encode() + hidden)
        got = b""
        try:
            while data := s.recv(65536):
                got += data
        except ConnectionResetError:
            pass
    assert got.count(b"HTTP/1.1 ") == 1 and b"Connection: close" in got


def test_closing_the_server_ends_open_connections(admin):
    c = http.client.HTTPConnection(*admin.server_address, timeout=5)
    ask(c, "/healthz")
    admin.shutdown()
    admin.server_close()
    with pytest.raises((http.client.HTTPException, OSError)):
        ask(c, "/healthz")


def test_a_dead_core_does_not_pin_the_connection():
    def down(req):
        raise web.CoreDown("시험")
    s = web.make_http("127.0.0.1", 0, down)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        r, _ = ask(http.client.HTTPConnection(*s.server_address, timeout=5), "/")
        assert r.status == 503 and r.will_close
    finally:
        s.shutdown()
        s.server_close()


def test_files_are_kept_by_content_and_pages_are_not(admin, monkeypatch):
    c = http.client.HTTPConnection(*admin.server_address, timeout=5)
    r, page = ask(c, "/")
    urls = re.findall(r'"(/static/[^"]+)"', page.decode())
    assert r.headers["Cache-Control"] == "no-store" and len(urls) == 7          # 게이트 화면의 css 2 · js 5(passkey.js 포함)
    for u in urls:
        r, _ = ask(c, u)
        assert r.status == 200 and r.headers["Cache-Control"] == web.KEEP, u
    for u in (urls[0].split("?")[0], urls[0] + "0", "/api/gate"):          # 해시가 없거나 다르면 갖고 있지 않게
        assert ask(c, u)[0].headers["Cache-Control"] == "no-store", u
    real = core._static
    monkeypatch.setattr(core, "_static", lambda n: real(n) + b"/**/")
    assert not set(urls) & set(re.findall(r'"(/static/[^"]+)"', ask(c, "/")[1].decode()))


def test_text_is_compressed_only_for_those_who_ask(admin):
    c = http.client.HTTPConnection(*admin.server_address, timeout=5)
    plain = ask(c, "/static/ui.css")[1]
    r, small = ask(c, "/static/ui.css", Accept_Encoding="br, gzip")
    assert r.headers["Content-Encoding"] == "gzip" and gzip.decompress(small) == plain and len(small) < len(plain) / 2
    r, same = ask(c, "/static/ui.css", Accept_Encoding="gzip;q=0")
    assert "Content-Encoding" not in r.headers and same == plain and r.headers["Vary"] == "Accept-Encoding"
    assert "Content-Encoding" not in ask(c, "/healthz", Accept_Encoding="gzip")[0].headers


# -- 중계 ---------------------------------------------------------------------------
def test_a_new_listener_gets_the_last_seconds_at_once(monkeypatch):
    monkeypatch.setattr(hub, "BURST", 0.2)
    h = hub.Hub()
    h.publish(b"old")
    time.sleep(0.25)
    h.publish(b"a")
    h.publish(b"b")
    who = h.join("x")
    h.publish(b"c")
    assert (who.get(), who.get()) == (b"ab", b"c")


def test_a_late_listener_jumps_to_now_but_never_past_the_end(monkeypatch):
    monkeypatch.setattr(hub, "LAG", 0.05)
    h = hub.Hub()
    who = h.join("x")
    for i in range(20):
        h.publish(b"%d" % i)
    time.sleep(0.1)
    h.publish(b"now")
    assert who.get() == b"now" and who.skipped == 20
    h.publish(b"last")
    h.close()
    time.sleep(0.1)
    assert who.get() is None                                    # 밀린 것 뒤의 끝도 놓치지 않음


def wait(cond, sec=3.0):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def fake():
    """실제 ffmpeg 대신 너비가 적힌 그림을 내는 화면."""
    import sys
    code = ("import sys,time\nn=0\nwhile 1:\n n+=1\n"
            " sys.stdout.buffer.write(b'\\xff\\xd8w%d-%%d'%%n+b'\\xff\\xd9');sys.stdout.buffer.flush();time.sleep(.02)")
    return screen.Screen(screen.ScreenSettings(enabled=True), linger=0.1,
                         build=lambda s: [sys.executable, "-c", code % s.width])


def until(view, mark):
    return wait(lambda: mark in view.next(0.1)[1])


def test_only_the_slow_viewer_moves_to_small_pictures_and_comes_back(monkeypatch):
    monkeypatch.setattr(screen, "TRY_BIG", (0.3, 1.0))
    s = fake()
    fast, slow = s.watch(), s.watch()
    assert until(fast, b"w1280") and until(slow, b"w1280")
    for _ in range(screen.SLOW_MAX):
        slow.took(screen.SLOW + 1)
    assert until(slow, b"w640") and until(fast, b"w1280") and s.viewers == 2
    assert until(slow, b"w1280") and wait(lambda: not s.small().running)       # 다시 크게, 작은 쪽은 꺼짐
    for _ in range(screen.SLOW_MAX):
        slow.took(screen.SLOW + 1)
    assert slow._wait == 0.6                                                    # 또 느리면 더 오래 있다가 해 봄
    fast.close()
    assert wait(lambda: not s.running)                                          # 작은 그림만 보는 동안 큰 것은 쉼
    slow.close()
    assert s.viewers == 0 and s.small().viewers == 0 and s._resting == 0
    s.close()


def test_small_pictures_that_cannot_start_leave_the_viewer_on_the_big_ones():
    s = fake()
    good, s.build = s.build, lambda x: ["/없는-프로그램"] if x.width == 640 else good(x)
    v = s.watch()
    assert until(v, b"w1280")
    for _ in range(screen.SLOW_MAX):
        v.took(9)
    assert v.now is s.small() and until(v, b"w1280") and v.now is s
    for _ in range(screen.SLOW_MAX):
        v.took(9)
    assert v.now is s
    v.close()
    s.close()


def test_small_settings_never_exceed_the_owners():
    s = screen.Screen(screen.ScreenSettings(width=320, fps=1, quality=20)).small().settings
    assert (s.width, s.fps, s.quality) == (320, 1, 20)
    assert screen.Screen(replace(screen.ScreenSettings(), width=0)).small().settings.width == 640


def test_a_still_screen_is_not_sent_again_and_again(monkeypatch):
    import test_stream_login as T
    pic = screen.SOI + b"x" * 500 + screen.EOI
    s = screen.Screen(screen.ScreenSettings())
    s._seq, s._frame, s._wake = 1, pic, lambda: None
    w = T.Web(scr=s)
    try:
        r = w.req("GET", "/screen", Cookie=w.enter())
        assert r.read(100)
        r.fp.raw._sock.settimeout(2.5)
        with pytest.raises(TimeoutError):
            r.read()
        assert s.viewers == 1
        r.close()
        assert wait(lambda: s.viewers == 0)                    # 보낼 것이 없어도 나간 것을 바로 앎
    finally:
        s.close()
        w.close()


def test_stream_pages_share_the_connection_and_are_compressed():
    import test_stream_login as T
    w = T.Web()
    try:
        c = http.client.HTTPConnection("127.0.0.1", w.port, timeout=5)
        jar = w.enter()
        r, page = ask(c, "/", Cookie=jar, Accept_Encoding="gzip")
        sock = c.sock
        assert r.headers["Content-Encoding"] == "gzip" and b"<audio" in gzip.decompress(page)
        r, st = ask(c, "/status", Cookie=jar)
        assert json.loads(st)["codec"] == "mp3" and c.sock is sock
        assert ask(c, "/nope", "POST", "x" * 10)[0].will_close   # 읽지 않은 본문이 남으면 끊음
    finally:
        w.close()
