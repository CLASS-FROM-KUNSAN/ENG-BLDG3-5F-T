"""패스키(WebAuthn) — 인증 앱 코드보다 높은 단계. Face ID · 지문 · Windows Hello 로 확인하고, 개인 키는 기기 밖으로 나오지 않음.

코드와 다른 점: 받아 적을 값이 없어 가짜 화면에 넘겨줄 것이 없고, 서명이 이 서버의 https 주소와 **작업 하나**에 묶임.

등록해 두면 경보 해제 · 기기 차단 · 경보 중 접속과 승인 · 서버 PC 전용 설정은 **패스키로만** 됩니다. 인증 앱 코드는 보통 승인에만.
낮은 길을 열어 두면 높은 단계가 소용없으므로, https 를 못 쓸 때도 코드로 내려가지 않습니다(서버 PC 의 스크립트로).

등록: 서버 PC 의 scripts\\admin_passkey.bat 이 인증 앱을 확인하고 번호를 보여 줌 → 접속한 기기에서 그 번호를 넣고 만듦.
인증 앱을 새로 등록하면(폰 분실) 예전 패스키는 저절로 못 씀.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets as _rand
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ..logging_setup import get as get_logger
from .strong import app_mark

log = get_logger("admin_server.passkey")
CHALLENGE_SEC, INVITE_SEC, MAX_KEYS = 3 * 60, 10 * 60, 10
UP, UV, AT = 0x01, 0x04, 0x40
ES256, RS256 = -7, -257                              # Windows Hello(TPM)는 RS256 만 되는 PC 가 있음
SETUP = "서버 PC에서 scripts\\admin_passkey.bat 을 실행하세요."


class Bad(Exception):
    """확인하지 못함. 글은 로그용이고 화면에는 보내지 않음."""


def path_of(state: Path) -> Path:
    return Path(state) / "admin_server" / "passkeys.json"


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def unb64(t: object) -> bytes:
    if not isinstance(t, str) or len(t) > 4000:
        raise Bad("base64")
    try:
        return base64.b64decode(t + "=" * (-len(t) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise Bad("base64") from exc


# -- CBOR(등록 응답에 쓰이는 만큼만. 길이를 정하지 않은 것·소수·꼬리표는 거절) ---------------------------------
def cbor(data: bytes, at: int = 0, depth: int = 0) -> tuple[object, int]:
    """(값, 다음 위치)."""
    if depth > 6 or at >= len(data):
        raise Bad("cbor")
    kind, n, at = data[at] >> 5, data[at] & 31, at + 1
    if n >= 24:
        size = {24: 1, 25: 2, 26: 4, 27: 8}.get(n)
        if size is None or at + size > len(data):
            raise Bad("cbor")
        n, at = int.from_bytes(data[at:at + size], "big"), at + size
    if kind in (0, 1):
        return (n if kind == 0 else -1 - n), at
    if kind in (2, 3):
        if at + n > len(data):
            raise Bad("cbor")
        raw = data[at:at + n]
        try:
            return (raw if kind == 2 else raw.decode("utf-8")), at + n
        except UnicodeDecodeError as exc:
            raise Bad("cbor") from exc
    if kind not in (4, 5) or n > 64:
        raise Bad("cbor")
    items: list = []
    for _ in range(n * (kind - 3)):
        v, at = cbor(data, at, depth + 1)
        items.append(v)
    if kind == 4:
        return items, at
    keys = items[::2]
    if not all(isinstance(k, (int, str)) for k in keys) or len(set(keys)) != len(keys):
        raise Bad("cbor")
    return dict(zip(keys, items[1::2], strict=True)), at


def _public_pem(cose: object) -> str:
    """COSE 열쇠 → PEM. ES256(P-256) 과 RS256 만."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    if not isinstance(cose, dict):
        raise Bad("cose")
    try:
        if cose.get(1) == 2 and cose.get(3) == ES256 and cose.get(-1) == 1:
            x, y = cose[-2], cose[-3]
            if len(x) != 32 or len(y) != 32:
                raise Bad("cose")
            key = ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()).public_key()
        elif cose.get(1) == 3 and cose.get(3) == RS256 and 256 <= len(cose[-1]) <= 512:
            key = rsa.RSAPublicNumbers(int.from_bytes(cose[-2], "big"), int.from_bytes(cose[-1], "big")).public_key()
        else:
            raise Bad("alg")
    except (KeyError, TypeError, ValueError) as exc:
        raise Bad("cose") from exc
    return key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")


