"""ResticDriveBackup 자동 등록 — doctor 가 조용히 돌리는 Python 쪽 래퍼 검증."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from syncnote import task_register as R


class _Cp(SimpleNamespace):
    def __init__(self, rc=0, out=b"", err=b""):
        super().__init__(returncode=rc, stdout=out, stderr=err)


def _mock_repo(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "ensure_user_backup_task.ps1").write_text(
        "# placeholder\n", encoding="utf-8")
    return tmp_path


def test_non_windows_is_silent_noop(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "linux")
    r = R.ensure_user_backup_task(_mock_repo(tmp_path))
    assert r.state == "not-found"


def test_missing_ps1_is_reported_as_error(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    r = R.ensure_user_backup_task(tmp_path)         # no scripts/
    assert r.state == "error" and "없음" in r.detail


def test_empty_output_means_already_registered(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(repo, run=lambda a, **k: _Cp(rc=0, out=b""))
    assert r.state == "already"


def test_not_found_output_means_pair_absent(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(repo, run=lambda a, **k: _Cp(rc=0, out=b"not-found\n"))
    assert r.state == "not-found"


def test_registered_line_is_parsed_with_path(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(
        repo, run=lambda a, **k: _Cp(rc=0, out=b"registered: D:\\Tools\\Register-AutoBackupTask.ps1\n"))
    assert r.state == "registered"
    assert "D:\\Tools" in r.detail


def test_needs_admin_is_captured(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(
        repo, run=lambda a, **k: _Cp(rc=0, out=b"needs-admin: C:\\Tools\\Register-AutoBackupTask.ps1\n"))
    assert r.state == "needs-admin"
    assert "C:\\Tools" in r.detail


def test_register_failed_is_error(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(
        repo, run=lambda a, **k: _Cp(rc=0, out=b"register-failed(exit 1): D:\\x.ps1\n"))
    assert r.state == "error" and "register-failed" in r.detail


def test_oserror_is_surfaced(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    def boom(a, **k): raise OSError("ps missing")
    r = R.ensure_user_backup_task(repo, run=boom)
    assert r.state == "error" and "PowerShell 실행 실패" in r.detail


def test_ps_nonzero_rc_is_error(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(repo, run=lambda a, **k: _Cp(rc=2, err=b"boom"))
    assert r.state == "error" and "rc=2" in r.detail


def test_deployed_registered_is_captured(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(
        repo, run=lambda a, **k: _Cp(rc=0, out=b"deployed+registered: C:\\Tools\\Register-AutoBackupTask.ps1\n"))
    assert r.state == "deployed+registered" and "C:\\Tools" in r.detail


def test_deployed_without_admin_is_captured(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(
        repo, run=lambda a, **k: _Cp(rc=0, out=b"deployed: C:\\Tools\\Register-AutoBackupTask.ps1\n"))
    assert r.state == "deployed" and "C:\\Tools" in r.detail


def test_syntax_error_is_captured(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(
        repo, run=lambda a, **k: _Cp(rc=0, out=b"syntax-error: C:\\Tools\\AutoDriveBackup.ps1\n"))
    assert r.state == "syntax-error" and "AutoDriveBackup.ps1" in r.detail


def test_healed_registered_is_captured(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(
        repo, run=lambda a, **k: _Cp(rc=0, out=b"healed+registered: D:\\Tools\\Register-AutoBackupTask.ps1\n"))
    assert r.state == "healed+registered" and "D:\\Tools" in r.detail


def test_healed_deployed_registered_matches_longest_tag_first(monkeypatch, tmp_path):
    # 'healed+deployed+registered' 는 'deployed+registered'/'registered' 의
    # 접두 충돌 후보이므로, 가장 긴 태그가 먼저 매칭되는지 반드시 확인한다.
    monkeypatch.setattr("sys.platform", "win32")
    repo = _mock_repo(tmp_path)
    r = R.ensure_user_backup_task(
        repo, run=lambda a, **k: _Cp(
            rc=0, out=b"healed+deployed+registered: C:\\Tools\\Register-AutoBackupTask.ps1\n"))
    assert r.state == "healed+deployed+registered" and "C:\\Tools" in r.detail
