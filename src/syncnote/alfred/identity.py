"""Alfred 세션 **신원 검증 게이트** — 엉뚱한 카메라를 잡지 않도록.

캡처 직전에 "이 세션이 우리가 지정한 Alfred 계정/기기인가?" 를 **정확 일치**로 확인합니다.
(레포명 유사도 같은 퍼지 매칭은 과매칭/누락이 생겨 안전 게이트로 부적절 — 명시적 ID 정확일치.)

세션(storage_state)의 localStorage 에 신뢰할 수 있는 신원이 들어 있습니다:
  - ``*.email`` / ``*.appUserId``        : 로그인한 Alfred 계정
  - ``ac.viewer.ui.dashboard_tile_order.<uid>`` + ``dashboard_layout`` : 화면에 띄울 카메라(cameras.py 가 적음)
  - ``ac.viewer.device.resource``        : **보는 쪽 브라우저**의 ID(ivuu31WebViewer…). 브라우저가 스스로 지어내며 카메라와
    무관함(2026-12-28 웹뷰어 스크립트로 확인). 예전에는 이것을 카메라로 알고 비교했음 → 지금은 옛 설정값과 견줄 때만 씀

기대값(ALFRED_EXPECT_ACCOUNT / ALFRED_EXPECT_DEVICE 또는 config 의 expect_account/
expect_device)과 정확히 같아야 통과합니다. 비운 항목은 검사하지 않습니다(그 항목은 게이트 꺼짐).
ID 는 민감하므로 로그/출력엔 **마스킹**해서만 노출합니다.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from ..logging_setup import get as get_logger

log = get_logger("alfred.identity")

ALFRED_ORIGIN_NEEDLE = "alfred.camera"
DEVICE_KEY = "ac.viewer.device.resource"
AUTH_KEY = "ALFRED_WEB_VIEWER_SETTINGS"          # {"auth": {"uid", "email", …}}
LAYOUT_KEY, ORDER_KEY = "ac.viewer.ui.dashboard_layout", "ac.viewer.ui.dashboard_tile_order"
_VIEWER_ID = re.compile(r"(^|/)ivuu\d{2}WebViewer", re.I)
ENV_ACCOUNT = "ALFRED_EXPECT_ACCOUNT"
ENV_DEVICE = "ALFRED_EXPECT_DEVICE"


def mask(value: str | None) -> str:
    """민감 ID 를 로그/출력용으로 가림. 길이는 남겨 비교 디버깅엔 도움."""
    s = str(value or "")
    if not s:
        return "(비어 있음)"
    if len(s) <= 6:
        return "*" * len(s)
    return f"{s[:2]}…({len(s)})…{s[-2:]}"


@dataclass
class SessionIdentity:
    email: str = ""
    user_id: str = ""
    device: str = ""            # 보는 쪽 브라우저 ID
    camera: str = ""            # 이 세션을 열면 뜨는 카메라(고른 적이 없으면 빈 글)
    uid: str = ""

    @property
    def present(self) -> bool:
        return bool(self.email or self.user_id or self.device)

    def masked(self) -> str:
        return (f"account(email={mask(self.email)}, userId={mask(self.user_id)}), "
                f"camera={mask(self.camera)}")


def is_viewer_id(value: str) -> bool:
    """카메라가 아니라 웹뷰어(브라우저)의 ID 인가. 예전 안내대로 적은 expect_device 가 이 모양."""
    return bool(_VIEWER_ID.search(value or ""))


def _order_key(uid: str) -> str:
    return f"{ORDER_KEY}.{quote(uid, safe=chr(39) + '!()*~')}"      # 자바스크립트의 encodeURIComponent 와 같게


def _json(text: str) -> dict:
    try:
        v = json.loads(text or "")
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def _uid(ls: dict[str, str]) -> str:
    auth = _json(ls.get(AUTH_KEY, "")).get("auth")
    return str(auth.get("uid") or "") if isinstance(auth, dict) else ""


def choose(state: dict, camera: str) -> bool:
    """세션을 열면 이 카메라 하나가 크게 뜨게. 계정 기록이 없으면 False."""
    for o in state.get("origins", []):
        if ALFRED_ORIGIN_NEEDLE in str(o.get("origin", "")).lower():
            items = o.setdefault("localStorage", [])
            uid = _uid({i.get("name", ""): i.get("value", "") for i in items})
            if not uid:
                continue
            new = {LAYOUT_KEY: "1", _order_key(uid): json.dumps({"mode": "custom", "customIds": [camera]})}
            o["localStorage"] = [i for i in items if i.get("name") not in new] + [{"name": k, "value": v} for k, v in new.items()]
            return True
    return False


def _alfred_local_storage(state: dict) -> dict[str, str]:
    for o in state.get("origins", []):
        if ALFRED_ORIGIN_NEEDLE in str(o.get("origin", "")).lower():
            return {i.get("name", ""): i.get("value", "") for i in o.get("localStorage", [])}
    return {}


def session_identity(state_path: Path) -> SessionIdentity:
    """저장된 세션(storage_state JSON)에서 계정/기기 신원을 뽑습니다."""
    return of_state(json.loads(Path(state_path).read_text(encoding="utf-8")))


def of_state(data: dict) -> SessionIdentity:
    ls = _alfred_local_storage(data)
    email = next((v for k, v in ls.items() if k.endswith(".email")), "")
    user_id = next((v for k, v in ls.items() if k.endswith(".appUserId")), "")
    device = ls.get(DEVICE_KEY, "")
    auth, uid = _json(ls.get(AUTH_KEY, "")).get("auth"), _uid(ls)
    if not email and isinstance(auth, dict):
        email = str(auth.get("email") or "")
    order, camera = _json(ls.get(_order_key(uid), "")), ""
    ids = order.get("customIds")
    if ls.get(LAYOUT_KEY) == "1" and order.get("mode") == "custom" and isinstance(ids, list) and ids:
        camera = str(ids[0])
    return SessionIdentity(email=email.strip(), user_id=user_id.strip(), device=device.strip(), camera=camera, uid=uid)


def resolve_expectations(*, expect_account: str = "", expect_device: str = "") -> tuple[str, str]:
    """기대값을 결정 — 인자 > 환경변수(시크릿) > (호출부가 넘긴 config 값). 공백 strip."""
    acc = (expect_account or os.environ.get(ENV_ACCOUNT, "")).strip()
    dev = (expect_device or os.environ.get(ENV_DEVICE, "")).strip()
    return acc, dev


def verify(identity: SessionIdentity, *, expect_account: str = "",
           expect_device: str = "") -> list[str]:
    """정확 일치 검증. 문제 목록을 돌려줌(빈 리스트 = 통과). 기대값이 빈 항목은 검사 안 함.

    계정은 email(대소문자 무시) **또는** appUserId 중 하나만 맞아도 통과(둘 다 같은 계정 식별).
    """
    problems: list[str] = []
    if expect_account:
        got_email = identity.email.lower()
        got_uid = identity.user_id
        if expect_account.lower() != got_email and expect_account != got_uid:
            problems.append(
                f"계정 불일치: 기대 {mask(expect_account)} ≠ 세션 "
                f"email {mask(identity.email)} / userId {mask(identity.user_id)}")
    if is_viewer_id(expect_device):
        if expect_device != identity.device:
            problems.append("기기 설정이 카메라가 아니라 예전 브라우저의 ID 입니다. 관리 화면 2단계에서 카메라를 고르고 적용하세요.")
    elif expect_device and expect_device != identity.camera:
        problems.append(f"카메라 불일치: 기대 {mask(expect_device)} ≠ 세션 {mask(identity.camera)}. 2단계에서 카메라를 고르고 적용하세요."
                        if identity.camera else "세션에 고른 카메라가 없습니다. 2단계에서 카메라를 고르고 적용하세요.")
    return problems


@dataclass
class GateResult:
    ok: bool
    gated: bool          # 하나라도 기대값이 설정돼 실제로 검사했는가
    problems: list[str]
    identity: SessionIdentity


def check_session(state_path: Path, *, expect_account: str = "",
                  expect_device: str = "") -> GateResult:
    """세션 파일을 열어 신원을 뽑고, (해석된) 기대값과 정확 일치 검증한 결과를 돌려줌."""
    ident = session_identity(state_path)
    acc, dev = resolve_expectations(expect_account=expect_account, expect_device=expect_device)
    gated = bool(acc or dev)
    problems = verify(ident, expect_account=acc, expect_device=dev) if gated else []
    return GateResult(ok=not problems, gated=gated, problems=problems, identity=ident)
