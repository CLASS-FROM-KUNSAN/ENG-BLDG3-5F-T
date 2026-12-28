"""잠기면 관리 서버를 정말로 내리는가: 포트가 닫히고, 프로세스가 끝나고, 새 프로세스는 풀릴 때까지 문을 열지 않음."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from syncnote.admin_server import apps, board, control, guard, link, server, unlock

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
    x.start, x.listening = start, lambda: server.port_busy("127.0.0.1", port) and not board.here("127.0.0.1", port)
    x.sign = lambda: board.here("127.0.0.1", port)      # 잠김 안내판(진짜 별도 프로세스)
    return x


def test_a_lockdown_takes_the_whole_server_down_and_it_comes_back_shut(pc):
    t = pc.start()
    assert until(pc.listening)
    pc.c.engage("remote_ops", "시험", by="remote-ops")
    t.join(20)
    assert not t.is_alive() and pc.rc == [0] and not pc.listening()                 # 프로세스 몫의 run 이 끝남
    assert pc.again == [1] and pc.jobs == ["stop"]
    assert pc.told and "포트: 닫힘" in pc.told[0][1]
    assert until(pc.sign)                                                      # 그 자리에 안내판
    n = len(pc.links)
    t = pc.start()                                                             # 작업 스케줄러가 다시 띄움
    time.sleep(1.5)
    assert t.is_alive() and not pc.listening() and pc.sign() and len(pc.links) == n and pc.again == [1]      # 닫힌 채 기다리고, 다시 끄고 켜기를 되풀이하지 않음
    pc.c.raise_flag("unlock.request", **unlock.make_proof(KEY, pc.c.active(), time.time()))
    assert until(pc.listening) and pc.c.active() is None                            # 네 가지를 맞추면 그 자리에서 열림
    pc.c.engage("remote_ops", "시험", by="remote-ops")
    t.join(20)
    assert not t.is_alive() and pc.again == [1, 1] and until(pc.sign)
    pc.c.release()
    assert until(lambda: not pc.sign())                                        # 본체가 없어도 잠금이 없어지면 스스로 끝남


def test_an_alarm_alone_does_not_take_it_down(pc):
    from syncnote.admin_server.alarm import Alarm, path_of
    t = pc.start()
    assert until(pc.listening)
    Alarm(path_of(pc.c.dir.parents[1])).ring("비밀번호를 여러 번 틀림")
    time.sleep(1)
    assert t.is_alive() and pc.listening() and not pc.again
    pc.c.engage("x", by="remote-ops")
    t.join(20)
    pc.c.release()
    until(lambda: not pc.sign())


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


# -- 교차 검증(2026-12-28): 위 시험이 다루지 않던 길 ------------------------------------------------------------
def test_a_request_no_honest_web_can_make_locks_and_refuses_everything_after():
    """장악된 웹이 보낼 수 있는 꼴(정상 웹은 못 만듦) → 잠금 + 내리기 부름. 그 뒤로는 멀쩡한 요청도 모두 거절."""
    from syncnote.admin_server import checks
    from syncnote.admin_server import core as C
    from syncnote.admin_server.gate import Gatekeeper
    c, called = control.Control(None), []
    core = C.Core(control=c, on_lockdown=lambda r, d: called.append(r), label="pc", gatekeeper=Gatekeeper(),
                  device_check=lambda ip, fresh: checks.DeviceResult(True, ip, name="폰"))
    good = {"method": "GET", "target": "/api/gate", "ip": "127.0.0.1", "cookie": "", "body": ""}
    assert b"lockdown" not in core.handle(dict(good)).body and c.active() is None
    bad = core.handle({**good, "method": "DELETE"})                  # 정상 웹은 GET·POST 만 넘김
    assert b"lockdown" in bad.body and c.active()["reason"] == "types" and until(lambda: called == ["types"], 5)
    after = core.handle(dict(good))
    assert b"lockdown" in after.body and after.status == bad.status   # 멀쩡한 요청도 거절


def test_a_wrong_unlock_proof_keeps_it_shut(pc):
    pc.c.engage("remote_ops", "시험", by="remote-ops")
    t = pc.start()
    time.sleep(1.0)
    assert t.is_alive() and not pc.listening()
    bad = unlock.make_proof("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", pc.c.active(), time.time())     # 다른 인증 앱의 증명
    pc.c.raise_flag("unlock.request", **bad)
    time.sleep(1.5)
    assert not pc.listening() and pc.c.active() is not None and any("거절" in x[1] for x in pc.told)
    old = unlock.make_proof(KEY, {**pc.c.active(), "at": pc.c.active()["at"] - 1}, time.time())  # 다른(예전) 잠금의 증명
    pc.c.raise_flag("unlock.request", **old)
    time.sleep(1.5)
    assert not pc.listening() and pc.c.active() is not None


def test_an_unreadable_lock_file_still_keeps_it_shut(pc):
    """잠금 파일이 깨져도 '잠김' 으로 봄(닫힌 채 실패)."""
    pc.c.engage("x", "y")
    (pc.c.dir / control.LOCKDOWN).write_text("{깨짐", encoding="utf-8")
    t = pc.start()
    time.sleep(1.5)
    assert t.is_alive() and not pc.listening() and pc.again == []


def test_guessing_passwords_never_takes_it_down(pc):
    """누구나 일부러 틀려서 서버를 끌 수 있으면 안 됨: 틀린 학번을 많이 넣어도 잠기지 않고 포트가 열려 있음."""
    import http.client
    import json
    t = pc.start()
    assert until(pc.listening)
    for _ in range(30):
        cn = http.client.HTTPConnection("127.0.0.1", pc.port, timeout=5)
        cn.request("POST", "/api/gate/student", json.dumps({"id": "0", "password": "x"}),
                   {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{pc.port}"})
        cn.getresponse().read()
        cn.close()
    time.sleep(0.5)
    assert pc.c.active() is None and pc.listening() and t.is_alive() and pc.again == []


def test_the_separate_web_closes_its_port_when_the_link_file_goes(tmp_path):
    """분리 모드: 잠그며 열쇠를 바꾸면 web.json 이 지워짐. 웹 작업을 끄지 못해도(권한·옛 설치) 웹이 스스로 포트를 닫음."""
    from syncnote.admin_server import channel, web
    chan = channel.Channel(lambda *a: NS(status=200, body=b"ok", type="text/plain", cookie="", location="", keep=False))
    chan.start()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    try:
        chan.publish(tmp_path, host="127.0.0.1", port=port, https=False, name="")
        threading.Thread(target=web.main, args=(tmp_path,), kwargs={"wait": 0.05}, daemon=True).start()
        assert until(lambda: server.port_busy("127.0.0.1", port), 8)
        chan.rotate(tmp_path)
        assert until(lambda: not server.port_busy("127.0.0.1", port), 8)
        time.sleep(0.3)
        assert not server.port_busy("127.0.0.1", port)                     # 다시 열지 않음
        chan.publish(tmp_path, host="127.0.0.1", port=port, https=False, name="")
        assert until(lambda: server.port_busy("127.0.0.1", port), 8)       # 풀려 다시 publish 하면 열림
    finally:
        chan.close()
