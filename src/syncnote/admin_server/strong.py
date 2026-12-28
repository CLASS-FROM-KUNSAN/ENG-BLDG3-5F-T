"""강한 승인 — 서버 PC 전용 설정(settings.PC_ONLY)을 웹에서 바꿀 때만. 셋이 **모두** 맞아야 함.

1. 메일 토큰(24자): 본체가 직접 보냄. 메일에 **바뀌는 설정과 값**을 적으므로, 화면이 거짓말을 해도 메일에서 드러남
2. 패스키(passkey.py). 등록하지 않았으면 이 PC 가 발급한 인증서: 개인 키는 비밀번호로 잠근 파일에만 있음(서버에는 공개 부분만). 브라우저가 이번 요청에 서명함
3. 인증 앱 코드(core._totp)

셋 다 작업 내용(digest) 하나에 묶이고 한 번 쓰면 끝. 경보·잠금 중에는 안 됨. 발급은 서버 PC 의 scripts\\admin_cert.bat(issue.py).
인증 앱을 새로 등록하면(폰 분실) 인증서도 저절로 못 씀 — 같은 폰에 있었을 수 있으므로.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets as _rand
import smtplib
import ssl
import string
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from ..logging_setup import get as get_logger

log = get_logger("admin_server.strong")

CODE_SEC, GAP_SEC, HOUR_MAX = 10 * 60, 30, 10
TOKEN_LEN = 24
# 메일에서 길게 눌러 복사하므로, 앱이 링크·주소로 바꾸거나 거기서 줄을 끊는 기호(@ . : / - _ * < > &)와 닮은 글자(0 O 1 l I)는 뺌
KINDS = tuple("".join(c for c in k if c not in "0O1lI") for k in (string.ascii_uppercase, string.ascii_lowercase, string.digits)) + ("!#%+=?",)
ISSUE = "서버 PC에서 scripts\\admin_cert.bat 을 실행하세요."
FORMAT, ITER, DAYS = "sync-note-cert-v1", 600_000, 365


class MailError(Exception):
    """메일을 보내지 못함. 글은 사람에게 보여 줄 것(주소·비밀번호 없음)."""


def path_of(state: Path) -> Path:
    return Path(state) / "admin_server" / "strong.json"


def mail_password() -> str:
    from .. import secrets
    return secrets.get("admin_mail", required=False) or ""


def app_mark(totp_secret: str) -> str:
    """지금 인증 앱의 표시. 비밀값은 160비트 무작위라 해시에서 되돌릴 수 없음."""
    return hashlib.sha256(b"sync-note-strong-app|" + totp_secret.encode()).hexdigest() if totp_secret else ""


def new_token() -> str:
    """메일 토큰: 대문자·소문자·숫자·특수기호가 모두 들어감. 양 끝은 글자나 숫자(기호로 끝나면 복사할 때 빠지기 쉬움)."""
    every = "".join(KINDS)
    while True:                                       # 조건에 맞을 때까지 통째로 다시 뽑음(자리를 고정하면 고르게 뽑히지 않음)
        t = "".join(_rand.choice(every) for _ in range(TOKEN_LEN))
        if all(any(c in k for c in t) for k in KINDS) and t[0] not in KINDS[3] and t[-1] not in KINDS[3]:
            return t


def mask(addr: str) -> str:
    name, _, host = addr.partition("@")
    return f"{name[:2]}{'*' * max(1, len(name) - 2)}@{host}"


# -- 메일 ------------------------------------------------------------------------
def send_mail(box: dict, password: str, subject: str, text: str) -> None:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = box["from"], box["to"], subject
    m.set_content(text)
    ctx = ssl.create_default_context()
    try:
        if box["port"] == 465:
            s = smtplib.SMTP_SSL(box["host"], 465, timeout=20, context=ctx)
        else:
            s = smtplib.SMTP(box["host"], box["port"], timeout=20)
        with s:
            if box["port"] != 465:
                s.starttls(context=ctx)               # 암호화가 안 되면 비밀번호를 보내지 않음
            s.login(box["from"], password)
            s.send_message(m)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError("메일 서버가 로그인을 거절했습니다. 앱 비밀번호가 바뀌었거나 지워졌는지 확인하세요.") from exc
    except (smtplib.SMTPException, ssl.SSLError) as exc:
        raise MailError(f"메일 서버가 받지 않았습니다({type(exc).__name__}).") from exc
    except OSError as exc:
        raise MailError("메일 서버에 연결하지 못했습니다. 이 망이 메일 포트를 막고 있을 수 있습니다.") from exc


# -- 인증서 ----------------------------------------------------------------------
def make_cert(pc: str, passphrase: str, *, now: datetime | None = None, iterations: int = ITER) -> tuple[str, dict]:
    """(서버에 둘 인증서 PEM, 사용자에게 줄 파일 내용). 개인 키는 잠긴 채로만 나감."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.x509.oid import NameOID
    now = now or datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"sync-note {pc}"[:64])])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=DAYS))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True).sign(key, hashes.SHA256()))
    der = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    salt, iv = _rand.token_bytes(16), _rand.token_bytes(12)
    lock = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iterations, 32)
    pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")

    def b64(b: bytes) -> str:
        return base64.b64encode(b).decode("ascii")
    return pem, {"format": FORMAT, "pc": pc, "id": cert_id(pem), "cert": pem, "iter": iterations, "salt": b64(salt),
                 "iv": b64(iv), "key": b64(AESGCM(lock).encrypt(iv, der, None))}


