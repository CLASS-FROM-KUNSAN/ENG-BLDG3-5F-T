"""Alfred 세션 **신원 검증 게이트** — 엉뚱한 카메라를 잡지 않도록.

캡처 직전에 "이 세션이 우리가 지정한 Alfred 계정/기기인가?" 를 **정확 일치**로 확인합니다.
(레포명 유사도 같은 퍼지 매칭은 과매칭/누락이 생겨 안전 게이트로 부적절 — 명시적 ID 정확일치.)

세션(storage_state)의 localStorage 에 신뢰할 수 있는 신원이 들어 있습니다:
  - ``*.email`` / ``*.appUserId``        : 로그인한 Alfred 계정
  - ``ac.viewer.device.resource``        : 뷰어가 가리키는 카메라/기기 리소스 ID

기대값(ALFRED_EXPECT_ACCOUNT / ALFRED_EXPECT_DEVICE 또는 config 의 expect_account/
expect_device)과 정확히 같아야 통과합니다. 비운 항목은 검사하지 않습니다(그 항목은 게이트 꺼짐).
ID 는 민감하므로 로그/출력엔 **마스킹**해서만 노출합니다.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from ..logging_setup import get as get_logger

log = get_logger("alfred.identity")

ALFRED_ORIGIN_NEEDLE = "alfred.camera"
DEVICE_KEY = "ac.viewer.device.resource"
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
    device: str = ""

    @property
    def present(self) -> bool:
        return bool(self.email or self.user_id or self.device)

    def masked(self) -> str:
        return (f"account(email={mask(self.email)}, userId={mask(self.user_id)}), "
                f"device={mask(self.device)}")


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
    return SessionIdentity(email=email.strip(), user_id=user_id.strip(), device=device.strip())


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
    if expect_device and expect_device != identity.device:
        problems.append(
            f"기기 불일치: 기대 {mask(expect_device)} ≠ 세션 device {mask(identity.device)}")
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
