"""관리 서버의 HTTPS: 인증서 받기·갱신·물러나기, 켜 둔 채 바꾸기, http 로 온 사람 보내기."""

from __future__ import annotations

import http.client
import json
import shutil
import socket
import ssl
import subprocess
import threading
import time
from types import SimpleNamespace as NS

import pytest

from syncnote.admin_server import cert, channel, link, server, web

NAME = "pc.tail0.ts.net"
pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl 없음")


def issue(crt, key, name=NAME, days=90):
    """시험용 인증서."""
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(key),
                    "-out", str(crt), "-days", str(days), "-subj", "/CN=x", "-addext", f"subjectAltName=DNS:{name}"],
                   check=True, capture_output=True)


def giving(name=NAME, days=90):
    def ask(crt, key, _name):
        ask.n += 1
        issue(crt, key, name, days)
        return ""
    ask.n = 0
    return ask


def refuse(text="500: your Tailscale account does not support getting TLS certs"):
    return lambda *a: text


def test_a_good_certificate_is_kept_and_an_old_one_renewed(tmp_path):
    ask = giving()
    assert cert.ensure(NAME, tmp_path, ask=ask) == cert.Got(True, renewed=True)
    first = (tmp_path / "server.crt").read_bytes()
    assert cert.ensure(NAME, tmp_path, ask=ask) == cert.Got(True) and ask.n == 1
    later = lambda: time.time() + 65 * 86400  # noqa: E731 — 25일 남음
    assert cert.ensure(NAME, tmp_path, ask=giving(days=170), now=later).renewed
    assert (tmp_path / "server.crt").read_bytes() != first
    assert sorted(p.name for p in tmp_path.iterdir()) == ["server.crt", "server.key"]


def test_a_failed_renewal_keeps_what_still_works(tmp_path):
    cert.ensure(NAME, tmp_path, ask=giving())
    was = [(tmp_path / f"server.{x}").read_bytes() for x in ("crt", "key")]
    got = cert.ensure(NAME, tmp_path, ask=refuse(), now=lambda: time.time() + 65 * 86400)
    assert got.ok and "HTTPS Certificates" in got.why and "24일" in got.why or "25일" in got.why
    boom = lambda *a: (_ for _ in ()).throw(OSError("끊김"))  # noqa: E731
    assert cert.ensure(NAME, tmp_path, ask=boom, now=lambda: time.time() + 65 * 86400).ok
    assert [(tmp_path / f"server.{x}").read_bytes() for x in ("crt", "key")] == was
    assert not cert.ensure(NAME, tmp_path, ask=refuse(), now=lambda: time.time() + 91 * 86400).ok      # 끝난 것은 안 씀


def test_wrong_name_and_broken_pair_are_not_used(tmp_path):
    cert.ensure(NAME, tmp_path, ask=giving())
    assert not cert.ensure("new." + NAME, tmp_path, ask=refuse()).ok                     # PC 이름이 바뀜
    assert not cert.ensure("new." + NAME, tmp_path, ask=giving()).ok                     # 준 것도 다른 이름
    issue(tmp_path / "x.crt", tmp_path / "server.key")                                   # 짝이 안 맞는 열쇠
    assert not cert.ensure(NAME, tmp_path, ask=refuse()).ok and cert.ensure(NAME, tmp_path, ask=giving()).renewed
    assert not cert.ensure("", tmp_path, ask=refuse()).ok


@pytest.mark.parametrize(("said", "need"), [("does not support getting TLS certs", "login.tailscale.com"), ("Access denied: cert", "계정"),
                                            ("urn:ietf:params:acme:error:rateLimited", "며칠"), ("dial tcp: timeout", "timeout")])
def test_the_reason_says_what_to_do(said, need):
    assert need in cert.explain(said)


# -- http 로 온 사람 -------------------------------------------------------------------
@pytest.fixture
def tls(tmp_path):
    issue(tmp_path / "server.crt", tmp_path / "server.key")
    ctx = web.tls_context(str(tmp_path / "server.crt"), str(tmp_path / "server.key"))
    s = web.make_http("127.0.0.1", 0, lambda r: {"status": 200, "type": "text/plain", "body": b"in"}, ctx, NAME)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1], tmp_path, ctx
    s.shutdown()
    s.server_close()


def trust(d):
    return ssl.create_default_context(cafile=str(d / "server.crt"))


def over(port, d):
    c = http.client.HTTPSConnection(NAME, port, timeout=5, context=trust(d))        # 브라우저처럼 Host 도 이름으로
    c.sock = trust(d).wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=5), server_hostname=NAME)
    return c