def _load(pem: str):
    from cryptography import x509
    return x509.load_pem_x509_certificate(pem.encode("ascii"))


def cert_id(pem: str) -> str:
    from cryptography.hazmat.primitives import hashes
    return _load(pem).fingerprint(hashes.SHA256()).hex()[:16]


def signed(pem: str, message: str, sig: str) -> bool:
    """WebCrypto 의 서명(r||s 64바이트, base64)이 이 인증서의 것인지."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    try:
        raw = base64.b64decode(sig, validate=True)
    except (binascii.Error, ValueError):
        return False
    if len(raw) != 64:
        return False
    der = utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    try:
        _load(pem).public_key().verify(der, message.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
        return True
    except InvalidSignature:
        return False


# -- 상태 ------------------------------------------------------------------------
@dataclass
class _Ask:
    digest: str
    challenge: str
    code: bytes
    until: float


class Strong:
    def __init__(self, path: Path | None = None, *, totp_secret: Callable[[], str] = lambda: "",
                 password: Callable[[], str] = mail_password, send: Callable[[dict, str, str, str], None] = send_mail,
                 now: Callable[[], float] = time.time, passkey: Callable[[], bool] = lambda: False) -> None:
        self.passkey = passkey                          # 패스키를 등록했으면 인증서 대신 그것만 받음
        self.path, self.totp_secret, self.password, self.send, self.now = path, totp_secret, password, send, now
        self._asks: dict[str, _Ask] = {}
        self._sent: list[float] = []
        self._lock = threading.Lock()

    def box(self) -> dict | None:
        """등록한 것. 없거나 모양이 틀리면 None."""
        if self.path is None:
            return None
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            ok = all(isinstance(d[k], str) and d[k] for k in ("to", "from", "host", "app")) and isinstance(d["cert"], str) and isinstance(d["port"], int)
            return d if ok else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def cert_now(self) -> str:
        """지금 쓸 수 있는 인증서(PEM). 없거나, 만료됐거나, 인증 앱을 바꾸기 전 것이면 빈 값."""
        d = self.box()
        if d is None or not d["cert"] or not hmac.compare_digest(d["app"], app_mark(self.totp_secret())):
            return ""
        try:
            return d["cert"] if _load(d["cert"]).not_valid_after_utc.timestamp() >= self.now() else ""
        except ValueError:
            return ""

    def mail_why(self) -> str:
        """메일을 보낼 수 없는 까닭(인증서·패스키와는 상관없이). 보낼 수 있으면 빈 값."""
        return "" if self.box() is not None and self.password() else "메일을 등록하지 않았습니다. " + ISSUE

    def save_box(self, box: dict, *, cert: str) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".new")
        tmp.write_text(json.dumps({**{k: box[k] for k in ("to", "from", "host", "port")}, "cert": cert, "app": app_mark(self.totp_secret())},
                                  ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def _quota(self) -> None:
        """메일을 마구 보내는 데 쓰이지 않게(설정 변경과 로그인을 합쳐서). MailError."""
        t = self.now()
        with self._lock:
            self._sent = [x for x in self._sent if t - x < 3600]
            if self._sent and t - self._sent[-1] < GAP_SEC:
                raise MailError(f"방금 보냈습니다. {int(GAP_SEC - (t - self._sent[-1])) + 1}초 뒤에 다시 받으세요.")
            if len(self._sent) >= HOUR_MAX:
                raise MailError("한 시간에 보낼 수 있는 수를 넘었습니다. 나중에 다시 하세요.")
            self._sent.append(t)

    def send_login(self, *, device: str, ip: str, server: str, why: list[str]) -> tuple[str, str]:
        """로그인 추가 확인의 메일 토큰 → (토큰, 가린 주소). MailError."""
        d = self.box()
        if d is None or self.mail_why():
            raise MailError(self.mail_why())
        self._quota()
        code = new_token()
        self.send(d, self.password(), "[sync-note] 관리 서버 접속 확인", (
            f"누군가 관리 서버({server})에 들어오려고 합니다. 학번과 PC 계정은 맞았습니다.\n\n기기 {device} ({ip})\n"
            f"시각 {datetime.fromtimestamp(self.now()):%Y-%m-%d %H:%M:%S}\n더 확인하는 까닭: {', '.join(why)}\n\n"
            f"토큰(전체를 복사해 붙여 넣으세요)\n{code}\n\n직접 한 것이 아니면 토큰을 아무에게도 알려 주지 말고 학교와 Windows 비밀번호를 바꾸세요.\n"
            f"토큰은 {CODE_SEC // 60}분 안에 한 번 쓸 수 있습니다.\n"))
        return code, mask(d["to"])

    def why_not(self) -> str:
        """쓸 수 없는 까닭과 할 일. 쓸 수 있으면 빈 값."""
        d = self.box()
        if d is None:
            return "아직 이 PC의 인증서와 메일을 등록하지 않았습니다. " + ISSUE
        if not hmac.compare_digest(d["app"], app_mark(self.totp_secret())):
            return "인증 앱이 없거나 새로 등록돼 예전 인증서를 쓸 수 없습니다. " + ISSUE
        if not self.password():
            return "메일을 보낼 앱 비밀번호가 없습니다. " + ISSUE
        if self.passkey():
            return ""
        if not d["cert"]:
            return "이 PC의 인증서도 패스키도 없습니다. " + ISSUE
        try:
            if _load(d["cert"]).not_valid_after_utc.timestamp() < self.now():
                return "인증서가 만료됐습니다. " + ISSUE
        except ValueError:
            return "인증서를 읽을 수 없습니다. " + ISSUE
        return ""

    def public(self) -> dict:
        why = self.why_not()
        d = self.box() if not why else None
        return {"ready": not why, "why": why, "id": cert_id(d["cert"]) if d and d["cert"] and not self.passkey() else "", "to": mask(d["to"]) if d else ""}

    # -- 메일 토큰 ------------------------------------------------------------------
    def ask(self, sid: str, digest: str, lines: list[str], *, device: str, ip: str, server: str) -> dict:
        """코드를 만들어 메일로 보냄 → 화면에 줄 것. MailError."""
        d, t = self.box(), self.now()
        if d is None or self.why_not():
            raise MailError(self.why_not())
        self._quota()
        with self._lock:
            self._asks.pop(sid, None)
        code = new_token()
        chal = f"{FORMAT}|{_rand.token_hex(16)}|{digest}|{cert_id(d['cert']) if d['cert'] else ''}"
        text = (f"관리 서버({server})에서 서버 PC 전용 설정을 바꾸려고 합니다.\n\n바뀌는 것\n" + "\n".join(f"- {x}" for x in lines)
                + f"\n\n확인값 {digest[:8]}\n기기 {device} ({ip})\n시각 {datetime.fromtimestamp(t):%Y-%m-%d %H:%M:%S}\n\n"
                f"토큰(전체를 복사해 붙여 넣으세요)\n{code}\n\n위 내용이 직접 하려던 것과 다르면 토큰을 넣지 말고, 관리 화면에서 긴급 잠금을 누르세요.\n"
                f"토큰은 {CODE_SEC // 60}분 안에 이 변경에만 한 번 쓸 수 있습니다. 아무에게도 알려 주지 마세요.\n")
        self.send(d, self.password(), f"[sync-note] 서버 PC 전용 설정 변경 확인 ({digest[:8]})", text)
        with self._lock:
            self._asks[sid] = _Ask(digest, chal, hashlib.sha256(code.encode()).digest(), t + CODE_SEC)
            self._asks = {k: v for k, v in self._asks.items() if v.until > t}
        return {"challenge": chal, "to": mask(d["to"]), "expires_in": CODE_SEC, "check": digest[:8]}

    def check(self, sid: str, digest: str, code: str, sig: str, *, cert: bool = True) -> str:
        """맞으면 빈 값. 틀리면 expired · cert · mail. 아직 쓴 것으로 치지 않음(use 가 함)."""
        d = self.box()
        with self._lock:
            a = self._asks.get(sid)
        if a is None or d is None or self.now() >= a.until or a.digest != digest:
            return "expired"
        if cert and not signed(d["cert"], a.challenge, sig):
            return "cert"
        return "" if hmac.compare_digest(a.code, hashlib.sha256(code.encode()).digest()) else "mail"

    def use(self, sid: str, digest: str) -> bool:
        """한 번만 True."""
        with self._lock:
            a = self._asks.pop(sid, None)
        return a is not None and a.digest == digest and self.now() < a.until

    def drop(self, sid: str) -> None:
        with self._lock:
            self._asks.pop(sid, None)
