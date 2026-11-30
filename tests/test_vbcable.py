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


def test_install_not_admin_prompts_for_elevation(monkeypatch):
    # 비관리자면 UAC 승격을 시도합니다. run 을 주입해 '실제 powershell 승격' 이 돌지 않게 하고
    # (UAC 취소를 흉내), '관리자' 안내가 나오는지만 확인합니다.
    monkeypatch.setattr(V, "installed", lambda **k: False)
    monkeypatch.setattr(V, "_is_admin", lambda: False)
    msgs = []
    out = V.install(platform="win32", say=msgs.append,
                    run=lambda cmd, **k: _cp(rc=V.UAC_CANCELLED))
    assert out == "skip"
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


def test_install_falls_back_to_next_candidate_on_download_failure(monkeypatch, tmp_path):
    """첫 후보(Pack45) 다운로드/검증이 실패하면 다음 후보(Pack43)로 넘어가 설치한다."""
    seq = [False, True]
    monkeypatch.setattr(V, "installed", lambda **k: seq.pop(0))
    monkeypatch.setattr(V, "_is_admin", lambda: True)
    monkeypatch.setattr(V, "_extract_setup", lambda z, i: tmp_path / "VBCABLE_Setup_x64.exe")
    tried = []

    def flaky_download(dest, *, url, sha256, size):
        tried.append(url)
        if "Pack45" in url:
            raise OSError("SHA-256 이 다릅니다")       # 첫 후보: 검증 실패
        dest.write_bytes(b"zip")                      # 둘째 후보: 성공
        return dest

    ran = []
    out = V.install(platform="win32", say=lambda *_: None,
                    run=lambda c, **k: ran.append(c) or _cp(), download=flaky_download)
    assert out == "installed"
    assert any("Pack45" in u for u in tried) and any("Pack43" in u for u in tried)
    assert ran                                         # 검증된 둘째 후보로만 설치 1회


def test_install_failed_download_leaves_system_untouched(monkeypatch):
    """모든 후보가 실패하면 설치 프로그램을 '아예 돌리지 않고' failed-download, 시스템 불변."""
    monkeypatch.setattr(V, "installed", lambda **k: False)
    monkeypatch.setattr(V, "_is_admin", lambda: True)
    tried, ran, msgs = [], [], []

    def always_fail(dest, *, url, sha256, size):
        tried.append(url)
        raise OSError("네트워크 끊김")

    out = V.install(platform="win32", say=msgs.append,
                    run=lambda c, **k: ran.append(c) or _cp(), download=always_fail)
    assert out == "failed-download"
    assert len(tried) == len(V.CANDIDATES)             # 모든 후보를 시도
    assert ran == []                                   # 검증 실패 → 설치 프로그램 실행 안 함(롤백)
    assert any("시스템은 그대로" in m for m in msgs)


def test_install_failed_install_when_setup_exe_errors(monkeypatch, tmp_path):
    """검증은 됐지만 설치 프로그램 실행이 실패하면 failed-install."""
    monkeypatch.setattr(V, "installed", lambda **k: False)
    monkeypatch.setattr(V, "_is_admin", lambda: True)
    monkeypatch.setattr(V, "_extract_setup", lambda z, i: tmp_path / "VBCABLE_Setup_x64.exe")

    def boom_run(cmd, **k):
        raise OSError("설치 실행 실패")

    out = V.install(platform="win32", say=lambda *_: None, run=boom_run,
                    download=lambda dest, **k: dest.write_bytes(b"z") or dest)
    assert out == "failed-install"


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


# ---------------------------------------------------------------------------
# 핀 타임 서명 교차검증(순수 결정 — Linux CI 에서 가짜 verifier 로)
# ---------------------------------------------------------------------------
def _sig(status="Valid", org="BUREL VINCENT Entrepreneur individuel",
         issuer="GlobalSign nv-sa", chain_len=3, root=True):
    return V.SignatureResult(status=status, signer_org=org, issuer_org=issuer,
                             chain_len=chain_len, root_trusted=root)