def test_plain_http_is_sent_to_our_own_https_address(tls):
    port, d, _ = tls
    for path, want in (("/timetable?a=1", "/timetable?a=1"), ("//evil.example/x", "/"), ("/a%0d%0aX:1", "/")):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.putrequest("GET", path, skip_host=True)
        c.putheader("Host", "evil.example")
        c.endheaders()
        r = c.getresponse()
        assert r.status == 302 and r.headers["Location"] == f"https://{NAME}:{port}{want}" and r.headers["Cache-Control"] == "no-store"
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("POST", "/api/gate/student", b"{}")
    with pytest.raises((http.client.HTTPException, OSError)):                          # 비밀번호가 든 요청은 옮기지 않음
        c.getresponse()
    c = over(port, d)
    c.request("GET", "/")
    assert c.getresponse().read() == b"in"


def test_https_by_ip_is_shown_the_way_and_gives_nothing_away(tls):
    """인증서에는 이름만 있어, IP 로 왔다면 브라우저의 경고를 넘긴 것. 본체에는 아무것도 넘기지 않음."""
    port, d, _ = tls
    want = f"https://{NAME}:{port}"

    def ask(method, path, host, **kw):
        c = over(port, d)
        c.request(method, path, headers={"Host": host, "Origin": f"https://{host}", "Content-Type": "application/json"}, **kw)
        r = c.getresponse()
        return r.status, r.read().decode("utf-8")
    for host in (f"100.64.0.9:{port}", "evil.example", f"{NAME}.evil.example:{port}", f"{NAME}:1"):
        st, page = ask("GET", "/timetable", host)
        assert st == 409 and f'href="{want}"' in page and f'content="1;url={want}"' in page and "evil" not in page
        st, body = ask("POST", "/api/gate/student", host, body='{"id":"1","password":"x"}')
        assert st == 409 and json.loads(body)["error"] == "wrong_address"
    assert ask("GET", "/", f"{NAME.upper()}:{port}") == (200, "in")


def _by_ip(port, d, sni=None):
    ctx = trust(d)
    ctx.check_hostname = False
    return ctx.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=5), server_hostname=sni)


def test_https_by_ip_is_refused_before_the_warning_then_shown(tls, monkeypatch):
    """먼저 https 로 열어 보는 브라우저는 끊기면 http 로 되돌아옴. 직접 적은 사람은 다시 열면 안내를 봄."""
    port, d, _ = tls
    t = [1000.0]
    monkeypatch.setattr(web.time, "monotonic", lambda: t[0])
    for sni in (None, "pc"):
        for _ in range(3):                                                            # 곧바로 되풀이해도 끊김
            with pytest.raises(ssl.SSLError, match="UNRECOGNIZED_NAME"):
                _by_ip(port, d, sni)
            t[0] += 0.5
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", "/timetable")
        assert c.getresponse().headers["Location"] == f"https://{NAME}:{port}/timetable"
        t[0] += 5
    with pytest.raises(ssl.SSLError):                                                 # http 로 돌아왔으면 다시 처음부터
        _by_ip(port, d)
    t[0] += 5
    _by_ip(port, d).close()
    t[0] += web.AGAIN_TO
    with pytest.raises(ssl.SSLError):
        _by_ip(port, d)
    over(port, d).close()                                                             # 이름으로 오면 언제나 됨
    assert server.speaks_https("127.0.0.1", port)


def _free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_an_address_without_the_port_is_sent_on_and_closes_with_the_server(tls):
    _port, _d, ctx = tls
    seen, plain = [], _free()
    s = web.make_http("127.0.0.1", 0, lambda r: seen.append(r), ctx, NAME, plain)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    for path, want in (("/live?a=1", "/live?a=1"), ("//evil.example/x", "/")):
        c = http.client.HTTPConnection("127.0.0.1", plain, timeout=5)
        c.request("GET", path, headers={"Host": "evil.example"})
        r = c.getresponse()
        assert r.status == 302 and r.headers["Location"] == f"https://{NAME}:{s.server_address[1]}{want}"
    c = http.client.HTTPConnection("127.0.0.1", plain, timeout=5)
    c.request("POST", "/api/gate/student", b"{}")
    with pytest.raises((http.client.HTTPException, OSError)):
        c.getresponse()
    s.shutdown()
    s.server_close()
    assert not seen and not server.port_busy("127.0.0.1", plain)                      # 잠글 때 이 문도 닫힘


def test_port_80_in_use_does_not_stop_the_server(tls):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        s = web.make_http("127.0.0.1", 0, lambda r: {}, tls[2], NAME, other.getsockname()[1])
        assert s.side is None
        s.server_close()


def test_someone_who_says_nothing_blocks_nobody(tls):
    port, d, _ = tls
    quiet = [socket.create_connection(("127.0.0.1", port)) for _ in range(5)]
    c = over(port, d)
    c.request("GET", "/")
    assert c.getresponse().status == 200
    [q.close() for q in quiet]


