"""서버 PC 전용 설정을 웹에서 바꾸기: 메일 토큰 + PC 인증서 + 인증 앱이 모두 있어야 하고, 하나로는 아무것도 안 됨."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import threading
from pathlib import Path

import pytest

pytest.importorskip("cryptography", reason="cryptography 미설치(CI 는 최소 패키지만 설치)")

from syncnote.admin_server import alarm as AL  # noqa: E402
from syncnote.admin_server import (
    apps,
    audit,
    checks,
    control,
    core,
    issue,
    local,
    report,
    strong,
    totp,
)
from syncnote.admin_server.gate import Gatekeeper
from syncnote.admin_server.settings import SettingsStore

ROOT = Path(__file__).resolve().parents[1]
KEY = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
ME, PASS = "100.64.0.2", "correct horse battery"


def sign(content: dict, passphrase: str, text: str) -> str:
    """브라우저(strong.js)가 하는 일."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    def d(k):
        return base64.b64decode(content[k])
    lock = hashlib.pbkdf2_hmac("sha256", passphrase.encode(), d("salt"), content["iter"], 32)
    key = serialization.load_der_private_key(AESGCM(lock).decrypt(d("iv"), d("key"), None), None)
    r, s = utils.decode_dss_signature(key.sign(text.encode(), ec.ECDSA(hashes.SHA256())))
    return base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode()


