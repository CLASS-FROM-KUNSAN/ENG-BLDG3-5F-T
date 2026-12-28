"""Alfred 신원 검증 게이트 — 정확 일치(퍼지 아님)와 기대값 해석(인자>env>config) 테스트.

합성 세션만 씁니다(실제 계정/기기 ID 를 테스트에 넣지 않음).
"""

from __future__ import annotations

import json

import pytest

from syncnote.alfred import identity as idn

ACCT_UID = "6683b8cd82a1b68a20059999"
ACCT_EMAIL = "teacher@example.com"
DEVICE = "ivresource0000example000099"


def _write_state(tmp_path, *, email=ACCT_EMAIL, uid=ACCT_UID, device=DEVICE,
                 origin="https://alfred.camera"):
    ls = []
    if email:
        ls.append({"name": "6683b8cd82a1b68a20059999.email", "value": email})
    if uid:
        ls.append({"name": "6683b8cd82a1b68a20059999.appUserId", "value": uid})
    if device:
        ls.append({"name": idn.DEVICE_KEY, "value": device})
    state = {
        "cookies": [{"name": "_ga", "domain": ".alfred.camera", "value": "x"}],
        "origins": [{"origin": origin, "localStorage": ls}],
    }
    p = tmp_path / "session.json"
    p.write_text(json.dumps(state), encoding="utf-8")
    return p


def test_session_identity_extracts_account_and_device(tmp_path):
    ident = idn.session_identity(_write_state(tmp_path))
    assert ident.email == ACCT_EMAIL
    assert ident.user_id == ACCT_UID
    assert ident.device == DEVICE
    assert ident.present


def test_identity_ignores_non_alfred_origin(tmp_path):
    ident = idn.session_identity(_write_state(tmp_path, origin="https://evil.example"))
    assert not ident.present
    assert ident.email == "" and ident.device == ""


def test_verify_passes_on_exact_email_case_insensitive(tmp_path):
    ident = idn.session_identity(_write_state(tmp_path))
    assert idn.verify(ident, expect_account=ACCT_EMAIL.upper()) == []


def test_verify_passes_on_appuserid(tmp_path):
    ident = idn.session_identity(_write_state(tmp_path))
    assert idn.verify(ident, expect_account=ACCT_UID) == []


def test_verify_fails_on_wrong_account(tmp_path):
    ident = idn.session_identity(_write_state(tmp_path))
    problems = idn.verify(ident, expect_account="someoneelse@example.com")
    assert len(problems) == 1 and "계정 불일치" in problems[0]


def _camera(name):
    """이 카메라를 고른 세션."""
    return idn.SessionIdentity(email=ACCT_EMAIL, user_id=ACCT_UID, device="ivuu31WebViewerAAAA0000", camera=name)


def test_verify_device_exact_match():
    """견주는 것은 고른 카메라. 보는 쪽 브라우저의 ID(device)가 아님."""
    ident = _camera(DEVICE)
    assert idn.verify(ident, expect_device=DEVICE) == []
    assert idn.verify(ident, expect_device=DEVICE + "x")  # 1 글자만 달라도 거부


def test_verify_is_not_fuzzy():
    """비슷한 이름(접두사만 같음)은 통과하면 안 됨 — 정확 일치."""
    ident = _camera("HUM-4F-1436")
    assert idn.verify(ident, expect_device="HUM-4F")       # 접두 일치 != 정확 일치 -> 거부
    assert idn.verify(ident, expect_device="HUM-4F-1436") == []


def test_verify_empty_expectation_skips_that_field(tmp_path):
    ident = idn.session_identity(_write_state(tmp_path))
    # 기대값 둘 다 비면 아무 문제도 없음(게이트 꺼짐은 호출부가 판단)
    assert idn.verify(ident) == []


def test_check_session_gated_flag_and_ok(tmp_path):
    p = _write_state(tmp_path)
    off = idn.check_session(p)
    assert off.gated is False and off.ok is True
    on = idn.check_session(p, expect_account=ACCT_EMAIL)
    assert on.gated is True and on.ok is True
    bad = idn.check_session(p, expect_device="nope")
    assert bad.gated is True and bad.ok is False and bad.problems


def test_resolve_expectations_arg_beats_env(tmp_path, monkeypatch):
    monkeypatch.setenv(idn.ENV_ACCOUNT, "env@example.com")
    monkeypatch.setenv(idn.ENV_DEVICE, "envdevice")
    acc, dev = idn.resolve_expectations(expect_account="arg@example.com")
    assert acc == "arg@example.com"      # 인자가 env 를 이김
    assert dev == "envdevice"            # 인자 없으면 env


def test_resolve_expectations_env_used_when_no_arg(monkeypatch):
    monkeypatch.setenv(idn.ENV_ACCOUNT, "env@example.com")
    monkeypatch.delenv(idn.ENV_DEVICE, raising=False)
    acc, dev = idn.resolve_expectations()
    assert acc == "env@example.com" and dev == ""


def test_mask_hides_value_but_keeps_length():
    m = idn.mask("student.sample@mail.test")
    assert "student.sample" not in m
    assert "(24)" in m


@pytest.mark.parametrize("val", ["", None])
def test_mask_empty(val):
    assert idn.mask(val) == "(비어 있음)"
