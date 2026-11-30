"""VB-CABLE 자동 설치 도우미. 실제 드라이버 설치는 실기에서만 — 여기선 로직만."""

from __future__ import annotations

import types
import zipfile

import pytest

from syncnote import vbcable_fetch as V
from syncnote.recorder import devices as D


def _cp(stderr="", stdout="", rc=0):
    return types.SimpleNamespace(stderr=stderr, stdout=stdout, returncode=rc)


# -- 설치 감지 ---------------------------------------------------------------
def test_installed_detects_cable_output(monkeypatch):
    monkeypatch.setattr(V, "_dshow_text",
                        lambda run=None: 'audio devices\n"CABLE Output (VB-Audio Virtual Cable)"')
    assert V.installed(platform="win32") is True


def test_installed_false_without_cable(monkeypatch):
    monkeypatch.setattr(V, "_dshow_text", lambda run=None: '"Microphone (Realtek(R) Audio)"')
    assert V.installed(platform="win32") is False


def test_installed_false_off_windows():
    assert V.installed(platform="linux") is False


# -- 설치 흐름 ---------------------------------------------------------------
def test_install_skips_off_windows():
    msgs = []
    assert V.install(platform="linux", say=msgs.append) == "skip"
    assert any("Windows" in m for m in msgs)


def test_install_present_when_already_there(monkeypatch):
    monkeypatch.setattr(V, "installed", lambda **k: True)
    assert V.install(platform="win32", say=lambda *_: None) == "present"


def test_install_needs_admin(monkeypatch):
    monkeypatch.setattr(V, "installed", lambda **k: False)
    monkeypatch.setattr(V, "_is_admin", lambda: False)
    msgs = []
    assert V.install(platform="win32", say=msgs.append) == "skip"
    assert any("관리자" in m for m in msgs)


def test_install_happy_path_downloads_verifies_and_runs_silent(monkeypatch, tmp_path):
    seq = [False, True]                         # 설치 전 없음 → 설치 후 있음
    monkeypatch.setattr(V, "installed", lambda **k: seq.pop(0))
    monkeypatch.setattr(V, "_is_admin", lambda: True)
    setup_exe = tmp_path / "VBCABLE_Setup_x64.exe"
    monkeypatch.setattr(V, "_extract_setup", lambda z, i: setup_exe)
    seen = {}

    def fake_download(dest, *, url, sha256, size):
        seen.update(url=url, sha256=sha256, size=size)
        dest.write_bytes(b"zip")
        return dest

    ran = []

    def fake_run(cmd, **kw):
        ran.append(cmd)
        return _cp()

    out = V.install(platform="win32", say=lambda *_: None, run=fake_run, download=fake_download)
    assert out == "installed"
    assert "VBCABLE_Driver_Pack" in seen["url"] and seen["sha256"] == V.VBCABLE_SHA256
    # 조용히 설치: -i(설치) -h(창 숨김)
    assert ran and "-i" in ran[-1] and "-h" in ran[-1]
    assert str(setup_exe) in ran[-1]


def test_install_pending_reboot_when_device_not_yet_visible(monkeypatch, tmp_path):
    monkeypatch.setattr(V, "installed", lambda **k: False)     # 설치 뒤에도 아직 안 보임
    monkeypatch.setattr(V, "_is_admin", lambda: True)
    monkeypatch.setattr(V, "_extract_setup", lambda z, i: tmp_path / "VBCABLE_Setup_x64.exe")
    monkeypatch.setattr(V, "_verified_download", lambda *a, **k: None)
    out = V.install(platform="win32", say=lambda *_: None,
                    run=lambda *a, **k: _cp(),
                    download=lambda dest, **k: dest.write_bytes(b"z") or dest)
    assert out == "pending-reboot"


# -- 압축 안전(zip-slip) -----------------------------------------------------
def test_extract_setup_finds_exe(tmp_path):
    z = tmp_path / "p.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("VBCABLE_Setup_x64.exe", b"MZ")
        zf.writestr("readme.txt", b"hi")
    exe = V._extract_setup(z, tmp_path / "x")
    assert exe.name == "VBCABLE_Setup_x64.exe" and exe.exists()


def test_extract_setup_rejects_zip_slip(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../escape.exe", b"x")
    with pytest.raises(OSError, match="바깥"):
        V._extract_setup(z, tmp_path / "x")


# -- 강의 녹화 보호: 가상 케이블은 기본 마이크로 안 고름 --------------------
@pytest.mark.parametrize("name", [
    "CABLE Output (VB-Audio Virtual Cable)",
    "CABLE Input (VB-Audio Virtual Cable)",
    "VB-Audio Virtual Cable",
])
def test_virtual_cable_is_excluded_from_default_mic(name):
    assert D.is_virtual_cable(name) is True
    assert D._skip_default_mic(name) is True


def test_real_mic_is_not_flagged_as_cable():
    assert D.is_virtual_cable("Microphone (Realtek(R) Audio)") is False
    assert D._skip_default_mic("Microphone (Realtek(R) Audio)") is False