def test_dn_org_parsing():
    assert V._dn_org("CN=x, O=BUREL VINCENT Entrepreneur individuel, C=FR") == \
        "BUREL VINCENT Entrepreneur individuel"
    assert V._dn_org("CN=only") == ""


def test_signer_ok_accepts_genuine_vbaudio():
    assert V.signer_ok(_sig()) is True


@pytest.mark.parametrize("bad", [
    _sig(status="NotTrusted"),                       # 신뢰 안 됨
    _sig(status="HashMismatch"),                     # 변조
    _sig(org="ACME CORP"),                           # 다른 퍼블리셔
    _sig(org="BUREL VINCENT MALICIOUS CORP"),        # 부분일치 우회 시도 → 정확일치라 거부
    _sig(chain_len=1),                               # self-signed
    _sig(root=False),                                # 루트 신뢰 안 됨
    _sig(issuer="Shady CA"),                         # 발급 CA 불일치
])
def test_signer_ok_rejects(bad):
    assert V.signer_ok(bad) is False


def _zip_download(url, dest, **k):
    import zipfile as _z
    with _z.ZipFile(dest, "w") as z:
        z.writestr("VBCABLE_Setup_x64.exe", b"MZ fake installer")
    return dest


def test_verify_url_ok_returns_pin_values():
    r = V.verify_url("https://x/VBCABLE_Driver_Pack99.zip",
                     download=_zip_download, verifier=lambda setup: _sig())
    assert r["ok"] is True and len(r["sha256"]) == 64 and r["size"] > 0


def test_verify_url_rejects_bad_signature():
    r = V.verify_url("https://x/p.zip", download=_zip_download,
                     verifier=lambda setup: _sig(org="ACME CORP"))
    assert r["ok"] is False and "서명 불합격" in r["reason"]


def test_verify_url_requires_https():
    r = V.verify_url("http://insecure/p.zip", download=V._plain_download,
                     verifier=lambda setup: _sig())
    assert r["ok"] is False and "https" in r["reason"].lower()


def test_cmd_pin_prints_candidate_only_when_signature_ok(capsys):
    import syncnote.vbcable_fetch as M
    # verify_url 을 가로채 ok/거부를 섞어 돌려줌
    def fake_verify(url, **k):
        return ({"ok": True, "sha256": "a" * 64, "size": 123, "signer": "BUREL VINCENT",
                 "status": "Valid", "reason": ""} if "good" in url
                else {"ok": False, "sha256": "", "size": 0, "signer": "", "status": "x",
                      "reason": "서명 불합격"})
    orig = M.verify_url
    M.verify_url = fake_verify
    try:
        rc = M.cmd_pin(["https://x/good.zip", "https://x/bad.zip"])
    finally:
        M.verify_url = orig
    out = capsys.readouterr().out
    assert rc == 0
    assert "Candidate(" in out and "a" * 64 in out        # 합격한 것만 핀 줄
    assert "[거부]" in out                                  # 불합격은 주석으로만


# ---------------------------------------------------------------------------
# VB-Audio 호스트 허용(실기에서 잡힌 버그: sox 다운로더가 sourceforge 만 허용)
# ---------------------------------------------------------------------------
def test_vbaudio_host_allowlist():
    assert V._vbaudio_host_ok("https://download.vb-audio.com/Download_CABLE/x.zip") is True
    assert V._vbaudio_host_ok("https://vb-audio.com/Cable/") is True
    assert V._vbaudio_host_ok("https://sourceforge.net/x") is False   # <- 이게 버그였음
    assert V._vbaudio_host_ok("http://download.vb-audio.com/x") is False   # https 아님
    assert V._vbaudio_host_ok("https://evil.example.com/x") is False


def test_vbaudio_check_raises_for_other_hosts():
    with pytest.raises(OSError, match="허용 밖"):
        V._vbaudio_check("https://sourceforge.net/x")


