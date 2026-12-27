"""Alfred 로그인 브라우저 고르기(Chrome/Edge/자동) — 실제 브라우저 없이 폴더만 꾸며서."""

from __future__ import annotations

import pytest

from syncnote.alfred import viewer as V


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """LOCALAPPDATA·Program Files 를 빈 임시 폴더로 — 아무 브라우저도 없는 PC."""
    local = tmp_path / "local"
    local.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        monkeypatch.setenv(k, str(tmp_path / "pf"))
    return local


def _profile(local, browser, *, cookie=b""):
    p = local.joinpath(*V.BROWSERS[browser]["data"], "Default", "Network")
    p.mkdir(parents=True)
    (p / "Cookies").write_bytes(cookie)


def test_paths_per_browser(pc):
    assert V.user_data_dir("edge") == pc / "Microsoft" / "Edge" / "User Data"
    assert V.chrome_user_data_dir() == V.user_data_dir("chrome")


def test_no_browser_at_all_is_a_clear_error(pc):
    with pytest.raises(RuntimeError, match="설치"):
        V.pick_browser("auto")


def test_auto_falls_back_to_edge_when_chrome_missing(pc):
    _profile(pc, "edge")
    assert V.pick_browser("auto") == "edge"


def test_auto_prefers_chrome_when_both_and_no_login(pc):
    _profile(pc, "chrome")
    _profile(pc, "edge")
    assert V.pick_browser("auto") == "chrome"


def test_auto_prefers_the_one_logged_into_alfred(pc):
    _profile(pc, "chrome", cookie=b"google.com")
    _profile(pc, "edge", cookie=b"\x00.alfred.camera\x00")
    assert V.pick_browser("auto") == "edge"


def test_explicit_missing_browser_names_the_alternative(pc):
    _profile(pc, "edge")
    with pytest.raises(RuntimeError, match="Edge"):
        V.pick_browser("chrome")
    assert V.pick_browser("EDGE") == "edge"


def test_unknown_choice_rejected(pc):
    with pytest.raises(RuntimeError, match="모르는"):
        V.pick_browser("firefox")


def test_cli_accepts_browser_flag():
    from syncnote.alfred.__main__ import build_parser
    args = build_parser().parse_args(["login", "--real-chrome", "--browser", "edge"])
    assert args.browser == "edge"
    assert build_parser().parse_args(["login"]).browser == "auto"
