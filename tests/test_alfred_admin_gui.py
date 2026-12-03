"""Alfred 관리 창의 순수 헬퍼(명령 조립·환경·필수검사) 테스트.

PySide6 없이 돌도록 모듈 최상위는 Qt 를 import 하지 않는다(헬퍼만 가져옴). Qt 스모크는
PySide6 있을 때만(offscreen) 창을 만들어 크래시 없는지 확인.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

from syncnote.alfred import admin_gui as a


def test_alfred_argv_login_flags():
    argv = a.alfred_argv("login", config="c.toml", copy_profile=True,
                         chrome_profile="Profile 2", wait=45)
    assert argv[:3] == [sys.executable, "-m", "syncnote.alfred"]
    assert "--config" in argv and "c.toml" in argv
    assert argv[argv.index("login") + 1] == "--real-chrome"
    assert "--copy-profile" in argv
    assert argv[argv.index("--chrome-profile"):
                                                      argv.index("--chrome-profile") + 2] == ["--chrome-profile", "Profile 2"]
    assert argv[argv.index("--wait"):argv.index("--wait") + 2] == ["--wait", "45"]


def test_alfred_argv_login_default_profile_omitted():
    argv = a.alfred_argv("login", chrome_profile="Default", copy_profile=False)
    assert "--chrome-profile" not in argv   # 기본 프로필은 플래그 생략
    assert "--copy-profile" not in argv


def test_alfred_argv_verify_and_view():
    v = a.alfred_argv("verify-session", state="s.json", expect_account="a@b.com",
                      expect_device="dev1")
    assert v[3] == "verify-session"
    assert v[4:6] == ["--state", "s.json"]
    assert "--expect-account" in v and "a@b.com" in v
    assert "--expect-device" in v and "dev1" in v
    w = a.alfred_argv("view", state="s.json", minutes=2)
    assert "view" in w and "--headful" in w and w[w.index("--minutes"):w.index("--minutes") + 2] == \
        ["--minutes", "2"]


def test_alfred_argv_secret_and_upload():
    s = a.alfred_argv("session-secret", repo="o/r")
    assert s[3:] == ["session-secret", "--set", "--repo", "o/r"]
    assert a.alfred_argv("upload", dry_run=True)[-1] == "--dry-run"
    assert "--dry-run" not in a.alfred_argv("upload", dry_run=False)


def test_alfred_argv_unknown_raises():
    try:
        a.alfred_argv("nope")
    except ValueError:
        pass
    else:
        raise AssertionError("알 수 없는 액션은 ValueError 여야 함")


def test_gh_workflow_argv():
    assert a.gh_workflow_argv("o/r", 5, False) == [
        "gh", "workflow", "run", "alfred-cloud-capture.yml", "--repo", "o/r",
        "-f", "minutes=5", "-f", "dry_run=false"]
    assert a.gh_workflow_argv("o/r", 2, True)[-1] == "dry_run=true"


def test_timetable_edit_argv():
    assert a.timetable_edit_argv() == [sys.executable, "-m", "syncnote", "timetable", "edit"]


def test_child_env_sets_src_and_utf8(tmp_path):
    env = a.child_env(tmp_path)
    assert env["PYTHONPATH"] == str(tmp_path / "src")
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_required_missing():
    off = SimpleNamespace(enabled=False, expect_account="", expect_device="")
    assert a.required_missing(off) == []            # 꺼져 있으면 경고 없음
    both = SimpleNamespace(enabled=True, expect_account="a", expect_device="d")
    assert a.required_missing(both) == []
    one = SimpleNamespace(enabled=True, expect_account="", expect_device="d")
    assert a.required_missing(one) == ["expect_account"]
    none = SimpleNamespace(enabled=True, expect_account="", expect_device="")
    assert a.required_missing(none) == ["expect_account", "expect_device"]


def test_repo_root_points_at_repo():
    root = a.repo_root()
    assert (root / "src" / "syncnote" / "alfred" / "admin_gui.py").exists()


def test_qt_window_builds_offscreen(tmp_path, monkeypatch):
    """PySide6 있으면 offscreen 으로 창을 만들어 크래시 없는지(렌더 X)."""
    import pytest
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    # 임시 config 로 관대 로드(없어도 기본값).
    rc = a.run(config_path=None, _exec=False)
    assert rc == 0
