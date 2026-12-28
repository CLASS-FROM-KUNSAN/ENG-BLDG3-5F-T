"""config.toml 저장: 폴더에 못 쓰는 PC(Program Files)에서도 되고, 안 되면 진짜 까닭을 말하는가."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from syncnote import config_write as W
from syncnote.timetable import model as M

OLD = "# 메모\n[a]\nx = 1\n"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    p = tmp_path / "repo" / "config.toml"
    p.parent.mkdir()
    p.write_text(OLD, encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(M.time, "sleep", lambda _s: None)
    monkeypatch.setattr(W.time, "sleep", lambda _s: None)
    return p


def no_new_files(monkeypatch, folder: Path):
    """이 폴더에는 새 파일을 못 만들고 바꿔치기도 못 함(Program Files 의 낮은 권한)."""
    real = Path.write_bytes

    def deny(self, data):
        if self.parent == folder and not self.exists():
            raise PermissionError(errno.EACCES, "Access is denied")
        return real(self, data)
    monkeypatch.setattr(Path, "write_bytes", deny)


def test_normal_save_keeps_a_backup_beside(cfg):
    M.write_text(cfg, OLD.replace("1", "2"))
    assert "x = 2" in cfg.read_text(encoding="utf-8") and cfg.with_name("config.toml.bak").read_text(encoding="utf-8") == OLD


@pytest.mark.parametrize("new", ["[a]\nx = 2\n", OLD + "y = '더 긴 글'\n"])
def test_saves_when_only_the_file_can_be_changed(cfg, monkeypatch, new):
    no_new_files(monkeypatch, cfg.parent)
    M.write_text(cfg, new)
    assert cfg.read_text(encoding="utf-8") == new                          # 짧아져도 꼬리가 안 남음
    assert (W.backup_dir() / "config.toml.bak").read_text(encoding="utf-8") == OLD
    assert [x.name for x in cfg.parent.iterdir()] == ["config.toml"]


def test_a_failure_in_the_middle_restores_the_original(cfg, monkeypatch):
    no_new_files(monkeypatch, cfg.parent)
    real, n = W._inside, []

    def half(p, data):
        n.append(1)
        if len(n) == 1:
            p.write_text("반쪽", encoding="utf-8")
            raise OSError(errno.ENOSPC, "No space left")
        real(p, data)
    monkeypatch.setattr(W, "_inside", half)
    with pytest.raises(W.WriteFailed) as e:
        M.write_text(cfg, "[a]\nx = 2\n")
    assert e.value.code == "full" and "가득" in e.value.why and cfg.read_text(encoding="utf-8") == OLD


def test_a_file_held_by_another_program_is_left_alone(cfg, monkeypatch):
    def held(self, _to):
        exc = PermissionError(errno.EACCES, "Access is denied")
        exc.winerror = 5                                       # Windows 는 열린 파일을 바꿔치기할 때 5번을 줌
        raise exc
    monkeypatch.setattr(Path, "replace", held)
    monkeypatch.setattr(W, "_inside", lambda *a: pytest.fail("남이 쥔 파일은 안 건드림"))
    with pytest.raises(PermissionError) as e:
        M.write_text(cfg, "[a]\nx = 2\n")
    assert e.value.code == "open" and "doctor" not in e.value.why and cfg.read_text(encoding="utf-8") == OLD


def test_the_reason_is_the_real_one(cfg, monkeypatch):
    def why(exc):
        return W.explain(cfg, exc)
    denied, busy = PermissionError(errno.EACCES, "x"), PermissionError(errno.EACCES, "x")
    busy.winerror = 32
    assert why(denied).code == "denied" and "doctor.bat" in why(denied).why
    assert why(busy).code == "open" and "doctor" not in why(busy).why
    cfg.chmod(0o444)
    assert why(denied).code == "readonly"
    cfg.chmod(0o644)
    assert str(cfg.parent) not in "".join(why(e).why for e in (denied, busy, OSError(5, "x")))      # 경로를 안 알려 줌


def test_the_web_shows_it_before_and_after(cfg, monkeypatch):
    import shutil

    from syncnote.admin_server import apps
    from syncnote.admin_server.settings import SettingsStore
    example = Path(__file__).resolve().parents[1] / "config.example.toml"
    shutil.copy(example, cfg.with_name("config.example.toml"))
    shutil.copy(example, cfg)
    st = SettingsStore(apps.TimetableStore(lambda: cfg), lambda: cfg.parent.parent / "state")
    page = st.read()
    assert "저장할 수 없" not in page["note"]
    change = {"base": page["base"], "changes": {"recording.pre_roll_minutes": 12}, "fill": False}
    no_new_files(monkeypatch, cfg.parent)
    assert "pre_roll_minutes" in str(st.write(change)) and "pre_roll_minutes  = 12" in cfg.read_text(encoding="utf-8")

    def shut(*_a, **_k):
        raise PermissionError(errno.EACCES, "Access is denied")
    change["base"], change["changes"] = st.read()["base"], {"recording.pre_roll_minutes": 9}
    monkeypatch.setattr(W, "_inside", shut)
    with pytest.raises(apps.AppError) as e:
        st.write(change)
    assert "권한이 없습니다" in e.value.message and "열려 있는지" not in e.value.message
    monkeypatch.setattr("syncnote.admin_server.settings.trouble", lambda _p: W.explain(cfg, PermissionError(errno.EACCES, "x")))
    assert st.read()["note"].startswith("지금은 저장할 수 없습니다. 관리 서버의 계정에")


def test_only_this_file_is_opened_up():
    cmd = W.allow_command(Path(r"C:\Program Files\O'Room\config.toml"), "S-1-5-21-1-2-3-1001")
    assert r"""'"C:\Program Files\O''Room\config.toml" /grant "*S-1-5-21-1-2-3-1001:(M)"'""" in cmd
    assert "Everyone" not in cmd and "/T" not in cmd and "(OI)" not in cmd              # 폴더째·모두에게 열지 않음


def test_doctor_asks_only_when_denied(cfg, monkeypatch, capsys):
    monkeypatch.setattr("syncnote.config.default_config_path", lambda: cfg)
    assert W.main() == 0 and "[OK]" in capsys.readouterr().out
    monkeypatch.setattr(W, "trouble", lambda _p: W.WriteFailed("x", "open"))
    monkeypatch.setattr(W.sys, "platform", "win32")
    monkeypatch.setattr(W.subprocess, "run", lambda *a, **k: pytest.fail("권한 문제가 아니면 UAC 를 안 띄움"))
    assert W.main() == 1
    bat = (Path(__file__).resolve().parents[1] / "scripts/doctor.bat").read_text(encoding="utf-8")
    assert "-m syncnote.config_write" in bat