def _signed(pem: str, message: bytes, sig: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, padding
    key = serialization.load_pem_public_key(pem.encode("ascii"))
    try:
        if isinstance(key, ec.EllipticCurvePublicKey):
            key.verify(sig, message, ec.ECDSA(hashes.SHA256()))
        else:
            key.verify(sig, message, padding.PKCS1v15(), hashes.SHA256())
        return True
    except InvalidSignature:
        return False


# -- 등록 번호(서버 PC 창 → 폰) -----------------------------------------------------------
_ABC = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"                 # 손으로 옮겨 적으므로 닮은 글자(0 O 1 I L)는 뺌


def new_invite(path: Path, now: float) -> str:
    """10분, 한 번 쓰는 번호. 파일에는 해시만."""
    code = "".join(_rand.choice(_ABC) for _ in range(10))
    p = path.with_name("passkey_invite.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"hash": hashlib.sha256(code.encode()).hexdigest(), "until": now + INVITE_SEC}), encoding="utf-8")
    return f"{code[:5]}-{code[5:]}"


@dataclass
class _Ask:
    kind: str                                            # create · get
    bound: str                                           # 무엇에 대한 확인인지
    challenge: str
    until: float


class Passkeys:
    def __init__(self, path: Path | None = None, *, origin: Callable[[], str] = lambda: "",
                 totp_secret: Callable[[], str] = lambda: "", label: str = "sync-note", now: Callable[[], float] = time.time) -> None:
        self.path, self.origin, self.totp_secret, self.label, self.now = path, origin, totp_secret, label, now
        self._asks: dict[str, _Ask] = {}
        self._lock = threading.RLock()

    # -- 저장 ---------------------------------------------------------------------
    def _read(self) -> dict:
        if self.path is None:
            return {"user": "", "keys": []}
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(d["user"], str) or not all(isinstance(k["id"], str) and isinstance(k["pem"], str) for k in d["keys"]):
                raise ValueError
            return d
        except FileNotFoundError:
            return {"user": "", "keys": []}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.error("패스키 파일을 읽을 수 없습니다: %s", type(exc).__name__)
            return {"user": "", "keys": [], "broken": True}

    def _write(self, d: dict) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".new")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def active(self) -> list[dict]:
        """지금 쓸 수 있는 것(지금 인증 앱과 함께 등록한 것)."""
        mark = app_mark(self.totp_secret())
        return [k for k in self._read()["keys"] if mark and hmac.compare_digest(str(k.get("app", "")), mark)]

    def required(self) -> bool:
        """높은 단계의 작업을 패스키로만 하나. 파일이 망가졌으면 그런 것으로 봄(코드로 내려가지 않게)."""
        return bool(self._read().get("broken")) or bool(self.active())

    def usable(self) -> bool:
        return bool(self.origin()) and bool(self.active())

    def public(self) -> dict:
        return {"required": self.required(), "usable": self.usable(), "https": bool(self.origin()),
                "keys": [{"name": k.get("name", ""), "at": k.get("at", 0)} for k in self.active()]}

    # -- 요청 만들기 -----------------------------------------------------------------
    def _new(self, sid: str, kind: str, bound: str) -> str:
        c, t = b64(_rand.token_bytes(32)), self.now()
        with self._lock:
            self._asks = {k: v for k, v in self._asks.items() if v.until > t}
            self._asks[sid] = _Ask(kind, bound, c, t + CHALLENGE_SEC)
        return c

    def _take(self, sid: str, kind: str, bound: str) -> _Ask:
        """맞든 틀리든 한 번만."""
        with self._lock:
            a = self._asks.pop(sid, None)
        if a is None or a.kind != kind or a.bound != bound or self.now() >= a.until:
            raise Bad("challenge")
        return a

    def _rp(self) -> str:
        return urlsplit(self.origin()).hostname or ""

    def ask(self, sid: str, bound: str) -> dict:
        """navigator.credentials.get 에 줄 것. bound 는 이 확인이 무엇에 대한 것인지."""
        return {"challenge": self._new(sid, "get", bound), "rpId": self._rp(), "timeout": CHALLENGE_SEC * 1000,
                "userVerification": "required", "allowCredentials": [k["id"] for k in self.active()]}

    # -- 등록 ---------------------------------------------------------------------
    def _invite(self) -> tuple[Path | None, dict]:
        p = self.path.with_name("passkey_invite.json") if self.path is not None else None
        try:
            return p, json.loads(p.read_text(encoding="utf-8")) if p is not None else {}
        except (OSError, ValueError):
            return p, {}

    def invited(self, code: str) -> bool:
        _p, d = self._invite()
        given = hashlib.sha256(code.upper().encode()).hexdigest()
        return isinstance(d.get("hash"), str) and self.now() < float(d.get("until", 0)) and hmac.compare_digest(d["hash"], given)

    def start(self, sid: str, code: str) -> dict:
        """navigator.credentials.create 에 줄 것. 번호는 부르는 쪽이 invited 로 먼저 확인."""
        with self._lock:
            d = self._read()
            if d.get("broken"):
                raise Bad("broken")
            if not d["user"]:                            # 같은 기기에서 다시 만들면 새로 하나 더 생기지 않게 늘 같은 값
                d["user"] = b64(_rand.token_bytes(16))
                self._write(d)
        bound = "create|" + hashlib.sha256(code.upper().encode()).hexdigest()
        return {"challenge": self._new(sid, "create", bound), "rp": {"id": self._rp(), "name": "sync-note 관리 서버"},
                "user": {"id": d["user"], "name": self.label, "displayName": self.label}, "algs": [ES256, RS256],
                "timeout": CHALLENGE_SEC * 1000, "excludeCredentials": [k["id"] for k in self.active()]}

    def finish(self, sid: str, resp: dict, *, name: str) -> dict:
        """만든 패스키를 확인하고 저장 → 저장한 것. Bad."""
        p, inv = self._invite()
        a = self._take(sid, "create", "create|" + str(inv.get("hash", "")))
        if self.now() >= float(inv.get("until", 0)):
            raise Bad("invite")
        self._client(resp, "webauthn.create", a.challenge)
        raw = unb64(resp.get("att"))
        att, end = cbor(raw)
        if end != len(raw) or not isinstance(att, dict) or not isinstance(att.get("authData"), bytes):
            raise Bad("attestation")
        auth = att["authData"]
        self._auth(auth)
        if not auth[32] & AT or len(auth) < 55:
            raise Bad("no key")
        n = int.from_bytes(auth[53:55], "big")
        cid = auth[55:55 + n]
        if not 16 <= len(cid) == n <= 1023 or b64(cid) != resp.get("id"):
            raise Bad("id")
        cose, _end = cbor(auth, 55 + n)
        key = {"id": b64(cid), "pem": _public_pem(cose), "count": int.from_bytes(auth[33:37], "big"), "name": name[:60],
               "at": int(self.now()), "app": app_mark(self.totp_secret())}
        with self._lock:
            d, mine = self._read(), self.active()
            if not key["app"] or d.get("broken") or len(mine) >= MAX_KEYS or any(k["id"] == key["id"] for k in d["keys"]) \
                    or self._invite()[1] != inv:
                raise Bad("store")
            p.unlink(missing_ok=True)                    # 번호는 한 번
            self._write({"user": d["user"], "keys": [*mine, key]})      # 못 쓰게 된 예전 것은 이때 치움
        return key

    # -- 확인 ---------------------------------------------------------------------
    def _client(self, resp: dict, kind: str, challenge: str) -> bytes:
        raw = unb64(resp.get("client"))
        try:
            c = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise Bad("client") from exc
        if not isinstance(c, dict) or c.get("type") != kind or c.get("crossOrigin") not in (None, False) or "topOrigin" in c:
            raise Bad("client")
        if not self.origin() or c.get("origin") != self.origin():
            raise Bad("origin")
        if not hmac.compare_digest(str(c.get("challenge", "")).encode(), challenge.encode()):
            raise Bad("challenge")
        return raw

    def _auth(self, auth: bytes) -> None:
        if len(auth) < 37 or not hmac.compare_digest(auth[:32], hashlib.sha256(self._rp().encode()).digest()):
            raise Bad("rp")
        if auth[32] & (UP | UV) != UP | UV:              # 만졌고, 얼굴·지문·PIN 으로 확인함
            raise Bad("uv")

    def check(self, sid: str, bound: str, resp: dict) -> dict:
        """이 접속이 바로 이 일(bound)에 대해 한 확인인지 → 쓴 패스키. 아니면 Bad."""
        a = self._take(sid, "get", bound)
        client = self._client(resp, "webauthn.get", a.challenge)
        auth, sig = unb64(resp.get("auth")), unb64(resp.get("sig"))
        self._auth(auth)
        with self._lock:
            key = next((k for k in self.active() if k["id"] == resp.get("id")), None)
            if key is None:
                raise Bad("unknown")
            if not _signed(key["pem"], auth + hashlib.sha256(client).digest(), sig):
                raise Bad("signature")
            n, was = int.from_bytes(auth[33:37], "big"), int(key.get("count", 0))
            if (n or was) and n <= was:                  # 복제된 열쇠일 수 있음. 동기화되는 패스키는 늘 0 이라 해당 없음
                raise Bad("count")
            if n != was:
                d = self._read()
                for k in d["keys"]:
                    if k["id"] == key["id"]:
                        k["count"] = n
                self._write(d)
        return key