def test_verified_download_uses_vbaudio_opener(monkeypatch, tmp_path):
    seen = {}

    def fake_sox(dest, *, opener, url, sha256, size):
        seen["opener"] = opener
        return dest

    monkeypatch.setattr(V, "_sox_download", fake_sox)
    V._verified_download(tmp_path / "z", url="https://download.vb-audio.com/x.zip",
                         sha256="s", size=1)
    assert seen["opener"] is V._vbaudio_open        # sourceforge 전용 opener 가 아니라 vb-audio


# ---------------------------------------------------------------------------
# 비관리자면 UAC 로 스스로 승격(setup.bat 더블클릭 = 비관리자에서 설치되게)
# ---------------------------------------------------------------------------
def test_install_self_elevates_when_not_admin(monkeypatch):
    seq = [False, True]                          # 처음 없음 -> 승격 설치 후 있음
    monkeypatch.setattr(V, "installed", lambda **k: seq.pop(0))
    monkeypatch.setattr(V, "_is_admin", lambda: False)
    captured = {}

    def fake_run(cmd, **k):
        captured["cmd"] = cmd
        return _cp(rc=0)

    out = V.install(platform="win32", say=lambda *_: None, run=fake_run)
    assert out == "installed"
    joined = " ".join(captured["cmd"])
    assert "RunAs" in joined and "--elevated" in joined   # UAC 승격 재실행


def test_install_elevated_flag_does_not_recurse(monkeypatch):
    # 승격해서 다시 들어왔는데도 admin 이 아니면(승격 실패) 재귀하지 않고 skip
    monkeypatch.setattr(V, "installed", lambda **k: False)
    monkeypatch.setattr(V, "_is_admin", lambda: False)
    ran = []
    out = V.install(platform="win32", say=lambda *_: None, elevated=True,
                    run=lambda *a, **k: ran.append(a) or _cp())
    assert out == "skip" and ran == []           # 승격 재실행도 안 함


def test_install_uac_cancelled_is_skip(monkeypatch):
    monkeypatch.setattr(V, "installed", lambda **k: False)
    monkeypatch.setattr(V, "_is_admin", lambda: False)
    out = V.install(platform="win32", say=lambda *_: None,
                    run=lambda cmd, **k: _cp(rc=V.UAC_CANCELLED))
    assert out == "skip"


# ---------------------------------------------------------------------------
# VB-CABLE 설치 단계는 '사람이 실행하는' 스크립트에만, 스케줄러엔 없어야(UAC 멈춤 방지)
# ---------------------------------------------------------------------------
def test_vbcable_install_only_in_interactive_scripts():
    from pathlib import Path as _P
    scripts = _P(__file__).resolve().parents[1] / "scripts"

    def txt(n):
        return (scripts / n).read_text(encoding="ascii")

    # 사람이 더블클릭/직접 실행 -> 설치 단계 있어야
    for name in ("setup.bat", "doctor.bat", "devices.bat", "audio_check.bat"):
        assert "vbcable_fetch" in txt(name), f"{name} 에 설치 단계가 없음"

    # 스케줄러/백그라운드 -> 설치(UAC 승격) 있으면 비대화형에서 멈춤 -> 없어야
    for name in ("record_schedule.bat", "record_watch.bat", "record_guard.bat",
                 "eclass_sync.bat", "home_backup.bat", "home_prune.bat", "update.bat",
                 "transcribe_queue.bat", "stream_schedule.bat", "remote_ops.bat"):
        assert "vbcable_fetch" not in txt(name), f"{name}(스케줄러)에 설치 단계가 있으면 안 됨"

    # doctor/devices 는 편집기가 --json 으로 부름 -> 그때 설치가 돌지 않게 가드 필요
    for name in ("doctor.bat", "devices.bat"):
        assert 'not "%~1"=="--json"' in txt(name), f"{name} 에 --json 가드가 없음"