class World:
    def __init__(self, tmp: Path):
        self.t, self.key, self.mails, self.ck = 1_800_000_000.0, KEY, [], ""
        self.cfg = tmp / "config.toml"
        self.cfg.write_text('[admin_server]\nport = 8787\n[github]\nowner = "me"\n[stream]\ntoken = "old-secret"\n[recording.video]\nfps = 7\n', encoding="utf-8")
        shutil.copy(ROOT / "config.example.toml", tmp / "config.example.toml")

        def now():
            return self.t
        self.alarm = AL.Alarm(secret=lambda: self.key, now=now)
        pem, self.cert = strong.make_cert("PC-A", PASS, iterations=1000)
        self.path = tmp / "strong.json"
        self.path.write_text(json.dumps({"to": "someone@example.com", "from": "a@example.com", "host": "h.example", "port": 465,
                                         "cert": pem, "app": strong.app_mark(KEY)}), encoding="utf-8")
        self.strong = strong.Strong(self.path, totp_secret=lambda: self.key, password=lambda: "pw", now=now,
                                    send=lambda box, pw, sub, text: self.mails.append(text))
        self.gk = Gatekeeper(now=now)

        class Codes(report.ReportCode):
            def send(self, key, **kw):
                return {"url": "u", "expires_in": 600}

            def waiting(self, key):
                return True

            def check(self, key, code):
                return True
        tt = apps.TimetableStore(lambda: self.cfg)
        self.audit = audit.Audit(tmp / "audit.jsonl")
        self.core = core.Core(label="srv", gatekeeper=self.gk, alarm=self.alarm, control=control.Control(None), timetable=tt,
                              settings=SettingsStore(tt, state=lambda: tmp / "state"), strong=self.strong, audit=self.audit,
                              device_check=lambda ip, f: checks.DeviceResult(True, ip, name="phone"),
                              student_check=lambda i, p: True, pc_check=lambda u, p: (True, u), approval=Codes("o", "r"))
        self.req("/api/gate")
        self.req("/api/gate/student", {"id": "1", "password": "x"})
        self.req("/api/gate/pc", {"user": "me", "password": "x"})

    def req(self, path, data=None):
        r = self.core.handle({"method": "GET" if data is None else "POST", "target": path, "ip": ME, "cookie": self.ck,
                              "body": "" if data is None else json.dumps(data)})
        self.ck = r.cookie or self.ck
        return r.status, json.loads(r.body)

    def app(self):
        self.t += totp.STEP
        return totp.code_at(self.key, int(self.t // totp.STEP))

    def save(self, **changes):
        base = self.req("/api/settings")[1]["base"]
        return self.req("/api/settings", {"base": base, "changes": {k.replace("__", "."): v for k, v in changes.items()}, "fill": False})

    def mail(self):
        self.t += strong.GAP_SEC
        st, b = self.req("/api/strong/mail", {})
        assert st == 200, b
        self.chal = b["challenge"]
        return re.search(r"토큰\(.*\)\n(\S{24})\n", self.mails[-1])[1]

    def approve(self, **over):
        code = self.mail()
        body = {"mail": code, "sig": sign(self.cert, PASS, self.chal), "code": self.app(), **over}
        return self.req("/api/strong", body)


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def test_all_three_change_a_pc_only_setting_once(w):
    st, b = w.save(admin_server__port=9000)
    assert st == 403 and b["error"] == "approve" and b["strong"]
    assert w.approve()[0] == 200
    st, b = w.save(admin_server__port=9000)
    assert st == 200 and b["strong"]["ready"] and "port = 9000" in w.cfg.read_text(encoding="utf-8")
    assert "admin_server.port: 8787 → 9000" in w.mails[-1]                       # 메일에 무엇이 바뀌는지
    assert w.save(admin_server__port=9001)[1]["error"] == "approve"              # 다음 것은 다시
    text = json.dumps(w.audit.recent(), ensure_ascii=False)
    assert "추가 인증" in text and w.chal not in text


@pytest.mark.parametrize("miss", ["mail", "sig", "code"])
def test_two_of_three_is_not_enough(w, miss):
    w.save(admin_server__port=9000)
    st, b = w.approve(**{miss: "x" * 24 if miss == "mail" else ""})
    assert st == 422, b
    assert w.save(admin_server__port=9000)[0] == 403 and "8787" in w.cfg.read_text(encoding="utf-8")


def test_ordinary_approvals_do_not_open_it(w):
    w.save(admin_server__port=9000)
    assert w.req("/api/approve/totp", {"code": w.app()})[1]["error"] == "strong_only"
    assert w.req("/api/approve/request", {})[1]["error"] == "strong_only"
    assert w.req("/api/approve", {"code": "12345678"})[1]["error"] == "strong_only"
    s = next(iter(w.gk._sessions.values()))
    w.gk.approve(s)                                                              # 새 승인 길이 생겨도 여기서 막힘
    assert w.gk.pending() == [] and w.save(admin_server__port=9000)[0] == 403


def test_a_code_belongs_to_one_change(w):
    """화면이 A 를 보여 주고 B 를 저장하려 해도 안 됨."""
    w.save(admin_server__port=9000)
    code = w.mail()
    body = {"mail": code, "sig": sign(w.cert, PASS, w.chal), "code": w.app()}
    w.save(github__owner="evil")
    assert w.req("/api/strong", body)[1]["error"] == "strong_expired"
    w.save(admin_server__port=9000)
    assert w.req("/api/strong", {**body, "code": w.app()})[0] == 200
    assert w.save(github__owner="evil")[0] == 403 and "evil" not in w.cfg.read_text(encoding="utf-8")
    assert w.req("/api/strong", {**body, "code": w.app()})[0] >= 400             # 같은 코드를 다시


def test_the_token_mixes_every_kind_and_survives_copying(w):
    seen = {strong.new_token() for _ in range(3000)}
    assert len(seen) == 3000
    for t in seen:
        assert len(t) == strong.TOKEN_LEN and t[0].isalnum() and t[-1].isalnum() and t.isascii()
        assert any(c.isupper() for c in t) and any(c.islower() for c in t) and any(c.isdigit() for c in t) and any(not c.isalnum() for c in t)
        assert not set(t) & set("0O1lI@.:/-_*<>&\"' ")
    assert set("".join(seen)) == set("".join(strong.KINDS))
    w.save(admin_server__port=9000)
    code = w.mail()                                                              # 붙여 넣다 줄바꿈·공백이 섞여도 됨
    assert w.req("/api/strong", {"mail": f" {code[:12]}\n{code[12:]} ", "sig": sign(w.cert, PASS, w.chal), "code": w.app()})[0] == 200


def test_mixing_with_an_ordinary_setting_does_not_weaken_it(w):
    st, b = w.save(recording__video__fps=9, admin_server__port=9000)
    assert b["strong"] and not w.save(recording__video__fps=9)[1]["strong"]
    assert w.req("/api/approve/totp", {"code": w.app()})[0] == 200
    assert w.save(recording__video__fps=9)[0] == 200


def test_another_pcs_certificate_or_a_reissued_one_fails(w):
    w.save(admin_server__port=9000)
    _pem, other = strong.make_cert("PC-B", PASS, iterations=1000)
    code = w.mail()
    st, b = w.req("/api/strong", {"mail": code, "sig": sign(other, PASS, w.chal), "code": w.app()})
    assert st == 422 and b["what"] == "cert"


def test_the_code_ends_and_guessing_is_locked(w):
    w.save(admin_server__port=9000)
    code = w.mail()
    sig = sign(w.cert, PASS, w.chal)
    app = w.app()
    for k in range(5):
        st, b = w.req("/api/strong", {"mail": code[:-1] + "!" if k else code.swapcase(), "sig": sig, "code": app})
    assert st == 423
    w.t += 301
    w.save(admin_server__port=9000)
    assert w.req("/api/strong", {"mail": code, "sig": sig, "code": w.app()})[1]["error"] == "strong_expired"   # 잠기면 그 코드도 끝
    code = w.mail()
    w.t += strong.CODE_SEC
    assert w.req("/api/strong", {"mail": code, "sig": sign(w.cert, PASS, w.chal), "code": w.app()})[1]["error"] == "strong_expired"


def test_not_during_an_alarm_or_with_a_new_phone(w):
    w.save(admin_server__port=9000)
    w.alarm.ring("시험")
    w.req("/api/gate/totp", {"code": w.app()})
    assert w.save(admin_server__port=9000)[1]["error"] == "strong_alarm"
    assert w.req("/api/strong/mail", {})[1]["error"] == "strong_alarm"
    w.alarm.clear()
    w.key = totp.new_secret()                                                    # 폰을 잃어버려 새로 등록함
    st, b = w.save(admin_server__port=9000)
    assert b["error"] == "pc_only" and "admin_cert.bat" in b["message"]


def test_hidden_values_stay_out_of_the_mail_and_cannot_be_probed(w):
    st, b = w.save(stream__token="new-secret")
    assert "new-secret" not in json.dumps(b)
    w.mail()
    assert "stream.token" in w.mails[-1] and "new-secret" not in w.mails[-1] and "old-secret" not in w.mails[-1]
    assert w.save(stream__token="old-secret")[1]["error"] == "approve"           # 지금 값과 같아도 다르다고 하지 않음


def test_mail_is_not_a_spam_tool_and_failures_are_told(w):
    w.save(admin_server__port=9000)
    assert w.req("/api/strong/mail", {})[0] == 200
    assert w.req("/api/strong/mail", {})[1]["error"] == "strong_mail"
    for _ in range(strong.HOUR_MAX - 1):
        w.mail()
    w.t += strong.GAP_SEC
    assert "한 시간" in w.req("/api/strong/mail", {})[1]["message"]


def test_nothing_is_open_until_registered(tmp_path):
    w = World(tmp_path)
    w.path.unlink()
    st, b = w.save(admin_server__port=9000)
    assert b["error"] == "pc_only" and not w.req("/api/settings")[1]["strong"]["ready"]
    assert w.req("/api/strong/mail", {})[1]["error"] == "nothing"


def test_two_requests_at_once_cannot_split_the_mail_from_the_change(w):
    base = w.req("/api/settings")[1]["base"]

    def hit(key, v):
        for _ in range(25):
            w.core.handle({"method": "POST", "target": "/api/settings", "ip": ME, "cookie": w.ck,
                           "body": json.dumps({"base": base, "changes": {key: v}, "fill": False})})
    ts = [threading.Thread(target=hit, args=a) for a in (("admin_server.port", 9000), ("github.owner", "evil"))]
    [x.start() for x in ts]
    s = next(iter(w.gk._sessions.values()))
    for _ in range(200):
        digest, lines = s.hard
        if digest:
            want = "9000" if "port" in lines[0] else "evil"
            key = "admin_server.port" if want == "9000" else "github.owner"
            body = {"base": base, "changes": {key: 9000 if want == "9000" else want}, "fill": False}
            assert core.digest_of("/api/settings", body, sid=s.sid, device="phone") == digest
    [x.join() for x in ts]


# -- 서버 PC 에서 등록 ------------------------------------------------------------
class Pc:
    def __init__(self, tmp: Path, answers, secrets, *, tty=True):
        self.said, self.saved, self.mail, self.t = [], [], [], 1_800_000_000.0
        a = AL.Alarm(secret=lambda: KEY, now=lambda: self.t)
        self.st = strong.Strong(tmp / "s" / "strong.json", totp_secret=lambda: KEY, password=lambda: self.saved[-1] if self.saved else "",
                                send=lambda box, pw, sub, text: self.mail.append((box, pw, text)))
        ans, sec = iter(answers), iter(secrets)

        def ask(q):
            x = next(ans)
            return totp.code_at(KEY, int(self.t // 30)) if x == "APP" else re.search(r"\d{6}", self.mail[-1][2])[0] if x == "MAIL" else x
        self.i = issue.Issuer(a, control.Control(None), local.Tries(tmp / "tries.json", lambda: self.t), audit.Audit(tmp / "a.jsonl"), self.st,
                              folder=lambda: tmp / "dl", ask=ask, hidden=lambda q: next(sec), say=self.said.append,
                              save=self.saved.append, tty=lambda: tty)


def test_issuing_gives_a_locked_file_and_keeps_only_the_public_part(tmp_path, monkeypatch):
    monkeypatch.setattr(strong, "ITER", 1000)
    pc = Pc(tmp_path, ["APP", "me@gmail.com", "", "MAIL"], ["abcd efgh ijkl mnop", PASS, PASS])
    assert pc.i.run() == 0, pc.said
    box, pw, _ = pc.mail[0]
    assert box["host"] == "smtp.gmail.com" and box["to"] == "me@gmail.com" and pw == "abcdefghijklmnop"
    f = next((tmp_path / "dl").iterdir())
    content, kept = json.loads(f.read_text(encoding="utf-8")), pc.st.path.read_text(encoding="utf-8")
    assert content["key"] not in kept and "abcdefgh" not in kept and PASS not in kept + f.read_text(encoding="utf-8") + "".join(pc.said)
    assert pc.st.why_not() == "" and strong.signed(pc.st.box()["cert"], "x", sign(content, PASS, "x"))
    with pytest.raises(Exception):  # noqa: B017 — 비밀번호가 틀리면 열리지 않음
        sign(content, "wrong", "x")
    assert pc.i.run(remove=True) == 0 and pc.st.why_not()


@pytest.mark.parametrize(("answers", "secrets"), [
    ([""], []), (["000000", ""], []), (["APP", "not-an-address"], []), (["APP", "me@gmail.com", "", "1", "2", "3"], ["pw"]),
    (["APP", "me@gmail.com", "", "MAIL"], ["pw", "short", "short", "short"])])
def test_stopping_half_way_registers_nothing(tmp_path, answers, secrets):
    pc = Pc(tmp_path, answers, secrets)
    assert pc.i.run() == 1 and not pc.st.path.exists() and not pc.saved and not (tmp_path / "dl").exists()


def test_only_a_person_at_the_pc_can_issue(tmp_path):
    assert Pc(tmp_path, [], [], tty=False).i.run() == 1


def test_an_expired_certificate_is_refused(w):
    w.t += (strong.DAYS + 400) * 86400
    assert "만료" in w.strong.why_not()


def test_the_password_never_goes_out_unencrypted(monkeypatch):
    seen = []

    class Smtp:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context):
            raise strong.smtplib.SMTPNotSupportedError("no tls")

        def login(self, *a):
            seen.append(a)
    monkeypatch.setattr(strong.smtplib, "SMTP", Smtp)
    with pytest.raises(strong.MailError):
        strong.send_mail({"from": "a@b.c", "to": "a@b.c", "host": "h", "port": 587}, "pw", "s", "t")
    assert not seen


def test_the_script_keeps_the_rules():
    t = (ROOT / "scripts" / "admin_cert.bat").read_bytes().decode("ascii")
    assert '"%PY%" -m syncnote admin-cert %*\r\n' in t and "exit /b %SN_CERT_RC%" in t
