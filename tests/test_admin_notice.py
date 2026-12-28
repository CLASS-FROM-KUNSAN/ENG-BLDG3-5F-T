"""잠김 안내판: 무엇을 보내도 같은 글 한 장이고, 혼자 돌고, 잠금이 풀리면 비켜 주는가."""

from __future__ import annotations

import ast
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from syncnote.admin_server import board, notice

FILE = Path(notice.__file__)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def talk(port, data: bytes, *, tls=False) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        if tls:
            s = ssl._create_unverified_context().wrap_socket(s)  # noqa: S323
        s.sendall(data)
        out = b""
        while got := s.recv(65536):
            out += got
        return out


def until(cond, sec=10):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def sign(tmp_path):
    lock, port = tmp_path / "LOCK", free_port()
    lock.write_text("x", encoding="utf-8")
    t = threading.Thread(target=notice.run, args=("127.0.0.1", port, str(lock)), kwargs={"why": "auto", "since": 1_800_000_000}, daemon=True)
    t.start()
    assert until(lambda: board.here("127.0.0.1", port))
    yield NS(port=port, lock=lock, t=t)
    lock.unlink(missing_ok=True)
    t.join(5)


@pytest.mark.parametrize("req", [
    b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", b"GET /settings?x=1 HTTP/1.1\r\nHost: evil\r\nCookie: sid=abc\r\n\r\n",
    b"POST /api/control HTTP/1.1\r\nContent-Length: 20\r\n\r\n" + b"a" * 20, b"POST /api/gate/quick HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n",
    b"PUT /../../config.toml HTTP/1.1\r\n\r\n", b"DELETE / HTTP/1.1\r\n\r\n", b"OPTIONS * HTTP/1.1\r\n\r\n", b"GET /healthz HTTP/1.0\r\n\r\n",
    b"\x00\xff\xfe garbage\r\n\r\n", b"A" * 20000, b"GET / HTTP/1.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n",
    b"GET / HTTP/1.1\r\n\r\nGET /second HTTP/1.1\r\n\r\n"])
def test_every_request_gets_the_same_bytes(sign, req):
    assert talk(sign.port, req) == notice.answer("auto", 1_800_000_000)


def test_there_is_nothing_to_press_type_or_follow():
    tags, attrs = set(), set()

    class P(HTMLParser):
        def handle_starttag(self, tag, at):
            tags.add(tag)
            attrs.update(k for k, _ in at)
    for why in notice.WHY:
        P().feed(notice.page(why, 1).decode())
    assert tags <= {"html", "head", "meta", "title", "style", "body", "main", "h1", "h2", "p", "code"}
    assert attrs <= {"lang", "charset", "name", "content", "class"}
    head = notice.answer().partition(b"\r\n\r\n")[0].decode()
    assert "default-src 'none'" in head and "form-action 'none'" in head and "script-src" not in head and "Set-Cookie" not in head
    assert head.startswith("HTTP/1.1 503") and "no-store" in head


def test_it_reads_nothing_of_ours():
    tree = ast.parse(FILE.read_text(encoding="utf-8"))
    mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | {
        (n.module or ".").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert mods <= set(sys.stdlib_module_names) and "subprocess" not in mods
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level]
    calls = {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "") for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not calls & {"open", "read_text", "read_bytes", "write_text", "write_bytes", "unlink", "eval", "exec", "system"}


def test_the_page_tells_no_details(tmp_path):
    seen = []
    b = board.Board("127.0.0.1", free_port(), tmp_path / "L", lambda: ("", ""), popen=lambda argv, **k: seen.append((argv, k)) or NS(poll=lambda: None))
    b.show({"reason": "conn_not_web", "detail": "비밀 사유 100.64.0.9", "at": 5, "by": "core"})
    b.show({"reason": "user_lock"})
    argv, k = seen[0]
    assert len(seen) == 1 and argv[argv.index("--why") + 1] == "auto" and "비밀" not in " ".join(argv) and "conn_not_web" not in argv
    assert argv[1:3] == ["-I", "-S"] and k["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize(("lock", "why", "since"), [
    ({"reason": "user_lock", "at": 7}, "person", "7"), ({"reason": "unreadable"}, "unknown", "0"), ({"at": "x; rm", "reason": "z"}, "auto", "0")])
