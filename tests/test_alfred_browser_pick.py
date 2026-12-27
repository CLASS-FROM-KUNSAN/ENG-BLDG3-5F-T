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
    monkeypatch.setattr(V, "default_browser", lambda: "")
    return local


def _install(local, browser):
    exe = local / V.BROWSERS[browser]["installed"][0]
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"")


def _profile(local, browser, *, cookie=b""):
    _install(local, browser)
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


def test_a_leftover_profile_folder_is_not_an_installed_browser(pc):
    """브라우저를 지워도 User Data 는 남음. 그것을 고르면 실행에서 실패함."""
    _profile(pc, "chrome", cookie=b"alfred.camera")
    (pc / V.BROWSERS["chrome"]["installed"][0]).unlink()
    _install(pc, "edge")
    assert V.pick_browser("auto") == "edge"
    with pytest.raises(RuntimeError, match="Edge"):
        V.pick_browser("chrome")


@pytest.mark.parametrize("where", ["Preferences", "Local Storage/leveldb/000003.log", "Local Storage/leveldb/000005.ldb"])
def test_while_the_cookie_file_is_locked_other_traces_decide(pc, monkeypatch, where):
    _profile(pc, "chrome")
    _profile(pc, "edge")
    monkeypatch.setattr(V, "has_alfred_login", lambda *_: False)                  # 실행 중이라 쿠키를 못 읽음
    f = V.user_data_dir("edge") / "Default" / where
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x https://alfred.camera:443 y")
    monkeypatch.setattr(V, "default_browser", lambda: "chrome")
    assert V.pick_browser("auto") == "edge"
    assert V.pick_browser("auto", "Profile 2") == "chrome"                        # 다른 프로필의 흔적은 안 봄


def test_without_any_trace_the_windows_default_browser_wins(pc, monkeypatch, capsys):
    _profile(pc, "chrome")
    _profile(pc, "edge")
    monkeypatch.setattr(V, "default_browser", lambda: "edge")
    assert V.pick_browser("auto") == "edge" and "기본 브라우저" in capsys.readouterr().out
    (pc / V.BROWSERS["edge"]["installed"][0]).unlink()
    assert V.pick_browser("auto") == "chrome"


@pytest.mark.parametrize(("prog", "want"), [("ChromeHTML", "chrome"), ("ChromeHTML.ABC", "chrome"), ("MSEdgeHTM", "edge"),
                                            ("FirefoxURL-1", ""), (None, "")])
def test_reading_the_windows_default(monkeypatch, prog, want):
    import contextlib
    import sys
    from types import SimpleNamespace as NS

    def read(_k, _n):
        if prog is None:
            raise FileNotFoundError
        return prog, 1
    monkeypatch.setitem(sys.modules, "winreg", NS(HKEY_CURRENT_USER=0, OpenKey=lambda *_: contextlib.nullcontext(), QueryValueEx=read))
    assert V.default_browser() == want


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