def test_the_separate_web_half_picks_up_a_new_certificate_by_itself(tmp_path):
    chan = channel.Channel(lambda *a: NS(status=200, body=b"in", type="text/plain", cookie="", location="", keep=False))
    chan.start()
    issue(tmp_path / "server.crt", tmp_path / "server.key")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    chan.publish(tmp_path, host="127.0.0.1", port=port, https=True, name=NAME)
    assert json.loads((tmp_path / "web.json").read_text(encoding="utf-8"))["name"] == NAME
    threading.Thread(target=web.main, args=(tmp_path,), kwargs={"wait": 0.05}, daemon=True).start()

    def works():
        try:
            c = over(port, tmp_path)
            c.request("GET", "/")
            return c.getresponse().read() == b"in"
        except (OSError, http.client.HTTPException):
            return False

    def wait():
        end = time.monotonic() + 8
        while time.monotonic() < end:
            if works():
                return True
            time.sleep(0.05)
        return False
    assert wait()
    issue(tmp_path / "server.crt", tmp_path / "server.key")
    assert wait()                                                                       # 새 인증서만 믿는 쪽도 들어감
    chan.close()


# -- 설명란 링크 -----------------------------------------------------------------------
def test_moving_from_http_to_https_is_not_mistaken_for_another_pc(monkeypatch):
    ips = {NAME: "100.64.0.1", "other.tail0.ts.net": "100.64.0.9", "public.tail0.ts.net": "8.8.8.8"}
    monkeypatch.setattr(link.socket, "gethostbyname", lambda h: ips[h])
    monkeypatch.setattr(server, "port_busy", lambda h, p: True)
    mine = f"https://{NAME}:8765"
    see = lambda text, url=mine: link._other_server("관리 서버: " + text, url, "100.64.0.1")  # noqa: E731
    assert see("http://100.64.0.1:8765") == "" and see(mine, "http://100.64.0.1:8765") == ""
    assert see("https://other.tail0.ts.net:8765") and see("http://100.64.0.9:8765")
    assert see("https://public.tail0.ts.net:8765") == "" and see("https://evil.example:8765") == ""


# -- 켜 둔 채 바꾸기 --------------------------------------------------------------------
def test_the_running_server_moves_to_https_and_back(tmp_path, monkeypatch):
    from syncnote.stream import tailnet
    node = NS(running=True, ipv4="127.0.0.1", dns_name=NAME, host_name="pc", backend_state="Running")
    monkeypatch.setattr(tailnet, "find_exe", lambda: "x")
    monkeypatch.setattr(tailnet, "status", lambda _e: NS(**vars(node)))
    monkeypatch.setattr(channel, "installed", lambda: False)
    monkeypatch.setattr(server, "forget_old_key", lambda: None)
    for name in ("Keeper", "Watcher", "Sweeper"):
        monkeypatch.setattr(server, name, lambda *a, **k: NS(start=lambda: None, stop=lambda: None, every=lambda *a: None, run=None, kick=None))
    monkeypatch.setattr(server.console, "Console", lambda *a: NS(start=lambda: None, close=lambda: None))
    links = []
    monkeypatch.setattr(link, "publish", lambda url, *a, **k: (links.append(url), (True, url))[1])
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    d = tmp_path / "state" / "admin_server"
    clock, step = [time.time()], [0]
    say = [refuse()]
    monkeypatch.setattr(cert, "_ask", lambda *a: say[0](*a))
    real = cert.ensure
    monkeypatch.setattr(cert, "ensure", lambda n, p: real(n, p, ask=say[0], now=lambda: clock[0]))

    def nap(_down, _sec):
        step[0] += 1
        assert step[0] < 6
        if step[0] == 1:                                        # 처음: 인증서가 없어 http
            assert links[-1].startswith("http://") and not server.speaks_https("127.0.0.1", port)
            assert "HTTPS Certificates" in link.Status(tmp_path / "state").read()["tls"]
            say[0] = giving()
            clock[0] += cert.RETRY_SEC
        elif step[0] == 2:                                      # 받자마자 https
            assert links[-1] == f"https://{NAME}:{port}" and server.speaks_https("127.0.0.1", port)
            assert link.Status(tmp_path / "state").read()["tls"] == ""
            issue(d / "server.crt", d / "server.key", days=80)  # 다른 창(admin_link.bat)이 갱신해 둠
        elif step[0] == 3:
            c = over(port, d)
            c.request("GET", "/healthz")
            assert c.getresponse().read() == b"ok"
            say[0], clock[0] = refuse(), clock[0] + 95 * 86400
        elif step[0] == 4:                                      # 끝내 만료: 막힌 채 두지 않고 http 로
            assert links[-1].startswith("http://") and not server.speaks_https("127.0.0.1", port)
            node.dns_name = "renamed.tail0.ts.net"

        return False

    monkeypatch.setattr(server, "rest", nap)
    monkeypatch.setattr(server, "time", NS(sleep=lambda _s: None, time=lambda: clock[0]))

    class Cfg(dict):
        data_dir = tmp_path
    assert server.run(Cfg({"github.owner": "o", "github.repo": "r", "admin_server": {"port": port}})) == 0      # 이름이 바뀌면 다시 엶
    assert step[0] == 4 and not server.port_busy("127.0.0.1", port)
