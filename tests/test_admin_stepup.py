"""로그인: 바로 접속(패스키·코드)과 추가 확인 네 가지. 하나라도 빠지면 못 들어오고, 고장 나면 닫힌 채여야 함."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

pytest.importorskip("cryptography", reason="cryptography 미설치(CI 는 최소 패키지만 설치)")

from syncnote.admin_server import alarm as AL  # noqa: E402
from syncnote.admin_server import (  # noqa: E402
    audit,
    checks,
    control,
    core,
    issue,
    local,
    login_setup,
    passkey,
    report,
    stepup,
    strong,
    totp,
)
from syncnote.admin_server.gate import Gatekeeper  # noqa: E402
from test_admin_passkey import ORIGIN, Device  # noqa: E402
from test_admin_strong import KEY  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
A, B, OWNER = "100.64.0.2", "100.64.0.3", "hidden@example.com"
PC = {"name": "HUM-TEST", "os": "Windows 11", "versions": {"24H2", "26100", "26100.4652"}}
RIGHT = {"name": "hum-test", "os": "windows 11", "version": "24h2"}


class W:
    def __init__(self, tmp, *, extra=True, quick="both"):
        self.t, self.mails, self.posts, self.ck, self.names, self.key, self.pw = 1_800_000_000.0, [], [], {}, {A: "phone", B: "laptop"}, KEY, "pw"

        def now():
            return self.t
        self.alarm, self.origin = AL.Alarm(secret=lambda: self.key, now=now), ORIGIN
        self.st = strong.Strong(tmp / "strong.json", totp_secret=lambda: self.key, password=lambda: self.pw, now=now,
                                send=lambda box, pw, sub, text: self.mails.append(text))
        self.st.save_box({"to": "box@example.com", "from": "a@example.com", "host": "h.example", "port": 465}, cert="")
        self.ap = report.ReportCode("Own", "repo", now=now)
        self.ap._upload = lambda text: self.posts.append(text) or "https://github.com/x"
        self.ap._clear = lambda: None
        self.up = stepup.StepUp(tmp / "login_extra.json", owner="Own", mail_why=self.st.mail_why, report_ready=self.ap.configured, facts=lambda: PC, now=now)
        if extra:
            self.up.path.write_text(json.dumps(stepup.make_record("Own", OWNER, self.t)), encoding="utf-8")
        self.pk = passkey.Passkeys(tmp / "passkeys.json", origin=lambda: self.origin, totp_secret=lambda: self.key, now=now)
        self.gk, self.audit = Gatekeeper(now=now), audit.Audit()
        self.core = core.Core(label="HUM-TEST (x)", gatekeeper=self.gk, alarm=self.alarm, control=control.Control(None), strong=self.st, approval=self.ap,
                              stepup=self.up, passkeys=self.pk, quick=quick, audit=self.audit,
                              device_check=lambda ip, f: checks.DeviceResult(ip in self.names, ip, name=self.names.get(ip, ""), reason="unknown_device"),
                              student_check=lambda i, p: p == "ok", pc_check=lambda u, p: (p == "ok", u))

    def req(self, path, data=None, ip=A):
        r = self.core.handle({"method": "GET" if data is None else "POST", "target": path, "ip": ip, "cookie": self.ck.get(ip, ""),
                              "body": "" if data is None else json.dumps(data)})
        self.ck[ip] = r.cookie or self.ck.get(ip, "")
        return r.status, json.loads(r.body)

    def two(self, ip=A):
        self.req("/api/gate", ip=ip)
        self.req("/api/gate/student", {"id": "1", "password": "ok"}, ip)
        return self.req("/api/gate/pc", {"user": "me", "password": "ok"}, ip)[1]

    def g(self, step, data, ip=A):
        return self.req("/api/gate/" + step, data, ip)

    def token(self, where):
        self.t += 31
        st, b = self.g(where, {})
        assert st == 200, b
        text = (self.mails if where == "mail" else self.posts)[-1]
        return re.search(r"(?m)^([A-Za-z0-9!#%+=?]{24})$", text)[1]

    def four(self):
        self.g("owner", {"mail": OWNER.upper() + " "})
        self.g("server", RIGHT)
        self.g("mail", {"token": self.token("mail")})
        return self.g("report", {"token": self.token("report")})[1]

    def app(self):
        self.t += totp.STEP
        return totp.code_at(self.key, int(self.t // totp.STEP))

    def device(self):
        d, code = Device(), passkey.new_invite(self.pk.path, self.t)
        self.pk.finish("s", d.create(self.pk.start("s", code.replace("-", ""))), name="phone")
        return d

    def inside(self, ip=A):
        return self.req("/api/overview", ip=ip)[0] == 200 or self.req("/api/overview", ip=ip)[1]["error"] != "gate"


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(core.apps.AlfredRunner, "state", lambda *a: dict.fromkeys(("running", "session", "verified", "failed", "detect_off")))
    return W(tmp_path)


# -- 추가 확인 -------------------------------------------------------------------------
def test_a_new_device_needs_all_four_once(w):
    b = w.two()
    assert b["step"] == "extra" and b["extra"]["at"] == "owner" and b["extra"]["why"] == ["처음 접속하는 기기입니다"]
    assert not w.inside()
    for want in ("server", "mail", "report"):
        step = w.req("/api/gate")[1]["extra"]["at"]
        b = {"owner": lambda: w.g("owner", {"mail": OWNER}), "server": lambda: w.g("server", RIGHT),
             "mail": lambda: w.g("mail", {"token": w.token("mail")})}[step]()[1]
        assert b["extra"]["at"] == want and not w.inside()
    assert w.g("report", {"token": w.token("report")})[1]["step"] == "done" and w.inside()
    assert "처음 접속하는 기기입니다" in w.mails[0] and "phone" in w.mails[0]
    w.req("/api/gate/logout", {})
    assert w.two()["step"] == "done"                                            # 이제 아는 기기
    w.t += stepup.KNOWN_SEC
    w.ck.clear()
    assert w.two()["step"] == "extra"                                           # 오래 안 오면 다시


def test_steps_cannot_be_skipped_or_reordered(w):
    w.two()
    for step, data in (("server", RIGHT), ("mail", {}), ("mail", {"token": "x"}), ("report", {}), ("report", {"token": "x"}), ("totp", {"code": w.app()})):
        assert w.g(step, data)[1]["error"] == "order"
    assert not w.mails and not w.posts                                          # 앞을 못 맞히면 메일도 권고도 안 나감
    for p in core.API_POST:
        assert w.req(p, {})[0] == 401, p
    w.ck.clear()
    w.req("/api/gate")
    assert w.g("owner", {"mail": OWNER})[1]["error"] == "order"                  # 학번부터


def test_wrong_answers_stop_and_count(w):
    w.two()
    for bad in ("", "x@example.com", OWNER + ".evil", "a" * 5000):
        assert w.g("owner", {"mail": bad})[0] in (400, 401)
    assert w.g("owner", {"mail": OWNER})[1]["extra"]["at"] == "server"
    for bad in ({}, {**RIGHT, "name": "x"}, {**RIGHT, "os": "Windows 10"}, {**RIGHT, "version": "23H2"}):
        assert w.g("server", bad)[0] == 401
    assert w.g("server", {**RIGHT, "version": "23H2 24H2"})[0] == 423            # 다섯 번째
    assert w.g("server", RIGHT)[0] == 423


def test_tokens_end_and_belong_to_one_sign_in(w):
    w.two()
    w.g("owner", {"mail": OWNER})
    w.g("server", RIGHT)
    tok = w.token("mail")
    w.t += stepup.TOKEN_SEC
    assert w.g("mail", {"token": tok})[1]["error"] == "strong_expired"
    tok = w.token("mail")
    w.two(B)
    w.g("owner", {"mail": OWNER}, B)
    w.g("server", RIGHT, B)
    assert w.g("mail", {"token": tok}, B)[1]["error"] == "strong_expired"         # 다른 접속의 것
    assert w.g("mail", {"token": f"{tok[:9]}\n{tok[9:]}"})[1]["extra"]["at"] == "report"
    post = w.token("report")
    assert "```" in w.posts[-1] and w.g("report", {"token": tok})[0] == 401
    w.t += 1
    assert w.g("report", {"token": post})[1]["step"] == "done"


@pytest.mark.parametrize("what", ["fails", "cookie", "moved"])
def test_a_known_device_is_asked_again_when_something_is_off(w, what):
    w.up.welcome("phone", A)
    if what == "fails":
        for _ in range(3):
            w.req("/api/gate")
            w.g("student", {"id": "1", "password": "no"})
    elif what == "cookie":
        assert w.two()["step"] == "done"
        old = w.ck[A]
        w.req("/api/gate/logout", {})
        w.t += 60
        w.ck[A] = old
    else:
        w.names = {B: "phone"}
        assert w.two(B)["extra"]["why"] == ["이 기기의 주소가 지난번과 다릅니다"]
        return
    b = w.two()
    assert b["step"] == "extra" and len(b["extra"]["why"]) == 1
    w.four()
    w.req("/api/gate/logout", {})
    assert w.two()["step"] == "done"


def test_an_alarm_asks_the_four_and_the_app_code_even_inside(w):
    w.up.welcome("phone", A)
    assert w.two()["step"] == "done"
    w.alarm.ring("시험")
    assert not w.inside()
    b = w.req("/api/gate")[1]
    assert b["step"] == "extra" and b["extra"]["why"] == ["경보 중입니다"]
    assert w.four()["step"] == "totp" and not w.inside()
    assert w.g("totp", {"code": w.app()})[1]["step"] == "done"


def test_an_alarm_in_the_middle_starts_the_four_over(w):
    w.two()
    w.g("owner", {"mail": OWNER})
    w.g("server", RIGHT)
    w.alarm.ring("시험")
    assert w.req("/api/gate")[1]["extra"]["at"] == "owner"


def test_broken_mail_or_a_changed_owner_keeps_the_door_shut(w):
    w.two()
    w.pw = ""
    assert w.req("/api/gate")[1]["extra"]["off"] and w.g("owner", {"mail": OWNER})[1]["error"] == "extra_off"
    w.pw, w.up.owner = "pw", "someone-else"
    assert w.g("owner", {"mail": OWNER})[1]["error"] == "extra_off"
    w.up.owner = "own"
    w.up.path.write_text("{", encoding="utf-8")
    assert w.g("owner", {"mail": OWNER})[1]["error"] == "extra_off" and not w.inside()


def test_nothing_changes_until_it_is_registered(tmp_path):
    w = W(tmp_path, extra=False, quick="off")
    b = w.req("/api/gate")[1]
    assert b["server"] == "HUM-TEST (x)" and b["quick"] == {"passkey": False, "code": False}
    assert w.two()["step"] == "done"


def test_the_page_does_not_give_the_answer_away(w):
    texts = [json.dumps(w.req("/api/gate")[1]), json.dumps(w.two())]
    w.g("owner", {"mail": OWNER})
    texts += [json.dumps(w.req("/api/gate")[1]), json.dumps(w.g("server", {**RIGHT, "version": "1"})[1])]
    assert not [t for t in texts if "HUM-TEST" in t or "24H2" in t or "26100" in t or OWNER in t]
    assert OWNER not in w.up.path.read_text(encoding="utf-8")


@pytest.mark.parametrize(("given", "ok"), [
    (RIGHT, True), ({"name": "HUM TEST", "os": "Microsoft Windows 11 Pro", "version": "버전 24H2"}, True), ({"name": "hum-test", "os": "윈도우 11", "version": "빌드 26100.4652"}, True),
    ({"name": "hum-test", "os": "win11", "version": "10.0.26100"}, True), ({"name": "hum-test", "os": "11", "version": "24h2"}, False),
    ({"name": "hum-test", "os": "windows 10", "version": "24h2"}, False), ({"name": "hum-test", "os": "windows 11", "version": "2"}, False), ({"name": "", "os": "", "version": ""}, False)])
def test_pc_details_forgive_spelling_but_not_guessing(given, ok):
    assert stepup.same_pc(given, PC) is ok


def test_this_machine_describes_itself():
    f = stepup.pc_facts()
    assert stepup.same_pc({"name": f["name"], "os": f["os"], "version": next(iter(f["versions"]))}, f)


# -- 바로 접속 -------------------------------------------------------------------------
def test_a_passkey_skips_everything_but_the_device_check(w):
    dev = w.device()
    assert w.req("/api/gate")[1]["quick"]["passkey"]
    proof = dev.get(w.g("passkey", {})[1])
    b = w.g("quick", {"passkey": proof})[1]
    assert b["step"] == "done" and w.inside()
    w.req("/api/gate/logout", {})
    assert w.g("quick", {"passkey": proof})[0] == 422                            # 같은 서명을 다시
    w.alarm.ring("시험")
    assert w.g("quick", {"passkey": dev.get(w.g("passkey", {})[1])})[1]["step"] == "done"
    w.names = {}
    assert w.g("passkey", {})[1]["error"] == "device" and w.g("quick", {"passkey": {}})[1]["error"] == "device"      # 태일넷 검사는 못 건너뜀


def test_a_passkey_also_works_half_way(w):
    dev = w.device()
    w.two()
    assert w.g("quick", {"passkey": dev.get(w.g("passkey", {})[1])})[1]["step"] == "done"


def test_the_app_code_works_only_on_a_calm_known_device(w):
    assert not w.req("/api/gate")[1]["quick"]["code"]
    assert w.g("quick", {"code": w.app()})[1]["error"] == "quick_off"            # 처음 보는 기기
    w.up.welcome("phone", A)
    assert w.req("/api/gate")[1]["quick"]["code"]
    c = w.app()
    assert w.g("quick", {"code": c})[1]["step"] == "done"
    w.req("/api/gate/logout", {})
    assert w.g("quick", {"code": c})[0] == 422                                   # 쓴 코드
    for _ in range(2):
        w.g("quick", {"code": "000000"})
    assert w.g("quick", {"code": w.app()})[1]["error"] == "quick_off"            # 세 번 틀리면 바로 접속은 끝
    w.up.welcome("phone", A)
    w.alarm.ring("시험")
    assert w.g("quick", {"code": w.app()})[1]["error"] == "quick_off"


@pytest.mark.parametrize(("mode", "pk", "code"), [("off", False, False), ("passkey", True, False), ("both", True, True), ("엉뚱한 값", False, False)])
def test_the_option_decides(tmp_path, mode, pk, code):
    w = W(tmp_path, quick=mode)
    dev = w.device()
    w.up.welcome("phone", A)
    assert w.req("/api/gate")[1]["quick"] == {"passkey": pk, "code": code}
    assert (w.g("quick", {"code": w.app()})[0] == 200) is code
    w.ck.clear()
    w.req("/api/gate")
    assert (w.g("passkey", {})[0] == 200) is pk
    w.up.forget("phone")
    w.two()
    assert w.g("quick", {"passkey": dev.get(w.g("passkey", {})[1])})[1]["step"] == "done"      # 추가 확인 대신은 언제나


def test_a_stranger_cannot_lock_everyone_out_of_codes_and_passkeys(w):
    dev = w.device()
    w.up.welcome("laptop", B)
    w.req("/api/gate", ip=B)
    for _ in range(6):
        w.g("passkey", {}, B)
        w.g("quick", {"passkey": {}}, B)
    assert w.g("quick", {"passkey": {}}, B)[0] == 423
    w.req("/api/gate")
    assert w.g("quick", {"passkey": dev.get(w.g("passkey", {})[1])})[1]["step"] == "done"
    assert not w.gk.locked("*", "passkey") and not w.gk.locked("*", "totp")


def test_blocking_a_device_forgets_it(w):
    w.up.welcome("laptop", B)
    w.up.forget("LAPTOP")
    assert w.up.reasons("laptop", B, alarm=False) == ["처음 접속하는 기기입니다"]


# -- 서버 PC 창 ------------------------------------------------------------------------
class Setup:
    def __init__(self, tmp, answers, *, exposed="", mine=True, tty=True, phrase="passphrase-1234"):
        self.w, self.said = W(tmp, extra=False), []
        ans = iter(answers)

        def ask(_q):
            x = next(ans)
            if x == "MAIL":
                return re.search(r"\d{6}", self.w.mails[-1])[0]
            return self.w.app() if x == "APP" else re.search(r"(?m)^(\S{24})$", self.w.posts[-1])[1] if x == "POST" else x
        i = issue.Issuer(self.w.alarm, control.Control(None), local.Tries(tmp / "t.json", lambda: self.w.t), audit.Audit(tmp / "a.jsonl"), self.w.st,
                         folder=lambda: tmp / "dl", ask=ask, hidden=lambda q: phrase if "인증서" in q or "한 번 더" in q else "pw", say=self.said.append, save=lambda _p: None, tty=lambda: tty)
        self.s = login_setup.Setup(i, self.w.ap, self.w.up.path, exposed=lambda *a: exposed, on_account=lambda *a: mine)


def test_registering_tests_everything_first(tmp_path):
    s = Setup(tmp_path, ["APP", OWNER, "y", "MAIL", "POST"])
    assert s.s.run() == 0, s.said
    assert s.w.up.why_not() == "" and s.w.up.is_owner(OWNER) and OWNER not in "".join(s.said)
    s2 = Setup(tmp_path, ["APP"])
    s2.w.up.path.write_text("{}", encoding="utf-8")
    assert s2.s.run(remove=True) == 0 and not s2.w.up.registered()


@pytest.mark.parametrize(("answers", "kw"), [
    ([""], {}), (["APP", "nope"], {}), (["APP", OWNER], {"exposed": "커밋에 있음"}), (["APP", OWNER], {"mine": False}),
    (["APP", OWNER, "y", "1", "2", "3"], {}), (["APP", OWNER, "y", "MAIL", "1", "2", "3"], {}), ([], {"tty": False}),
    (["APP", OWNER, "y", "MAIL"], {"phrase": "short"})])
def test_anything_missing_registers_nothing(tmp_path, answers, kw):
    s = Setup(tmp_path, answers, **kw)
    before = s.w.st.path.read_bytes()
    assert s.s.run() == 1 and not s.w.up.registered()
    assert s.w.st.path.read_bytes() == before and not (tmp_path / "dl").exists()


def test_addresses_in_the_commit_history_are_public(monkeypatch):
    from types import SimpleNamespace as NS

    from syncnote import updater
    monkeypatch.setattr(updater, "git", lambda *a, **k: NS(stdout="Me@Example.com\nnoreply@github.com\n"))
    no = report.ReportCode("o", "r", transport=lambda: None)
    assert "커밋" in login_setup.exposed("me@example.com", "o", no)
    assert "noreply" in login_setup.exposed("1+o@users.noreply.github.com", "o", no)
    pub = report.ReportCode("o", "r", transport=lambda: NS(get_json=lambda p: {"email": "Pub@example.com"}))
    assert "프로필" in login_setup.exposed("pub@example.com", "o", pub) and login_setup.exposed(OWNER, "o", pub) == ""


def test_the_command_works_with_nothing_filled_in(tmp_path, monkeypatch):
    """cli 가 만드는 모양 그대로(묻는 함수를 넣어 주지 않음). 메일을 아직 등록하지 않은 PC."""
    import getpass
    s = Setup(tmp_path, ["APP", OWNER, "me@gmail.com", "", "MAIL", "POST"])
    s.w.st.path.unlink()
    given = s.s.issuer
    asked = []
    real = issue.Issuer(given.alarm, given.control, given.tries, given.audit, given.st)
    assert real.hidden is getpass.getpass
    real.ask, real.say, real.save, real.tty, real.folder = given.ask, given.say, given.save, given.tty, given.folder
    real.hidden = lambda q: asked.append(q) or "passphrase-1234"
    s.s.issuer = real
    assert s.s.run() == 0 and asked == ["앱 비밀번호(보이지 않음): ", "인증서 비밀번호: ", "한 번 더: "]


def _give(s, *, days=0, key=KEY):
    from datetime import datetime, timezone
    pem = strong.make_cert("PC", "x" * 12, now=datetime.fromtimestamp(s.w.t - days * 86400, timezone.utc), iterations=1000)[0]
    s.w.key = key
    s.w.st.save_box(s.w.st.box(), cert=pem)
    s.w.key = KEY
    return pem


@pytest.mark.parametrize("old", ["none", "expired", "other_app"])
def test_it_issues_the_certificate_like_admin_cert(tmp_path, monkeypatch, old):
    monkeypatch.setattr(strong, "ITER", 1000)
    s = Setup(tmp_path, ["APP", OWNER, "y", "MAIL", "POST"])
    if old != "none":
        _give(s, days=strong.DAYS + 9 if old == "expired" else 0, key="A" * 32 if old == "other_app" else KEY)
    assert s.w.st.why_not()
    assert s.s.run() == 0 and s.w.st.why_not() == "" and len(list((tmp_path / "dl").iterdir())) == 1


def test_a_working_certificate_is_kept_unless_told_otherwise(tmp_path, monkeypatch):
    monkeypatch.setattr(strong, "ITER", 1000)
    s = Setup(tmp_path, ["APP", OWNER, "y", "MAIL", "y", "POST"])
    pem = _give(s)
    assert s.s.run() == 0 and s.w.st.box()["cert"] == pem and not (tmp_path / "dl").exists()
    s = Setup(tmp_path, ["APP", OWNER, "y", "MAIL", "n", "POST"])
    _give(s)
    assert s.s.run() == 0 and s.w.st.box()["cert"] != pem and s.w.st.why_not() == ""


def test_with_a_passkey_no_certificate_is_asked_for(tmp_path):
    s = Setup(tmp_path, ["APP", OWNER, "y", "MAIL", "POST"], phrase="short")
    s.w.st.passkey = lambda: True
    assert s.s.run() == 0 and s.w.st.why_not() == "" and not (tmp_path / "dl").exists()


@pytest.mark.parametrize("remove", [False, True])
def test_not_during_an_alarm(tmp_path, monkeypatch, remove):
    s = Setup(tmp_path, [])
    s.w.up.path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(AL.Alarm, "on", property(lambda _s: True))
    assert s.s.run(remove=remove) == 1 and s.w.up.registered() and "admin_unlock.bat" in s.said[-1]


def test_the_mail_cannot_be_removed_from_under_the_login_checks(tmp_path):
    s = Setup(tmp_path, [])
    s.w.up.path.write_text("{}", encoding="utf-8")
    assert s.s.issuer.run(remove=True) == 1 and s.w.st.mail_why() == ""
    s.w.up.path.unlink()
    assert s.s.issuer.run(remove=True) == 0 and s.w.st.mail_why()


def test_both_commands_build_the_same_thing(tmp_path, monkeypatch):
    """패스키를 한쪽에만 알려 주는 일이 없게, 두 명령이 실제로 만든 것을 비교."""
    from types import SimpleNamespace as NS

    from syncnote import cli
    from syncnote.admin_server import server
    made = []
    monkeypatch.setattr(cli, "_load", lambda _a: (None, NS(state=tmp_path)))
    monkeypatch.setattr(server, "admin_repo", lambda _c: ("Own", "repo"))
    monkeypatch.setattr(issue.Issuer, "run", lambda self, **k: made.append(self) or 0)
    monkeypatch.setattr(login_setup.Setup, "run", lambda self, **k: made.append(self.issuer) or 0)
    assert cli.cmd_admin_cert(NS(remove=False)) == cli.cmd_admin_login(NS(remove=False)) == 0
    one, two = made
    assert one.st.path == two.st.path and one.tries.path == two.tries.path
    assert one.st.passkey.__func__ is two.st.passkey.__func__ is passkey.Passkeys.required


def test_the_script_keeps_the_rules():
    t = (ROOT / "scripts" / "admin_login.bat").read_bytes().decode("ascii")
    assert '"%PY%" -m syncnote admin-login %*\r\n' in t and "exit /b %SN_LOGIN_RC%" in t
