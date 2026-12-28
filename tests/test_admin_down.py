"""잠기면 관리 서버를 정말로 내리는가: 포트가 닫히고, 프로세스가 끝나고, 새 프로세스는 풀릴 때까지 문을 열지 않음."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from syncnote.admin_server import apps, control, guard, link, server, unlock

ROOT = Path(__file__).resolve().parents[1]
KEY = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


def until(cond, sec=20):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """server.run 을 실제로 돌림(Tailscale 과 GitHub 만 가짜)."""
    node = NS(running=True, ipv4="127.0.0.1", dns_name="", host_name="pc", backend_state="Running")
    monkeypatch.setattr("syncnote.stream.tailnet.find_exe", lambda: "x")
    monkeypatch.setattr("syncnote.stream.tailnet.status", lambda _e: node)
    monkeypatch.setenv("SYNCNOTE_ADMIN_TOTP", KEY)
    monkeypatch.setattr(guard, "TICK_SEC", 0.1)
    links, again, told, jobs = [], [], [], []
    monkeypatch.setattr(link, "publish", lambda *a, **k: links.append(1) or (True, "ok"))
    monkeypatch.setattr(server, "start_again", lambda: again.append(1))
    monkeypatch.setattr(server, "Notifier", lambda *a, **k: lambda kind, text, **kw: told.append((kind, text)))
    monkeypatch.setattr(apps.AlfredRunner, "stop", lambda _s: jobs.append("stop"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    class Cfg(dict):
        data_dir = tmp_path
    from syncnote.paths import Layout
    c = control.Control(Layout(tmp_path).state)
    x = NS(c=c, port=port, links=links, again=again, told=told, jobs=jobs, rc=[])

    def start():
        t = threading.Thread(target=lambda: x.rc.append(server.run(Cfg({"github.owner": "o", "github.repo": "r",
                                                                        "admin_server": {"port": port, "https": False}}))), daemon=True)
        t.start()
        return t
    x.start, x.listening = start, lambda: server.port_busy("127.0.0.1", port)
    return x


def test_a_lockdown_takes_the_whole_server_down_and_it_comes_back_shut(pc):
    t = pc.start()
    assert until(pc.listening)
    pc.c.engage("remote_ops", "시험", by="remote-ops")
    t.join(20)
    assert not t.is_alive() and pc.rc == [0] and not pc.listening()                 # 프로세스 몫의 run 이 끝남
    assert pc.again == [1] and pc.jobs == ["stop"]
    assert pc.told and "포트: 닫힘" in pc.told[0][1]
    n = len(pc.links)
    t = pc.start()                                                             # 작업 스케줄러가 다시 띄움
    time.sleep(1.5)
    assert t.is_alive() and not pc.listening() and len(pc.links) == n and pc.again == [1]      # 닫힌 채 기다리고, 다시 끄고 켜기를 되풀이하지 않음
    pc.c.raise_flag("unlock.request", **unlock.make_proof(KEY, pc.c.active(), time.time()))
    assert until(pc.listening) and pc.c.active() is None                            # 네 가지를 맞추면 그 자리에서 열림
    pc.c.engage("remote_ops", "시험", by="remote-ops")
    t.join(20)
    assert not t.is_alive() and pc.again == [1, 1]


def test_an_alarm_alone_does_not_take_it_down(pc):
    from syncnote.admin_server.alarm import Alarm, path_of
    t = pc.start()
    assert until(pc.listening)
    Alarm(path_of(pc.c.dir.parents[1])).ring("비밀번호를 여러 번 틀림")
    time.sleep(1)
    assert t.is_alive() and pc.listening() and not pc.again
    pc.c.engage("x", by="remote-ops")
    t.join(20)


def test_the_web_process_is_ended_by_its_own_stop_task_first():
    seen = []

    def run(argv, **_k):
        seen.append(argv[1:])
        return NS(returncode=1 if len(seen) == 1 else 0)
    assert guard.stop_web_task(run) and seen == [["/Run", "/TN", r"\Sync Note\AdminWebStop"], ["/End", "/TN", r"\Sync Note\AdminWeb"]]
    assert guard.gone(lambda: False) and not guard.gone(lambda: True, tries=3, sleep=lambda _s: None)


def test_failing_to_tell_still_ends_the_process():
    down = []

    def boom(*_a):
        raise RuntimeError
    w = guard.Watcher(control=control.Control(None), gatekeeper=None, audit=None, integrity=None, lockdown=boom, rotate=boom,
                      alert=boom, stop_web=lambda: False, close=lambda: down.append("close"), down=lambda: down.append("down"))
    with pytest.raises(RuntimeError):
        w.on_lockdown("x", "")
    assert down == ["close", "down"]


def test_the_stop_task_can_do_nothing_else():
    t = (ROOT / "scripts" / "admin_web_task.ps1").read_text(encoding="ascii")
    x = t[t.index("$stopXml"):t.index("$folderObj.RegisterTask($StopName")]
    assert x.count("<Exec>") == 2 and '/Change /TN "$Full" /DISABLE' in x and '/End /TN "$Full"' in x
    assert "S-1-5-18" in x and "<Triggers />" in x and "$(Arg" not in x
    line = next(s for s in t.splitlines() if "RegisterTask($StopName" in s)
    assert ";;;AU)" not in line and "GRGX;;;$Owner" in line                    # 다른 사용자는 못 부름
    assert "DeleteTask($StopName" in t[t.index("function Remove-Web"):].partition("if ($Remove)")[0]
