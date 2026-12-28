"""로그인 추가 확인 — 처음 보는 기기 · 비정상 접속 · 경보일 때만 학번과 PC 계정 뒤에 네 가지를 더 물음. 넷 다 맞아야 들어옴.

  owner   [admin_server] repo 소유자의 비공개 메일 주소
  server  이 PC 의 기기 이름 · 운영체제 · 버전
  mail    메일로 보낸 무작위 토큰
  report  GitHub 비공개 보안 권고에 올린 무작위 토큰

앞의 둘은 아는 사람이 있을 수 있는 것이라(기기 이름은 주소에도 보임) 모르는 사람이 메일과 권고를 마구 보내게 하지 못하는 문턱입니다.
실제로 막는 것은 뒤의 둘 — 메일함과 GitHub 계정을 둘 다 가져야 함. 패스키는 이 넷을 건너뜁니다(passkey.py).

등록(서버 PC 의 scripts\\admin_login.bat)하기 전에는 켜지지 않습니다. 등록한 뒤 메일이나 GitHub 가 안 되면 **열지 않고** 막습니다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import platform
import re
import secrets as _rand
import socket
import sys
import threading
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path

from ..logging_setup import get as get_logger
from .local import bare

log = get_logger("admin_server.stepup")

STEPS = ("owner", "server", "mail", "report")
NAMES = {"owner": "소유자 메일", "server": "서버 PC 정보", "mail": "메일 토큰", "report": "GitHub 토큰"}
SETUP = "서버 PC에서 scripts\\admin_login.bat 을 실행하세요."
TOKEN_SEC = 10 * 60
RISK_SEC, FAILS = 3600, 3                    # 한 시간 안에 이만큼 틀린 주소는 비정상으로 봄
KNOWN_SEC, MAX_KNOWN = 90 * 86400, 100       # 이만큼 안 들어온 기기는 다시 처음 보는 기기


def path_of(state: Path) -> Path:
    return Path(state) / "admin_server" / "login_extra.json"


# -- 소유자 메일 ------------------------------------------------------------------
def norm_mail(text: str) -> str:
    return bare(text).casefold()


def mail_hash(addr: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", norm_mail(addr).encode("utf-8"), bytes.fromhex(salt), 200_000).hex()


def make_record(owner: str, addr: str, now: float) -> dict:
    salt = _rand.token_hex(16)
    return {"owner": owner.lower(), "salt": salt, "hash": mail_hash(addr, salt), "at": int(now)}


# -- 이 PC ---------------------------------------------------------------------
def pc_facts() -> dict:
    """{"name", "os", "versions"}. 버전은 winver 에 나오는 이름(24H2)이나 빌드 번호 어느 쪽이든."""
    name, osname, versions = socket.gethostname(), platform.system(), {platform.release()}
    if sys.platform == "win32":
        import winreg
        v = sys.getwindowsversion()
        osname, versions = "Windows " + ("11" if v.build >= 22000 else str(v.major)), {str(v.build)}
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
                for key in ("DisplayVersion", "ReleaseId"):
                    try:
                        versions.add(str(winreg.QueryValueEx(k, key)[0]))
                        break                                # ReleaseId 는 21H1 부터 2009 에 멈춰 있어 이름이 없을 때만
                    except OSError:
                        continue
                versions.add(f"{v.build}.{winreg.QueryValueEx(k, 'UBR')[0]}")
        except OSError:
            pass
    return {"name": name, "os": osname, "versions": versions}


def _flat(text: object) -> str:
    return re.sub(r"[\s_()\-]", "", unicodedata.normalize("NFKC", str(text))).casefold()


_EDITION = r"(home|pro|education|enterprise|홈|프로|에듀케이션|엔터프라이즈)?"


def same_pc(given: dict, real: dict) -> bool:
    name = _flat(given.get("name", "")) == _flat(real["name"])
    os_ = re.sub(r"^(microsoft)?(windows|윈도우즈|윈도우|윈도|win)", "windows", _flat(given.get("os", "")))
    osname = re.fullmatch(re.escape(_flat(real["os"])) + _EDITION, os_) is not None
    ver = re.sub(r"^(버전|version|빌드|build|osbuild|os빌드)", "", _flat(given.get("version", ""))).removeprefix("10.0.")
    version = ver in {_flat(v) for v in real["versions"]}        # 하나만 정확히. 여러 개를 늘어놓은 것은 안 맞음
    return name and osname and version


class StepUp:
    def __init__(self, path: Path | None = None, *, owner: str = "", mail_why: Callable[[], str] = lambda: "",
                 report_ready: Callable[[], bool] = lambda: False, facts: Callable[[], dict] = pc_facts,
                 now: Callable[[], float] = time.time) -> None:
        self.path, self.owner, self.mail_why, self.report_ready = path, owner.lower(), mail_why, report_ready
        self.facts, self.now = facts, now
        self._lock = threading.RLock()
        self._bad: dict[str, list[float]] = {}               # 주소 → 틀린 때
        self._odd: dict[str, float] = {}                     # 주소 → 수상한 쿠키를 본 때
        self._mem: dict[str, dict] = {}

    # -- 등록 --------------------------------------------------------------------
    def registered(self) -> bool:
        """등록했나. 파일이 망가졌어도 등록한 것으로 봄(지우거나 고장 내서 끄지 못하게는 아니고, 조용히 꺼지지 않게)."""
        return self.path is not None and self.path.exists()

    def _record(self) -> dict | None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8")) if self.path is not None else {}
            return d if all(isinstance(d[k], str) for k in ("owner", "salt", "hash")) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def why_not(self) -> str:
        d = self._record()
        if d is None:
            return "추가 확인 정보를 읽을 수 없습니다. " + SETUP
        if d["owner"] != self.owner:
            return "config.toml 의 저장소 소유자가 등록한 때와 다릅니다. " + SETUP
        if self.mail_why():
            return "확인 메일을 보낼 수 없습니다. " + SETUP
        return "" if self.report_ready() else "GitHub 토큰을 올릴 저장소가 없습니다. " + SETUP

    def is_owner(self, addr: str) -> bool:
        d = self._record()
        return d is not None and len(addr) <= 254 and hmac.compare_digest(mail_hash(addr, d["salt"]), d["hash"])

    def is_server(self, given: dict) -> bool:
        return all(isinstance(given.get(k), str) and len(given[k]) <= 100 for k in ("name", "os", "version")) and same_pc(given, self.facts())

    # -- 아는 기기 ------------------------------------------------------------------
    def _known(self) -> dict[str, dict]:
        if self.path is None:
            return self._mem
        try:
            d = json.loads(self.path.with_name("known_devices.json").read_text(encoding="utf-8"))
            return {str(k): v for k, v in d.items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            return {}                                        # 못 읽으면 모두 처음 보는 기기

    def _keep(self, d: dict[str, dict]) -> None:
        if self.path is None:
            self._mem = d
            return
        p = self.path.with_name("known_devices.json")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".new")
            tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
        except OSError as exc:
            log.warning("아는 기기를 적지 못했습니다(다음에 다시 확인함): %s", exc)

    def welcome(self, name: str, ip: str) -> None:
        """다 통과한 기기. 이 주소의 수상한 기록도 지움."""
        with self._lock:
            d = {k: v for k, v in self._known().items() if self.now() - float(v.get("at", 0)) < KNOWN_SEC}
            d[name.casefold()] = {"ip": ip, "at": int(self.now())}
            self._keep(dict(sorted(d.items(), key=lambda x: -x[1]["at"])[:MAX_KNOWN]))
            self._bad.pop(ip, None)
            self._odd.pop(ip, None)

    def forget(self, name: str) -> None:
        with self._lock:
            d = self._known()
            if d.pop(name.casefold(), None) is not None:
                self._keep(d)

    # -- 비정상인가 -------------------------------------------------------------------
    def failed(self, ip: str) -> None:
        with self._lock:
            t = self.now()
            self._bad = {k: [x for x in v if t - x < RISK_SEC] for k, v in self._bad.items() if t - v[-1] < RISK_SEC}
            self._bad.setdefault(ip, []).append(t)

    def odd(self, ip: str) -> None:
        with self._lock:
            self._odd[ip] = self.now()

    def reasons(self, name: str, ip: str, *, alarm: bool) -> list[str]:
        """추가로 물을 까닭. 없으면 빈 목록."""
        with self._lock:
            t, out, dev = self.now(), [], self._known().get(name.casefold())
            if alarm:
                out.append("경보 중입니다")
            if dev is None or t - float(dev.get("at", 0)) >= KNOWN_SEC:
                out.append("처음 접속하는 기기입니다")
            elif dev.get("ip") != ip:
                out.append("이 기기의 주소가 지난번과 다릅니다")
            if len([x for x in self._bad.get(ip, []) if t - x < RISK_SEC]) >= FAILS:
                out.append("최근에 여러 번 틀렸습니다")
            if t - self._odd.get(ip, -1e18) < RISK_SEC:
                out.append("끝난 접속의 쿠키가 이 기기에서 다시 왔습니다")
            return out
