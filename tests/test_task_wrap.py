"""외부 사용자 작업 창 숨김 감싸기 — doctor 가 조용히 돌리는 Python 쪽 래퍼 검증.

실제 Windows PowerShell 을 부르지 않고 _powershell 호출을 모킹.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from syncnote import task_wrap as TW


class _Cp(SimpleNamespace):
    def __init__(self, rc=0, out=b"", err=b""):
        super().__init__(returncode=rc, stdout=out, stderr=err)


def _mock_repo(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "wrap_user_tasks.ps1").write_text("# placeholder\n", encoding="utf-8")
    (tmp_path / "scripts" / "hidden.vbs").write_text("' placeholder\n", encoding="utf-8")
    return tmp_path


def test_non_windows_is_noop(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "linux")
    r = TW.ensure_wrapped(_mock_repo(tmp_path))
    assert r.checked is False and r.wrapped == []


def test_missing_scripts_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    r = TW.ensure_wrapped(tmp_path)              # no scripts/ at all
    assert r.checked is False and "없음" in r.error


def test_parses_wrapped_lines_from_ps_output(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    out = b"wrapped: AutoDriveBackup (vbs -> D:\\Tools\\hidden.vbs)\nwrapped count: 1\n"
    r = TW.ensure_wrapped(repo, run=lambda args, **kw: _Cp(rc=0, out=out))
    assert r.checked is True
    assert r.wrapped == ["AutoDriveBackup"]


def test_nothing_wrapped_is_silent(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = TW.ensure_wrapped(repo, run=lambda args, **kw: _Cp(rc=0, out=b""))
    assert r.checked is True and r.wrapped == []


def test_ps_rc_nonzero_is_surfaced(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = TW.ensure_wrapped(repo, run=lambda args, **kw: _Cp(rc=1, err=b"boom"))
    assert r.checked is False and "rc=1" in r.error


def test_allowlist_is_passed_through(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    seen = {}
    def fake(args, **kw):
        seen["args"] = list(args)
        return _Cp(rc=0)
    TW.ensure_wrapped(repo, allowlist=("A", "B"), run=fake)
    assert "-Allowlist" in seen["args"]
    # -Allowlist 는 마지막에 A B 두 요소.
    i = seen["args"].index("-Allowlist")
    assert seen["args"][i+1:i+3] == ["A", "B"]


def test_oserror_is_captured(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    def boom(args, **kw):
        raise OSError("powershell missing")
    r = TW.ensure_wrapped(repo, run=boom)
    assert r.checked is False and "PowerShell 실행 실패" in r.error
