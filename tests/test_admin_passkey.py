"""패스키: 한 번 · 한 작업 · 이 주소에만 맞고, 등록한 뒤로는 낮은 단계(코드)로 높은 작업을 못 함."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

pytest.importorskip("cryptography", reason="cryptography 미설치(CI 는 최소 패키지만 설치)")

from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa  # noqa: E402

from syncnote.admin_server import alarm as AL  # noqa: E402
from syncnote.admin_server import audit, control, invite, local, passkey, totp  # noqa: E402
from test_admin_strong import KEY, PASS, World, sign  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://pc-a.example.ts.net:8765"
b64, unb64 = passkey.b64, passkey.unb64


def enc(x) -> bytes:
    """시험용 CBOR."""
    def head(kind, n):
        return bytes([kind << 5 | n]) if n < 24 else bytes([kind << 5 | 24, n]) if n < 256 else bytes([kind << 5 | 25]) + n.to_bytes(2, "big")
    if isinstance(x, int):
        return head(0, x) if x >= 0 else head(1, -1 - x)
    if isinstance(x, bytes):
        return head(2, len(x)) + x
    if isinstance(x, str):
        return head(3, len(x.encode())) + x.encode()
    return head(5, len(x)) + b"".join(enc(k) + enc(v) for k, v in x.items())


class Device:
    """폰이 하는 일."""

    def __init__(self, rsa_key=False, count=0):
        self.key = rsa.generate_private_key(65537, 2048) if rsa_key else ec.generate_private_key(ec.SECP256R1())
        self.id, self.count, self.rsa = hashlib.sha256(str(id(self)).encode()).digest(), count, rsa_key

    def auth(self, rp, flags, extra=b""):
        return hashlib.sha256(rp.encode()).digest() + bytes([flags]) + self.count.to_bytes(4, "big") + extra

    @staticmethod
    def client(kind, chal, origin=ORIGIN, **more):
        return json.dumps({"type": kind, "challenge": chal, "origin": origin, "crossOrigin": False, **more}).encode()

    def create(self, o, flags=0x45, **kw):
        n = self.key.public_key().public_numbers()
        cose = ({1: 3, 3: -257, -1: n.n.to_bytes(256, "big"), -2: b"\x01\x00\x01"} if self.rsa else
                {1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        auth = self.auth(o["rp"]["id"], flags, bytes(16) + len(self.id).to_bytes(2, "big") + self.id + enc(cose))
        return {"id": b64(self.id), "client": b64(self.client("webauthn.create", o["challenge"], **kw)),
                "att": b64(enc({"fmt": "none", "attStmt": {}, "authData": auth}))}

    def get(self, o, flags=0x05, rp=None, **kw):
        auth, client = self.auth(rp or o["rpId"], flags), self.client(kw.pop("kind", "webauthn.get"), o["challenge"], **kw)
        msg = auth + hashlib.sha256(client).digest()
        sig = self.key.sign(msg, padding.PKCS1v15(), hashes.SHA256()) if self.rsa else self.key.sign(msg, ec.ECDSA(hashes.SHA256()))
        return {"id": b64(self.id), "client": b64(client), "auth": b64(auth), "sig": b64(sig)}


class Pk(World):
    def __init__(self, tmp):
        super().__init__(tmp)
        self.origin = ORIGIN
        self.pk = passkey.Passkeys(tmp / "pk" / "passkeys.json", origin=lambda: self.origin, totp_secret=lambda: self.key, now=lambda: self.t)
        self.core.passkeys, self.strong.passkey = self.pk, self.pk.required

    def register(self, dev=None, **kw):
        dev = dev or Device()
        code = passkey.new_invite(self.pk.path, self.t)
        st, o = self.req("/api/passkey/register", {"code": code})
        assert st == 200, o
        return dev, self.req("/api/passkey/finish", dev.create(o, **kw))

    def ask(self, kind, **more):
        return self.req("/api/passkey/start", {"for": kind, **more})[1]

    def risky(self):
        return self.save(recording__video__fps=9)


@pytest.fixture
def w(tmp_path):
    return Pk(tmp_path)


@pytest.mark.parametrize("rsa_key", [False, True])
def test_register_then_approve_one_job_once(w, rsa_key):
    dev, (st, b) = w.register(Device(rsa_key))
    assert st == 200 and b["passkey"]["required"] and b["passkey"]["keys"][0]["name"] == "phone"
    assert w.risky()[1]["passkey"]
    proof = dev.get(w.ask("approve"))
    assert w.req("/api/approve/totp", {"passkey": proof})[0] == 200
    assert w.risky()[0] == 200
    w.save(recording__video__fps=11)
    assert w.req("/api/approve/totp", {"passkey": proof})[0] == 422               # 같은 서명을 다시
    assert "PRIVATE" not in w.pk.path.read_text(encoding="utf-8")


def test_registering_needs_the_number_from_the_pc_once(w):
    assert w.req("/api/passkey/register", {"code": "AAAAA-AAAAA"})[1]["error"] == "passkey_invite"      # 내준 적 없음
    code = passkey.new_invite(w.pk.path, w.t)
    assert code.replace("-", "") not in w.pk.path.with_name("passkey_invite.json").read_text(encoding="utf-8")
    o = w.req("/api/passkey/register", {"code": code.lower()})[1]
    assert w.req("/api/passkey/finish", Device().create(o))[0] == 200
    assert w.req("/api/passkey/register", {"code": code})[1]["error"] == "passkey_invite"               # 한 번만
    code = passkey.new_invite(w.pk.path, w.t)
    w.t += passkey.INVITE_SEC
    assert w.req("/api/passkey/register", {"code": code})[1]["error"] == "passkey_invite"
    for _ in range(5):
        st = w.req("/api/passkey/register", {"code": "x"})[0]
    assert st == 423


def test_one_number_makes_one_passkey_even_when_two_start(w):
    code = passkey.new_invite(w.pk.path, w.t)
    a, b = Device(), Device()
    first = a.create(w.req("/api/passkey/register", {"code": code})[1])
    second = b.create(w.req("/api/passkey/register", {"code": code})[1])
    assert w.req("/api/passkey/finish", first)[0] == 422 and w.req("/api/passkey/finish", second)[0] == 422      # 나중 문제가 앞의 것을 지움
    assert not w.pk.active()


@pytest.mark.parametrize("bad", [
    {"flags": 0x41}, {"flags": 0x05}, {"origin": "https://evil.example"}, {"origin": "http://pc-a.example.ts.net:8765"},
    {"crossOrigin": True}, {"topOrigin": "https://evil.example"}])
def test_a_wrong_registration_stores_nothing(w, bad):
    assert w.register(**bad)[1][0] == 422 and not w.pk.active()


@pytest.mark.parametrize("bad", [
    {"flags": 0x01}, {"flags": 0x04}, {"origin": "https://evil.example"}, {"rp": "evil.example"}, {"kind": "webauthn.create"},
    {"crossOrigin": True}, {"topOrigin": "https://a.example"}])
def test_a_wrong_answer_approves_nothing(w, bad):
    dev, _ = w.register()
    w.risky()
    assert w.req("/api/approve/totp", {"passkey": dev.get(w.ask("approve"), **bad)})[1]["error"] == "passkey_wrong"
    assert w.risky()[0] == 403


def test_a_signature_belongs_to_one_job(w):
    dev, _ = w.register()
    w.risky()
    proof = dev.get(w.ask("approve"))
    w.save(recording__video__fps=30)                                              # 화면이 A 로 서명받고 B 를 하려 함
    assert w.req("/api/approve/totp", {"passkey": proof})[0] == 422
    w.risky()
    late = dev.get(w.ask("approve"))
    w.t += passkey.CHALLENGE_SEC
    assert w.req("/api/approve/totp", {"passkey": late})[0] == 422
    one = dev.get(w.ask("control", action="unblock", ip="100.64.0.9", device="a"))
    assert w.req("/api/control", {"action": "block", "ip": "100.64.0.9", "device": "a", "passkey": one})[0] == 422


def test_another_key_or_a_changed_signature_fails(w):
    dev, _ = w.register()
    w.risky()
    p = Device().get(w.ask("approve"))
    assert w.req("/api/approve/totp", {"passkey": p})[0] == 422
    p = Device().get(w.ask("approve"))
    assert w.req("/api/approve/totp", {"passkey": {**p, "id": b64(dev.id)}})[0] == 422
    for junk in ({}, {"id": 1}, {"id": "x", "client": "!!", "auth": "", "sig": ""}, "text", []):
        w.ask("approve")
        assert w.req("/api/approve/totp", {"passkey": junk})[0] in (422, 423)


def test_a_cloned_key_is_noticed(w):
    dev, _ = w.register(Device(count=5))
    for n, want in ((6, 200), (6, 422), (5, 422), (7, 200)):
        dev.count = n
        w.risky()
        w.save(recording__video__fps=20 + n)
        assert w.req("/api/approve/totp", {"passkey": dev.get(w.ask("approve"))})[0] == want


def test_high_work_no_longer_takes_the_app_code(w):
    body = {"action": "block", "ip": "100.64.0.9", "device": "laptop"}
    assert w.req("/api/control", {**body, "code": w.app()})[0] == 200             # 등록하기 전에는 예전처럼
    dev, _ = w.register()
    assert w.req("/api/control", {**body, "code": w.app()})[1]["error"] == "passkey_only"
    assert w.req("/api/control", {**body, "passkey": dev.get(w.ask("control", **body))})[0] == 200
    w.risky()
    assert w.req("/api/approve/totp", {"code": w.app()})[0] == 200                # 보통 승인은 코드로도
    w.risky()
    w.alarm.ring("시험")
    st, b = w.req("/api/gate")
    assert b["step"] == "totp" and b["alarm"]["passkey"]
    assert w.req("/api/gate/totp", {"code": w.app()})[1]["error"] == "passkey_only"
    assert w.req("/api/gate/totp", {"passkey": dev.get(w.req("/api/gate/passkey", {})[1])})[1]["step"] == "done"
    w.risky()
    assert w.req("/api/approve/totp", {"code": w.app()})[1]["error"] == "passkey_only"
    assert w.req("/api/approve/totp", {"passkey": dev.get(w.ask("approve"))})[0] == 200
    assert w.req("/api/control", {"action": "clear", "ip": "", "device": "", "passkey": dev.get(w.ask("control", action="clear", ip="", device=""))})[0] == 200
    assert not w.alarm.on


def test_no_new_passkey_during_an_alarm(w):
    code = passkey.new_invite(w.pk.path, w.t)
    w.alarm.ring("시험")
    w.req("/api/gate/totp", {"code": w.app()})
    assert w.req("/api/passkey/register", {"code": code})[1]["error"] == "strong_alarm"


def test_losing_https_or_the_file_does_not_open_the_lower_way(w):
    w.register()
    body = {"action": "block", "ip": "100.64.0.9", "device": "laptop"}
    w.origin = ""
    assert w.req("/api/control", {**body, "code": w.app()})[1]["error"] == "passkey_only"
    assert w.req("/api/passkey/start", {"for": "control", **body})[1]["error"] == "passkey_off"
    w.origin = ORIGIN
    w.pk.path.write_text("{", encoding="utf-8")
    assert w.req("/api/control", {**body, "code": w.app()})[1]["error"] == "passkey_only"


def test_a_new_phone_drops_the_old_passkeys(w):
    dev, _ = w.register()
    w.key = totp.new_secret()
    assert not w.pk.active() and not w.pk.required()
    w.risky()
    assert w.ask("approve")["error"] == "nothing"


def test_pc_only_settings_take_the_passkey_instead_of_the_certificate(w):
    dev, _ = w.register()
    st, b = w.save(admin_server__port=9000)
    assert b["strong"] and b["passkey"]
    mail = w.mail()
    cert = {"mail": mail, "sig": sign(w.cert, PASS, w.chal), "code": w.app()}
    assert w.req("/api/strong", cert)[0] == 422                                   # 인증서로는 이제 안 됨
    assert w.req("/api/strong", {**cert, "code": w.app(), "mail": "x" * 24, "passkey": dev.get(w.ask("strong"))})[0] == 422
    assert w.req("/api/strong", {"mail": mail, "code": "000000", "passkey": dev.get(w.ask("strong"))})[0] == 422
    assert w.req("/api/strong", {"mail": mail, "code": w.app(), "passkey": dev.get(w.ask("strong"))})[0] == 200
    assert w.save(admin_server__port=9000)[0] == 200
    w.save(admin_server__port=9001)
    assert w.ask("approve")["error"] == "nothing"                                 # 보통 승인용 서명으로 바꿔 쓰지 못함


def test_mail_alone_can_be_registered_when_a_passkey_exists(w):
    w.register()
    d = json.loads(w.path.read_text(encoding="utf-8"))
    w.path.write_text(json.dumps({**d, "cert": ""}), encoding="utf-8")
    assert w.strong.why_not() == "" and w.strong.public()["id"] == ""
    w.pk.path.unlink()
    assert "패스키도 없" in w.strong.why_not()


@pytest.mark.parametrize("raw", [b"", b"\xff", b"\x5f", b"\x9b" + b"\xff" * 8, b"\xa2\x01\x01\x01\x02", b"\x81" * 50, b"\x44ab", b"\xfa\x00\x00\x00\x00"])
def test_broken_cbor_is_refused(raw):
    with pytest.raises(passkey.Bad):
        passkey.cbor(raw)


# -- 서버 PC 창 ---------------------------------------------------------------------
class Pc:
    def __init__(self, tmp, answers, *, tty=True, wait=lambda pc: None):
        self.said, self.t = [], 1_800_000_000.0
        self.alarm = AL.Alarm(secret=lambda: KEY, now=lambda: self.t)
        self.pk = passkey.Passkeys(tmp / "p" / "passkeys.json", origin=lambda: ORIGIN, totp_secret=lambda: KEY, now=lambda: self.t)
        ans = iter(answers)

        def sleep(_s):
            self.t += 2
            wait(self)

        def ask(_q):
            self.t += 30
            x = next(ans)
            return totp.code_at(KEY, int(self.t // 30)) if x == "APP" else x
        self.i = invite.Inviter(self.alarm, control.Control(None), local.Tries(tmp / "t.json", lambda: self.t), audit.Audit(tmp / "a.jsonl"),
                                self.pk, ask=ask, say=self.said.append, tty=lambda: tty, sleep=sleep)

    def number(self):
        return re.search(r"등록 번호: (\S+)", "\n".join(self.said))[1]


def test_the_pc_shows_a_number_and_says_who_used_it(tmp_path):
    def phone(pc):
        if not pc.pk.active():
            code = pc.number().replace("-", "")
            assert pc.pk.invited(code)
            pc.pk.finish("s", Device().create(pc.pk.start("s", code)), name="my-phone")
    pc = Pc(tmp_path, ["APP"], wait=phone)
    assert pc.i.run() == 0 and "my-phone" in pc.said[-1]
    pc2 = Pc(tmp_path, ["APP"])
    assert pc2.i.run(remove=True) == 0 and not pc2.pk.active()


def test_the_number_dies_with_the_window(tmp_path):
    def closed(pc):
        raise KeyboardInterrupt
    pc = Pc(tmp_path, ["APP"], wait=closed)
    with pytest.raises(KeyboardInterrupt):
        pc.i.run()
    assert not pc.pk.invited(pc.number().replace("-", ""))
    assert Pc(tmp_path, ["APP"]).i.run() == 1                                      # 아무도 안 쓰면 끝
    assert Pc(tmp_path, [""]).i.run() == 1 and Pc(tmp_path, [], tty=False).i.run() == 1


def test_the_script_keeps_the_rules():
    t = (ROOT / "scripts" / "admin_passkey.bat").read_bytes().decode("ascii")
    assert '"%PY%" -m syncnote admin-passkey %*\r\n' in t
    assert "exit /b %SN_PASSKEY_RC%" in t
