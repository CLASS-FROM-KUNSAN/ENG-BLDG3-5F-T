"""저장된 세션으로 Alfred 의 카메라 목록을 읽어 와, 고른 카메라를 config.toml 과 세션에 적습니다.

목록: 웹뷰어가 로그인 뒤 스스로 부르는 주소(…/device/camera)의 응답을 옆에서 읽기만 함(우리가 따로 요청하지 않음).
고르기: 웹뷰어는 화면 배치가 '1개' 일 때 순서의 맨 앞 카메라를 보여 줌. 그 둘(배치·순서)을 세션의 로컬 저장소에 적으면
클라우드에서 세션을 열어도 그 카메라가 뜸. 근거는 공개된 웹뷰어 스크립트(2026-12-28 확인) — Alfred 가 바꾸면 여기만 고치면 됨.

카메라 ID·이메일은 이 PC 의 데이터 폴더(alfred_cameras.json)와 config.toml 에만 둡니다. 관리 화면(웹)에는 가린 이메일과
카메라 이름, 짧은 열쇠(key)만 나가고, 열쇠로 되찾는 것은 서버가 합니다(목록에 없는 값은 적을 수 없음).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from .. import settings_schema as S
from ..logging_setup import get as get_logger
from . import identity, login, viewer

log = get_logger("alfred.cameras")

FILE = "alfred_cameras.json"
LIST_PATH = re.compile(r"/device/camera/?$")
WAIT_SEC = 40.0
K_ACCOUNT, K_DEVICE = "alfred.expect_account", "alfred.expect_device"


class Failed(RuntimeError):
    """목록을 읽지 못함. 글은 사람에게 그대로 보임."""


def key(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def parse(data) -> list[dict]:
    """웹뷰어가 받은 응답 → [{id, name, model, shared 여부는 모름}]. 모양이 다르면 빈 목록."""
    rows = data.get("devices") if isinstance(data, dict) else None
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and isinstance(r.get("jid"), str) and r["jid"]:
            text = [str(r.get(k) or "").strip() for k in ("label", "device")]
            out.append({"id": r["jid"], "name": text[0] or text[1] or "이름 없는 카메라", "model": text[1]})
    return out


def is_list(url: str) -> bool:
    return bool(LIST_PATH.search(urlsplit(url).path))


class Listener:
    """페이지가 받는 카메라 목록 응답을 모아 둠. 본문은 read() 에서(이벤트 안에서 읽지 않음)."""

    def __init__(self, page) -> None:
        self._got: list = []
        page.on("response", lambda r: self._got.append(r) if is_list(r.url) and r.request.method == "GET" else None)

    def read(self) -> list[dict] | None:
        """마지막으로 온 목록. 아직 없으면 None(카메라가 0대면 빈 목록)."""
        while self._got:
            r = self._got.pop()
            try:
                data = r.json() if r.ok else None
            except Exception:  # noqa: BLE001 — 본문을 못 읽으면 다음 응답을 기다림
                continue
            if isinstance(data, dict) and isinstance(data.get("devices"), list):
                self._got.clear()
                return parse(data)
        return None


def _open(pw, headless: bool):
    """Playwright 의 Chromium, 없으면 설치된 Chrome·Edge."""
    why: Exception | None = None
    for start in (lambda: viewer._launch(pw, headless=headless),
                  *(lambda b=b: pw.chromium.launch(channel=viewer.BROWSERS[b]["channel"], headless=headless)
                    for b in viewer.BROWSERS)):
        try:
            return start()
        except Exception as exc:  # noqa: BLE001
            why = exc
    raise Failed(f"브라우저를 열지 못했습니다: {str(why).splitlines()[0][:200]}")


def _look(state_path: Path, url: str, headless: bool, wait: float) -> tuple[list[dict] | None, dict]:
    with viewer._sync_playwright() as pw:
        b = _open(pw, headless)
        try:
            ctx = b.new_context(storage_state=str(state_path), viewport={"width": 720, "height": 1280})
            page = ctx.new_page()
            ear = Listener(page)
            page.goto(url, wait_until="domcontentloaded")
            began, out = time.monotonic(), 0.0
            while time.monotonic() - began < wait:
                rows = ear.read()
                if rows is not None:
                    return rows, viewer._filter_state(ctx.storage_state(indexed_db=True))
                if login._LOGIN_PAGE.search(urlsplit(page.url).path):
                    out = out or time.monotonic()
                    if time.monotonic() - out > 8:
                        raise Failed("저장된 세션의 로그인이 풀렸습니다. 1단계부터 다시 하세요.")
                else:
                    out = 0.0
                page.wait_for_timeout(500)
            return None, {}
        finally:
            b.close()


def scan(state_path: Path, *, url: str = viewer.DEFAULT_URL, wait: float = WAIT_SEC) -> list[dict]:
    """목록을 읽어 데이터 폴더에 적어 둠. 화면 없이 먼저 해 보고, 안 되면 창을 띄워 한 번 더. 못 읽으면 Failed."""
    state_path = Path(state_path)
    if not state_path.exists():
        raise Failed("저장된 세션이 없습니다. 1단계부터 하세요.")
    rows, fresh, why = None, {}, ""
    for headless in (True, False):
        try:
            rows, fresh = _look(state_path, url, headless, wait)
        except Failed as exc:
            why = str(exc)
            if "1단계" in why:
                raise
        except Exception as exc:  # noqa: BLE001
            why = str(exc).splitlines()[0][:200]
        if rows is not None:
            break
    if rows is None:
        raise Failed("카메라 목록을 받지 못했습니다" + (f" ({why})" if why else "") + ". 잠시 뒤 '목록 다시 읽기'를 하세요. "
                     "계속 안 되면 Alfred 웹뷰어가 바뀐 것일 수 있습니다.")
    old = json.loads(state_path.read_text(encoding="utf-8"))
    a, b = identity.of_state(old), identity.of_state(fresh)
    if viewer.has_auth_token(fresh) and (a.uid, a.email) == (b.uid, b.email):
        login.save(state_path, fresh)            # 여는 동안 토큰이 새로 발급됐을 수 있어 새것으로. 다른 계정이면 안 건드림
    out = state_path.with_name(FILE)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps({"at": time.time(), "uid": a.uid, "email": a.email, "cameras": rows}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out)
    return rows


def _read(state_path: Path) -> tuple[identity.SessionIdentity, list[dict] | None, float | None]:
    """(세션 신원, 그 계정의 목록, 읽은 시각). 다른 계정에서 읽은 목록은 없는 것으로 봄."""
    try:
        who = identity.session_identity(state_path)
    except (OSError, ValueError):
        return identity.SessionIdentity(), None, None
    try:
        d = json.loads(Path(state_path).with_name(FILE).read_text(encoding="utf-8"))
        if (d["uid"], d["email"]) == (who.uid, who.email):
            return who, [c for c in d["cameras"] if isinstance(c, dict) and c.get("id") and c.get("name")], float(d["at"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return who, None, None


def _mail(email: str) -> str:
    name, at, host = email.partition("@")
    return f"{name[:2]}…{at}{host}" if at else identity.mask(email)


def _accounts(who: identity.SessionIdentity, full: bool) -> list[tuple[str, str]]:
    """(적을 값, 보일 글)."""
    out = [(who.email, who.email if full else _mail(who.email))] if who.email else []
    return out + ([(who.user_id, f"사용자 ID {identity.mask(who.user_id)}")] if who.user_id else [])


def options(state_path: Path, account: str, device: str, *, full: bool = False) -> dict:
    """고르기 칸에 보일 것. account·device 는 config.toml 의 지금 값. full 이면 이메일을 가리지 않음(이 PC 의 창)."""
    who, rows, at = _read(state_path)
    accounts, rows = _accounts(who, full), rows
    names = [c["name"] for c in rows or []]
    cams = [{"key": key(c["id"]), "text": c["name"] + (f" ({c.get('model') or ''} · {key(c['id'])[:4]})" if names.count(c["name"]) > 1 else "")}
            for c in rows or []]
    now_a = next((key(v) for v, _t in accounts if v and v.lower() == account.lower()), "")
    now_c = key(device) if device and any(c["id"] == device for c in rows or []) else ""
    return {"accounts": [{"key": key(v), "text": t} for v, t in accounts], "cameras": cams, "read": rows is not None, "at": at,
            "account": now_a, "camera": now_c, "old": identity.is_viewer_id(device),
            "applied": bool(now_a and device and who.camera == device)}


def find(state_path: Path, account_key: str, camera_key: str) -> tuple[str, str, str]:
    """(계정 값, 카메라 ID, 카메라 이름). 읽어 온 목록에 없으면 Failed."""
    who, rows, _at = _read(state_path)
    acc = next((v for v, _t in _accounts(who, True) if key(v) == account_key), "")
    cam = next((c for c in rows or [] if key(c["id"]) == camera_key), None)
    if not acc or cam is None:
        raise Failed("고른 계정이나 카메라가 목록에 없습니다. 목록을 다시 읽은 뒤 고르세요.")
    return acc, cam["id"], cam["name"]


def put_in_session(state_path: Path, camera: str) -> None:
    """세션이 이 카메라 하나를 크게 보여 주게."""
    state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    if not identity.choose(state, camera):
        raise Failed("세션에서 계정 기록을 찾지 못해 카메라를 정하지 못했습니다. 1단계부터 다시 하세요.")
    login.save(Path(state_path), state)


def apply(config_path: Path, state_path: Path, account_key: str, camera_key: str) -> str:
    """config.toml 의 두 줄과 세션을 고침 → 카메라 이름. 다른 줄은 그대로. Failed · OSError · SchemaError."""
    from ..timetable import model as M
    acc, cam, name = find(state_path, account_key, camera_key)
    want, p = {K_ACCOUNT: acc, K_DEVICE: cam}, Path(config_path)
    for _ in range(5):
        raw = p.read_bytes()
        text = S.decode(raw)[0]
        have = S.current_values(text)
        if all(have.get(k) == v for k, v in want.items()):
            break
        new = S.apply(text, want, known=set(want))
        if p.read_bytes() == raw:                    # 그사이 다른 곳에서 고쳤으면 새로 읽고 다시
            M.write_text(p, new, original=raw)
            break
    else:
        raise OSError("다른 프로그램이 config.toml 을 계속 고치고 있습니다")
    put_in_session(state_path, cam)                  # 여기서 멈추면 세션 점검이 어긋남을 잡아 줌
    return name


def after_login(state_path: Path, *, url: str, device: str, say=print) -> None:
    """로그인 직후: 목록을 읽어 보여 주고, 전에 고른 카메라가 있으면 새 세션에도 적음. 실패해도 로그인은 성공."""
    say("[alfred] 카메라 목록을 읽는 중…")
    try:
        rows = scan(state_path, url=url)
        say(f"[alfred] [OK] 카메라 {len(rows)}대: " + (", ".join(c["name"] for c in rows) or "없음"))
        if any(c["id"] == device for c in rows):
            put_in_session(state_path, device)
            say("[alfred] 전에 고른 카메라를 새 세션에도 적었습니다.")
        elif rows:
            say("[alfred] 2단계에서 카메라를 고르고 적용하세요.")
    except (Failed, OSError, ValueError) as exc:
        say(f"[alfred] [!] {exc}")