def test_the_lock_file_cannot_put_words_on_the_page(tmp_path, lock, why, since):
    seen = []
    board.Board("127.0.0.1", free_port(), tmp_path / "L", lambda: ("", ""), popen=lambda argv, **k: seen.append(argv)).show(lock)
    a = seen[0]
    assert (a[a.index("--why") + 1], a[a.index("--since") + 1]) == (why, since)


def test_tokens_in_the_environment_do_not_go_along(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("SYNCNOTE_ADMIN_TOTP", "t")
    seen = []
    board.Board("127.0.0.1", free_port(), tmp_path / "L", lambda: ("", ""), popen=lambda argv, **k: seen.append(k)).show({"reason": "x"})
    assert not {x.upper() for x in seen[0]["env"]} - {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TZ"}


def test_a_slow_or_silent_crowd_does_not_stop_it(sign):
    quiet = [socket.create_connection(("127.0.0.1", sign.port), timeout=5) for _ in range(notice.MAX_CONN - 2)]
    quiet[0].sendall(b"GET / HT")
    try:
        assert talk(sign.port, b"GET / HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 503")
    finally:
        [s.close() for s in quiet]


def test_it_waits_for_the_port_and_gives_it_back(tmp_path):
    lock, port = tmp_path / "LOCK", free_port()
    lock.write_text("x", encoding="utf-8")
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        s.listen()
        t = threading.Thread(target=notice.run, args=("127.0.0.1", port, str(lock)), daemon=True)
        t.start()
        time.sleep(0.5)
        assert t.is_alive()
    assert until(lambda: board.here("127.0.0.1", port))
    lock.unlink()
    board.Board("127.0.0.1", port, lock, lambda: ("", "")).leave()
    t.join(5)
    assert not t.is_alive() and not board.here("127.0.0.1", port)


def test_the_file_runs_alone_from_anywhere(tmp_path):
    """저장소 밖으로 이 파일만 옮겨도 돎."""
    alone, lock, port = tmp_path / "x" / "notice.py", tmp_path / "LOCK", free_port()
    alone.parent.mkdir()
    alone.write_bytes(FILE.read_bytes())
    lock.write_text("x", encoding="utf-8")
    p = subprocess.Popen([sys.executable, "-I", "-S", str(alone), "--host", "127.0.0.1", "--port", str(port), "--until", str(lock)],
                         env={k: v for k, v in os.environ.items() if k.upper() == "SYSTEMROOT"}, cwd=tmp_path)
    try:
        assert until(lambda: board.here("127.0.0.1", port))
        lock.unlink()
        assert p.wait(10) == 0
    finally:
        p.kill()


def test_https_and_http_on_the_same_port(tmp_path):
    pytest.importorskip("cryptography", reason="cryptography 미설치(CI 는 최소 패키지만 설치)")
    from test_admin_https import issue
    crt, key, lock, port = tmp_path / "c", tmp_path / "k", tmp_path / "LOCK", free_port()
    issue(crt, key, days=80)
    lock.write_text("x", encoding="utf-8")
    t = threading.Thread(target=notice.run, args=("127.0.0.1", port, str(lock)), kwargs={"crt": str(crt), "key": str(key)}, daemon=True)
    t.start()
    assert until(lambda: board.here("127.0.0.1", port))
    req = b"POST /api/control HTTP/1.1\r\nContent-Length: 3\r\n\r\nabc"
    assert talk(port, req, tls=True) == talk(port, req) == notice.answer()
    lock.unlink()
    t.join(5)


def test_an_ordinary_server_is_not_mistaken_for_the_notice():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()

        def one():
            c, _ = s.accept()
            c.recv(100)
            c.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            c.close()
        threading.Thread(target=one, daemon=True).start()
        assert not board.here("127.0.0.1", s.getsockname()[1])
    assert not board.here("127.0.0.1", free_port())


def test_the_browser_waits_for_the_notice():
    js = (FILE.parent / "static" / "net.js").read_text(encoding="utf-8")
    assert re.search(r'error==="lockdown"&&!self\.hold\(\)\)return self\.locked\(\)', js) and '"X-Sync-Note")==="notice"' in js
    assert "net.locked()" in (FILE.parent / "static" / "home.js").read_text(encoding="utf-8")
