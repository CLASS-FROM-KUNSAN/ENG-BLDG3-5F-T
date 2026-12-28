"""자동 업데이트를 받으면 관리 서버가 스스로 다시 켜지는가."""

from __future__ import annotations

import socket
import time
from types import SimpleNamespace as NS

import pytest

from syncnote.admin_server import apps, link, server


def test_only_settled_changes_count():
    now = [("a", 0.0)]
    u = server.Updated(lambda: now[0])
    assert not u.ready(1000)
    now[0] = ("b", 990.0)
    assert not u.ready(1000) and u.ready(1021)              # 받는 중에는 기다림
    now[0] = ("a", 990.0)
    assert not u.ready(2000)                                # 되돌렸으면 그대로


def test_the_stamp_follows_loaded_code_and_pages(tmp_path):
    import os
    page = server.Path(server.__file__).with_name("static") / "alfred.html"
    st, was = page.stat(), server.code_stamp()[0]
    assert was == server.code_stamp()[0]
    try:
        os.utime(page, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        assert server.code_stamp()[0] != was
    finally:
        os.utime(page, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert server.code_stamp()[0] == was


@pytest.mark.parametrize("busy", [False, True])
def test_the_server_closes_and_asks_to_be_started_again(tmp_path, monkeypatch, busy):
    node = NS(running=True, ipv4="127.0.0.1", dns_name="", host_name="pc", backend_state="Running")
    monkeypatch.setattr("syncnote.stream.tailnet.find_exe", lambda: "x")
    monkeypatch.setattr("syncnote.stream.tailnet.status", lambda _e: node)
    monkeypatch.setattr(link, "publish", lambda *a, **k: (True, "ok"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    asked, naps, doing = [], [], [busy]
    monkeypatch.setattr(server, "start_again", lambda: asked.append(server.port_busy("127.0.0.1", port)))
    monkeypatch.setattr(apps.AlfredRunner, "busy", property(lambda _s: doing[0]))
    seen = [("a", 0.0)]
    monkeypatch.setattr(server, "Updated", lambda: real(lambda: seen[0]))

    def nap(_sec):
        naps.append(1)
        assert len(naps) < 5
        seen[0] = ("b", 0.0)
        if len(naps) == 3:
            doing[0] = False
    monkeypatch.setattr(server, "time", NS(sleep=nap, time=time.time))

    class Cfg(dict):
        data_dir = tmp_path
    assert server.run(Cfg({"github.owner": "o", "github.repo": "r", "admin_server": {"port": port, "https": False}})) == 0
    assert len(asked) == 1 and len(naps) == (3 if busy else 1)      # 작업이 도는 중이면 끝난 뒤에
    assert not server.port_busy("127.0.0.1", port)


real = server.Updated
