"""다른 드라이브의 VeraCrypt 암호 컨테이너(vault.py) — 사용자 결정 2026-12-12.

- 다른 드라이브에는 세그먼트마다 컨테이너 하나로만 씀(녹화한 PC 사용자만 읽고 씀)
- 암호는 PC 에 DPAPI 로 봉인, 올리는 파일 메타데이터에도 남김
- 만든 것은 전부 숨김
- 업로드·전사가 끝나면 모두 삭제
가짜 VeraCrypt(폴더로 마운트 흉내)로 정리 규칙을, 설치돼 있으면 진짜로 명령을 확인합니다.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import pytest

from syncnote import vault as V

windows_only = pytest.mark.skipif(os.name != "nt", reason="DPAPI·숨김·ACL 은 Windows")


# ---------------------------------------------------------------------------
#  봉인·숨김·명령
# ---------------------------------------------------------------------------

@windows_only
def test_password_is_sealed_for_this_windows_user_only():
    blob = V.protect(b"pw-123")
    assert b"pw-123" not in blob and V.unprotect(blob) == b"pw-123"
    with pytest.raises(OSError):
        V.unprotect(blob[:-4] + b"xxxx")


@windows_only
def test_hidden_and_owner_only(tmp_path):
    f = tmp_path / "x.hc"
    f.write_bytes(b"x")
    V.hide(f)
    assert V.is_hidden(f)
    assert V.owner_only(f)


def test_commands_never_log_the_password_and_use_dynamic_only_on_ntfs(tmp_path):
    t = V.Tools(Path("VC.exe"), Path("VCF.exe"))
    ntfs = V.create_cmd(t, tmp_path / "a.hc", "PW", dynamic=True, filesystem="NTFS")
    fat = V.create_cmd(t, tmp_path / "a.hc", "PW", dynamic=False, filesystem="exFAT")
    assert "/dynamic" in ntfs and "/dynamic" not in fat
    assert ntfs[ntfs.index("/size") + 1] == V.DEFAULT_SIZE and fat[fat.index("/size") + 1] == V.FIXED_SIZE
    m = V.mount_cmd(t, tmp_path / "a.hc", "PW", "Z")
    assert m[m.index("/letter") + 1] == "Z" and "/quit" in m and "/silent" in m
    assert V.dismount_cmd(t, "Z")[1:3] == ["/dismount", "Z"]


def test_unavailable_veracrypt_is_reported(monkeypatch):
    monkeypatch.setattr(V, "find_tools", lambda: None)
    with pytest.raises(V.VaultUnavailable):
        V.ensure_tools()


# ---------------------------------------------------------------------------
#  가짜 VeraCrypt — 폴더 하나를 '마운트된 볼륨' 으로
# ---------------------------------------------------------------------------

@pytest.fixture
def fake(tmp_path, monkeypatch):
    """create/mount/dismount 를 흉내. 컨테이너마다 볼륨 폴더가 하나(내용이 마운트 사이에 유지)."""
    from syncnote import storage
    from syncnote.paths import Layout

    layout = Layout(tmp_path / "data")
    layout.ensure()
    over = tmp_path / "D" / "sync-note-overflow" / "recordings"
    storage.remember_root(layout.state, over)
    volumes = tmp_path / "volumes"
    calls: list[str] = []

    def create(base, state, name, **kw):
        c = Path(base) / V.VAULT_DIR / f"{name}{V.SUFFIX}"
        c.parent.mkdir(parents=True, exist_ok=True)
        c.write_bytes(b"encrypted")
        k = V.key_path(state, name)
        k.parent.mkdir(parents=True, exist_ok=True)
        k.write_bytes(b"sealed")
        (volumes / name).mkdir(parents=True, exist_ok=True)
        calls.append(f"create {name}")
        return V.Vault(c, k)

    def mount(v, **kw):
        v.letter = "Z"
        calls.append(f"mount {v.name}")
        return v

    def dismount(v, **kw):
        calls.append(f"dismount {v.name}")
        v.letter = ""
        return True

    monkeypatch.setattr(V, "create", create)
    monkeypatch.setattr(V, "mount", mount)
    monkeypatch.setattr(V, "dismount", dismount)
    monkeypatch.setattr(V.Vault, "mounted_root", property(lambda self: volumes / self.name))
    monkeypatch.setattr(V.Vault, "password", lambda self: "pw")
    return layout, over, calls


def _segment_in_vault(layout, over, name="20261209_093744_1"):
    v = V.create(over.parent, layout.state, name)
    rec = v.mounted_root / "recordings" / "2026-12-09" / "운동과건강"
    rec.mkdir(parents=True)
    (rec / "20261209_093744_part005.mkv").write_bytes(b"lecture")
    (v.mounted_root / "syncnote_origin.json").write_text(json.dumps(
        {"course_id": "", "label": "운동과건강", "day": "2026-12-09", "in_class": True}), encoding="utf-8")
    return v


class _Cfg:
    machine_label = "PC-1"

    def __init__(self, d=None):
        self.d = {"transcribe.enabled": True, **(d or {})}

    def get(self, k, default=None):
        return self.d.get(k, default)


def _sweep(layout, monkeypatch, *, upload_ok=True, confirm_ok=True):
    from syncnote import cli

    sent = []

    def upload(cfg, store, up, path, day, in_class=False):
        if not upload_ok:
            raise RuntimeError("네트워크")
        sent.append((path.name, day, in_class))
        from syncnote.state import sha256_file
        store.mark_uploaded(sha256_file(path), tag="lecture-recordings-2026-12-09",
                            asset_name=f"PC-1_lecture_{path.name}", size=path.stat().st_size)

    monkeypatch.setattr(cli, "_upload_recording_file", upload)
    monkeypatch.setattr(cli, "_uploader", lambda *a, **k: object())
    monkeypatch.setattr(cli, "_verify_on_github",
                        lambda up, rec, path: (confirm_ok, "ok" if confirm_ok else "태그 없음"))
    return cli._sweep_vaults(_Cfg(), layout, mux=lambda *a, **k: None), sent


def test_vault_is_deleted_once_upload_is_confirmed(fake, monkeypatch):
    layout, over, calls = fake
    v = _segment_in_vault(layout, over)
    (gone, kept), sent = _sweep(layout, monkeypatch)
    assert (gone, kept) == (1, 0)
    assert sent == [("20261209_093744_part005.mkv", date(2026, 12, 9), True)], "컨테이너 안 기록대로(수업·날짜)"
    assert not v.container.exists() and not v.key_file.exists(), "컨테이너와 봉인한 암호 모두 삭제"


def test_vault_is_kept_while_transcription_is_pending(fake, monkeypatch):
    """사용자 결정: 업로드와 전사가 모두 끝나야 지움."""
    from syncnote.transcribe.batch import QUEUE_FILE, Queue

    layout, over, calls = fake
    v = _segment_in_vault(layout, over)
    Queue(layout.state / QUEUE_FILE).add(Path("Z:/x.wav"), label="운동과건강", out_dir=layout.transcripts,
                                         vault=v.name, vault_rel="recordings/x.wav")
    (gone, kept), _ = _sweep(layout, monkeypatch)
    assert (gone, kept) == (0, 1) and v.container.exists()
    assert calls[-1] == f"dismount {v.name}", "지우지 않을 때도 해제는 함"


@pytest.mark.parametrize("upload_ok,confirm_ok", [(False, True), (True, False)])
def test_vault_is_kept_when_upload_fails_or_is_not_confirmed(fake, monkeypatch, upload_ok, confirm_ok):
    layout, over, _ = fake
    v = _segment_in_vault(layout, over)
    (gone, kept), _ = _sweep(layout, monkeypatch, upload_ok=upload_ok, confirm_ok=confirm_ok)
    assert (gone, kept) == (0, 1) and v.container.exists() and v.key_file.exists()


def test_transcription_mounts_the_vault_instead_of_dropping_the_item(fake, monkeypatch):
    """예전 대기열은 경로가 없으면 '사라짐' 으로 지웠다 — 해제된 컨테이너 안 파일이 그렇게 보인다."""
    from syncnote.transcribe import batch

    layout, over, calls = fake
    v = _segment_in_vault(layout, over)
    wav = v.mounted_root / "recordings" / "2026-12-09" / "운동과건강" / "audio" / "a.system.wav"
    wav.parent.mkdir()
    wav.write_bytes(b"RIFF")
    q = batch.Queue(layout.state / batch.QUEUE_FILE)
    q.add(Path("Y:/stale/path/a.system.wav"), label="x", out_dir=layout.transcripts,
          vault=v.name, vault_rel=str(wav.relative_to(v.mounted_root)))
    seen = []
    counts = {"attempted": 0, "succeeded": 0, "failed": 0, "missing": 0}
    monkeypatch.setattr(batch, "transcribe_file", lambda audio, *a, **k: seen.append(audio) or "ok")
    mounted: dict = {}
    batch._run_items(q.items[:], q, mounted, layout, counts, [], None, None, "ko", ("txt",), True, None,
                     _Cfg(), None, "cpu", None, None, 0)
    assert seen == [wav] and counts["succeeded"] == 1 and len(q) == 0
    assert f"mount {v.name}" in calls


def test_unopenable_vault_keeps_the_transcription_item(fake, monkeypatch):
    from syncnote.transcribe import batch

    layout, over, _ = fake
    monkeypatch.setattr(V, "open_by_name", lambda layout, name, **k: None)       # 드라이브가 빠짐
    q = batch.Queue(layout.state / batch.QUEUE_FILE)
    q.add(Path("Y:/a.wav"), label="x", out_dir=layout.transcripts, vault="gone", vault_rel="a.wav")
    counts = {"attempted": 0, "succeeded": 0, "failed": 0, "missing": 0}
    batch._run_items(q.items[:], q, {}, layout, counts, [], None, None, "ko", ("txt",), True, None,
                     _Cfg(), None, "cpu", None, None, 0)
    assert len(q) == 1 and counts["missing"] == 0, "지우지 않고 다음에"


def test_enqueue_segment_records_vault_and_inner_path(tmp_path):
    from datetime import datetime

    from syncnote.paths import Layout
    from syncnote.recorder.session import Segment
    from syncnote.transcribe import batch

    layout = Layout(tmp_path)
    root = tmp_path / "Z"
    wav = root / "recordings" / "d" / "audio" / "s.system.wav"
    seg = Segment(1, root / "s.mkv", datetime(2026, 12, 9, 9, 0), 10.0, ["system"], {"system": wav},
                  vault="20261209_1", vault_root=root)
    batch.enqueue_segment(_Cfg({"transcribe.batch.mode": "queue"}), layout, seg, "운동과건강")
    [item] = batch.Queue(layout.state / batch.QUEUE_FILE).items
    assert item["vault"] == "20261209_1" and Path(item["vault_rel"]) == Path("recordings/d/audio/s.system.wav")


def test_on_done_does_not_put_vault_paths_in_the_outbox(tmp_path, monkeypatch):
    """드라이브 글자가 마운트마다 바뀌어 '올릴 목록' 의 경로가 다음에는 '없음' 으로 지워진다."""
    from datetime import datetime
    from unittest.mock import MagicMock

    from syncnote import cli
    from syncnote.paths import Layout
    from syncnote.recorder import outbox
    from syncnote.recorder.session import Segment

    layout = Layout(tmp_path / "data")
    root = tmp_path / "Z"
    f = root / "recordings" / "s.mkv"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"x")
    monkeypatch.setattr(cli, "_uploader", lambda *a, **k: object())
    monkeypatch.setattr(cli, "_upload_recording_file", lambda *a, **k: None)
    monkeypatch.setattr("syncnote.transcribe.batch.enqueue_segment", lambda *a, **k: None)
    seg = Segment(1, f, datetime(2026, 12, 9, 9, 0), 1.0, vault="v1", vault_root=root)
    cli._post_segment_factory(_Cfg(), layout, MagicMock(), "운동과건강", upload=True, dry_run=False,
                              in_class=True)(seg)
    assert outbox.items(layout.state) == []
    origin = json.loads((root / "syncnote_origin.json").read_text(encoding="utf-8"))
    assert origin == {"course_id": "", "label": "운동과건강", "day": "2026-12-09", "in_class": True}


def test_password_goes_into_the_uploaded_files_metadata(tmp_path):
    """사용자 결정: 암호는 올리는 파일 메타데이터에. 세그먼트마다 달라 이미 올라간 그 녹화만 연다."""
    from syncnote.recorder import separate

    wav = tmp_path / "s.system.wav"
    wav.write_bytes(b"RIFF")
    note = separate.write_tracks(tmp_path / "s.mkv", None, [("system", wav, 0.0)], layout="separate",
                                 extra_tags={"syncnote_vault": "a.hc", "syncnote_vault_password": "pw"})
    assert separate.read_tracks(note)["extra_tags"]["syncnote_vault_password"] == "pw"


# ---------------------------------------------------------------------------
#  진짜 VeraCrypt — 설치돼 있을 때만
# ---------------------------------------------------------------------------

@pytest.mark.skipif(V.find_tools() is None, reason="VeraCrypt 가 설치돼 있지 않음")
def test_real_veracrypt_create_mount_write_hide_destroy(tmp_path):
    state = tmp_path / "state"
    base = tmp_path / "D" / "sync-note-overflow"
    v = V.create(base, state, "realtest")
    try:
        assert v.container.exists() and V.is_hidden(v.container)
        V.mount(v)
        f = v.mounted_root / "recordings" / "a.txt"
        f.parent.mkdir(parents=True)
        f.write_text("lecture", encoding="utf-8")
        assert f.read_text(encoding="utf-8") == "lecture"
        # 마운트 중에는 VeraCrypt 가 컨테이너 파일을 독점하므로(실기: PermissionError) 내린 뒤에 본다.
        assert V.dismount(v)
        assert b"lecture" not in v.container.read_bytes(), "컨테이너 안은 암호화돼 있어야"
        V.mount(v)       # 다시 열어도 내용이 그대로인지
        assert f.read_text(encoding="utf-8") == "lecture"
    finally:
        assert V.destroy(v, forget_key=True)
    assert not v.container.exists() and not v.key_file.exists()


# ---------------------------------------------------------------------------
#  설치 — 녹화와 분리(doctor·setup). MSI 우선, 서명 확인, 필요하면 UAC 승격 (사용자 결정 2026-12-12)
# ---------------------------------------------------------------------------

def test_recording_path_never_installs(monkeypatch):
    """ensure_tools(녹화 핫패스)는 설치하지 않고, 없으면 바로 물러선다 — 녹화 지연 방지."""
    monkeypatch.setattr(V, "find_tools", lambda: None)
    called = []
    monkeypatch.setattr(V, "install_veracrypt", lambda **k: called.append(1) or True)
    with pytest.raises(V.VaultUnavailable):
        V.ensure_tools()
    assert called == [], "녹화 중에는 설치를 시도하지 않는다"


def test_ensure_tools_returns_existing_install(monkeypatch):
    t = V.Tools(Path("a"), Path("b"))
    monkeypatch.setattr(V, "find_tools", lambda: t)
    assert V.ensure_tools() is t


def test_install_skips_entirely_when_already_present(monkeypatch):
    """find_tools() 통과면 다운로드·설치 로직을 아예 타지 않음(최상단)."""
    V.reset_install_attempt()
    monkeypatch.setattr(V, "find_tools", lambda: V.Tools(Path("a"), Path("b")))
    hit = []
    assert V.install_veracrypt(download=lambda *a: hit.append("dl") or True,
                               verify=lambda *a: True, run=lambda *a: hit.append("run")) is True
    assert hit == [], "이미 있으면 내려받지도 설치하지도 않음"


def test_install_downloads_verifies_signature_then_runs(monkeypatch):
    V.reset_install_attempt()
    tools = iter([None, V.Tools(Path("a"), Path("b"))])
    monkeypatch.setattr(V, "find_tools", lambda: next(tools))
    monkeypatch.setattr(V, "_is_windows", lambda: True)
    monkeypatch.setattr(V, "local_msi", lambda: None)
    monkeypatch.setattr(V, "reassemble_parts", lambda d: None)
    seen = {}

    def dl(url, dest, timeout):
        seen["url"] = url
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"msi")
        return True

    def verify(path, signer):
        seen["signer"] = signer
        return True

    def run(msi, timeout):
        seen["ran"] = Path(msi).name

    assert V.install_veracrypt(download=dl, verify=verify, run=run) is True
    assert seen["signer"] == "IDRIX" and seen["url"].endswith(".msi") and "veracrypt" in seen["url"].lower()
    assert seen["ran"].endswith(".msi")


def test_install_refuses_unsigned_or_wrong_publisher(monkeypatch):
    """서명이 유효하지 않거나 서명자가 IDRIX 가 아니면 실행하지 않는다(내려받은 바이너리 안전)."""
    V.reset_install_attempt()
    monkeypatch.setattr(V, "find_tools", lambda: None)
    monkeypatch.setattr(V, "_is_windows", lambda: True)
    monkeypatch.setattr(V, "local_msi", lambda: None)   # 다운로드 경로를 보려면 미리 둔 MSI 없음으로
    monkeypatch.setattr(V, "reassemble_parts", lambda d: None)
    ran = []

    def dl(u, d, t):
        Path(d).parent.mkdir(parents=True, exist_ok=True)
        Path(d).write_bytes(b"x")
        return True

    assert V.install_veracrypt(download=dl, verify=lambda p, s: False, run=lambda *a: ran.append(1)) is False
    assert ran == [], "서명 확인 실패면 실행하지 않음"


def test_install_stops_if_download_fails(monkeypatch):
    V.reset_install_attempt()
    monkeypatch.setattr(V, "find_tools", lambda: None)
    monkeypatch.setattr(V, "_is_windows", lambda: True)
    monkeypatch.setattr(V, "local_msi", lambda: None)   # 다운로드 경로를 보려면 미리 둔 MSI 없음으로
    monkeypatch.setattr(V, "reassemble_parts", lambda d: None)
    verified = []
    assert V.install_veracrypt(download=lambda *a: False, verify=lambda *a: verified.append(1) or True,
                               run=lambda *a: None) is False
    assert verified == [], "못 내려받으면 서명 확인·설치로 가지 않음"


def test_install_is_attempted_only_once_per_process(monkeypatch):
    V.reset_install_attempt()
    monkeypatch.setattr(V, "find_tools", lambda: None)
    monkeypatch.setattr(V, "_is_windows", lambda: True)
    monkeypatch.setattr(V, "local_msi", lambda: None)   # 다운로드 경로를 보려면 미리 둔 MSI 없음으로
    monkeypatch.setattr(V, "reassemble_parts", lambda d: None)
    tries = []
    for _ in range(3):
        V.install_veracrypt(download=lambda u, d, t: tries.append(1) or False,
                            verify=lambda *a: True, run=lambda *a: None)
    assert tries == [1], "실패한 설치를 한 프로세스에서 다시 시도하지 않음"
    V.reset_install_attempt()


def test_install_runs_the_wizard_driver_not_qn(monkeypatch):
    """/qn 무음 설치 대신 실제 마법사 창을 띄워 UIA 로 누르는 스크립트를 부른다(2026-12-13)."""
    import types as _t
    cmds = []
    monkeypatch.setattr(V.subprocess, "run",
                        lambda cmd, **kw: cmds.append(cmd) or _t.SimpleNamespace(returncode=0, stdout="", stderr=""))
    V._run_wizard(Path("x.msi"), 60)
    cmd = cmds[-1]
    assert cmd[0] == "powershell" and str(V.wizard_script()) in cmd and "x.msi" in cmd
    assert "/qn" not in " ".join(cmd) and "msiexec" not in cmd
    assert V.install_veracrypt.__kwdefaults__["run"] is V._run_wizard


def test_wizard_script_drives_the_real_wizard():
    """마법사 드라이버 계약: 승격, 실제 MSI 이름, /qn 없음, 누르기 사다리(WM_COMMAND 먼저)와 확인,
    Finish 는 msiexec 가 끝나야 완료, 팝업 정책(재시작·취소 확인은 No), 중첩 창(팝업) 처리."""
    ps = V.wizard_script().read_text(encoding="utf-8")
    for needed in ("-Verb RunAs", "UIAutomationClient", "i accept the terms in the license agreement",
                   '"next"', '"install"', '"finish"',
                   "WM_COMMAND", "Wait-Gone", "Bring-ToFront", "BM_CLICK", "Install-Confirmed",
                   "restart|reboot", "are you sure you want to cancel", "IsWindowEnabled",
                   "ControlType]::Window", "TimeoutSec", "HardCapSec"):
        assert needed in ps, f"마법사 드라이버에서 빠지면 안 되는 부분: {needed}"
    code = chr(10).join(ln for ln in ps.splitlines() if not ln.lstrip().startswith("#"))
    assert "/qn" not in code
    assert 'name = "cancel"' not in code and 'name = "back"' not in code, "취소·뒤로는 절대 누르지 않음"
    assert "$W::" not in code, "대소문자 무시: 루프 변수 $w 가 덮어씀 — $Win32 를 씀"
    assert not any(ln.startswith("'@") for ln in ps.splitlines()), "오프라인 패커가 '@ 로 감싸 내장함"
    # VeraCrypt 자체 설치 코드(SYSTEM)의 질문 상자는 UIPI 로 못 누름(실측) → 그 코드에 넘기는 UILEVEL 만
    # 2 로 바꾸는 변환(MST). 마법사(전체 UI)는 그대로, 원본 MSI·서명도 그대로.
    assert "New-QuietVendorTransform" in ps and "TRANSFORMS=" in ps and 'UILEVEL=2' in ps
    assert "PreInst_SetData" in ps and "KeepVendorPrompts" in ps
    assert "-not $r)" not in code, "COM 레코드는 PowerShell 이 비어 보이게 할 수 있음 — $null 비교"
    assert all(ord(c) < 128 for c in ps), "ASCII 만(PowerShell 5.1·오프라인 패커)"
    # 이름 찾기가 실패하면 실제 컨트롤 id 로(코드 기반) — 측정한 id 를 MSI 해시에 묶음, 허용 목록만 누름.
    assert "Decide-ByUid" in ps and "Act-ById" in ps and "GetDlgItem" in ps and "ForceUidFallback" in ps
    assert V.MSI_SHA256 in ps, "id 표는 vault.py 가 핀한 같은 MSI 에만"
    for never in ("2726", "2766", "2793", "2914", "2915", "2920"):        # Cancel, Back, Yes, Change, Repair, Remove
        assert never in ps, f"절대 누르지 않을 id 빠짐: {never}"
    assert "DM_GETDEFID" in ps, "기본 단추를 맹목적으로 누르지 않는 이유(Progress/Prepare 의 기본=Cancel) 기록"
    # Finish 빠른 경로: 400ms UIA 틱 사이를 25ms 조각으로 나눠 Win32 확인(0.017ms) — 보이면 바로 누름.
    assert "Find-FinishFast" in ps and "Start-Sleep -Milliseconds 25" in ps
    assert "Start-Sleep -Milliseconds 20 }" in ps, "확인 폴링 20ms"
    assert "IsWindowEnabled($top)" in ps, "모달 팝업이 떠 있으면 Finish 를 누르지 않음"
    # 모든 단추: 25ms 마다 Win32 빠른 처리(같은 Decide·id 대체), UIA 는 예비(빠른 처리가 움직이는 동안 손 안 댐)
    assert "Fast-Pass" in ps and "Controls-Win32" in ps and "uiaMayAct" in ps
    assert "Wait-Checked" in ps and "Start-Sleep -Milliseconds 300" not in ps, "체크박스도 고정 300ms 대신 폴링"
    # X 버튼 전수조사: X = 그 화면의 취소 단추. WaitForCostingDlg·MsiRMFilesInUse 에서는 X 가 설치를 끝냄.
    for never in ('"return"', '"exit"', '"yes"', '"cancel"', '"back"', '"remove"', '"repair"', '"change"'):
        assert never in ps.split("$NeverPress = @(")[1].split(")")[0], f"누르지 않을 이름 빠짐: {never}"
    assert "if ($NeverPress -contains" in ps, "Press 가 금지 이름을 거부"
    wm_close = ps[ps.index("Installed and committed, but the last page will not close"):]
    assert 'ContainsKey("finish")' in wm_close.split("Say ")[0], "WM_CLOSE(=X)는 Finish 가 보이는 화면에만"
    # 누르기 직전 재확인: 그 사이 모달 팝업이 떴으면(페이지 비활성) 누르지 않음(실기 혼돈 시험에서 Install 을 막음)
    press = ps[ps.index("function Press($el"):]
    assert "IsWindowEnabled($root)" in press.split("$parent = ")[0]
    # 시험용 혼돈 X: 함정 화면(Return·Finish·Yes 가 있는 화면)에는 X 를 누르지 않음
    assert "ChaosX" in ps and 'ContainsKey("return")' in ps



@windows_only
def test_real_signature_check_rejects_an_unsigned_file(tmp_path):
    f = tmp_path / "fake.msi"
    f.write_bytes(b"not a real signed msi")
    assert V._signed_by(f, "IDRIX") is False


def test_local_msi_is_used_before_downloading(monkeypatch, tmp_path):
    """PC 에 미리 둔 MSI 가 있으면 내려받지 않고 그것으로 설치(오프라인·망 차단 PC)."""
    V.reset_install_attempt()
    monkeypatch.setattr(V, "find_tools", lambda: None)
    monkeypatch.setattr(V, "_is_windows", lambda: True)
    monkeypatch.setattr(V, "local_msi", lambda: None)   # 다운로드 경로를 보려면 미리 둔 MSI 없음으로
    monkeypatch.setattr(V, "reassemble_parts", lambda d: None)
    msi = tmp_path / "VeraCrypt_Setup_x64_1.26.31.msi"
    msi.write_bytes(b"msi")
    monkeypatch.setattr(V, "local_msi", lambda: msi)
    downloaded = []
    ran = []
    V.install_veracrypt(download=lambda *a: downloaded.append(1) or True,
                        verify=lambda p, s: True, run=lambda m, t: ran.append(Path(m)))
    assert downloaded == [], "미리 둔 MSI 가 있으면 내려받지 않음"
    assert ran == [msi]


def test_local_msi_still_verified_before_running(monkeypatch, tmp_path):
    V.reset_install_attempt()
    monkeypatch.setattr(V, "find_tools", lambda: None)
    monkeypatch.setattr(V, "_is_windows", lambda: True)
    monkeypatch.setattr(V, "local_msi", lambda: None)   # 다운로드 경로를 보려면 미리 둔 MSI 없음으로
    monkeypatch.setattr(V, "reassemble_parts", lambda d: None)
    msi = tmp_path / "x.msi"
    msi.write_bytes(b"msi")
    monkeypatch.setattr(V, "local_msi", lambda: msi)
    ran = []
    assert V.install_veracrypt(verify=lambda p, s: False, run=lambda m, t: ran.append(1)) is False
    assert ran == [], "미리 둔 MSI 도 서명 확인 실패면 실행 안 함"


def test_local_msi_finds_tools_folder_and_env(monkeypatch, tmp_path):
    monkeypatch.delenv("SYNCNOTE_VERACRYPT_MSI_PATH", raising=False)
    root = tmp_path / "repo" / "src" / "syncnote"
    root.mkdir(parents=True)
    monkeypatch.setattr(V, "__file__", str(root / "vault.py"))
    assert V.local_msi() is None
    vdir = tmp_path / "repo" / "tools" / "veracrypt"
    vdir.mkdir(parents=True)
    (vdir / "VeraCrypt_Setup_x64_1.26.31.msi").write_bytes(b"x")
    assert V.local_msi() == vdir / "VeraCrypt_Setup_x64_1.26.31.msi"
    env_msi = tmp_path / "custom.msi"
    env_msi.write_bytes(b"x")
    monkeypatch.setenv("SYNCNOTE_VERACRYPT_MSI_PATH", str(env_msi))
    assert V.local_msi() == env_msi, "env 가 tools/ 보다 우선"


def test_verify_msi_rejects_wrong_hash(monkeypatch, tmp_path):
    monkeypatch.setattr(V, "MSI_SHA256", "0" * 64)
    f = tmp_path / "x.msi"
    f.write_bytes(b"not the pinned bytes")
    signed = []
    monkeypatch.setattr(V, "_signed_by", lambda p, s: signed.append(1) or True)
    assert V._verify_msi(f, "IDRIX") is False
    assert signed == [], "해시가 다르면 서명 검사까지 가지 않음"


@windows_only
def test_real_pinned_hash_matches_the_official_msi_if_present():
    """tools/veracrypt 에 MSI 를 두면, 핀한 SHA-256 과 실제로 일치하는지 확인."""
    msi = V.local_msi()
    if msi is None or not V.MSI_SHA256:
        import pytest
        pytest.skip("미리 둔 MSI 없음")
    assert V._sha256(msi).lower() == V.MSI_SHA256.lower()


def test_packer_script_keeps_the_verification_and_wizard_install():
    """오프라인 단일 설치기 패커(scripts/pack_vault_installer.ps1)에서 안전장치가 빠지지 않게 고정.
    실행은 Windows 전용이라 CI 에서 돌리지 않고, 핵심 단계가 들어 있는지만 본다."""
    root = Path(__file__).resolve().parents[1]
    ps = (root / "scripts" / "pack_vault_installer.ps1").read_text(encoding="utf-8")
    for needed in ("Get-FileHash", "Get-AuthenticodeSignature", "-Verb RunAs",
                   "FromBase64String", "IDRIX", "vault_wizard_install.ps1"):
        assert needed in ps, f"패커에서 빠지면 안 되는 부분: {needed}"
    code = chr(10).join(ln for ln in ps.splitlines() if not ln.lstrip().startswith("#"))
    assert '"/qn"' not in code, "무음 설치(/qn)로 되돌아가지 않음"


def test_reassemble_parts_rebuilds_the_exact_msi():
    """저장소에 넣은 조각이 원본 MSI 로 정확히 합쳐지고, 핀한 SHA-256 과 일치하는지."""
    import tempfile

    if not V.part_dir().exists() or not any(V.part_dir().glob("*.msi.[0-9][0-9][0-9]")):
        import pytest
        pytest.skip("저장소에 MSI 조각이 없음")
    d = Path(tempfile.mkdtemp())
    try:
        msi = V.reassemble_parts(d)
        assert msi is not None and msi.exists()
        assert V._sha256(msi).lower() == V.MSI_SHA256.lower(), "조각 합본이 핀한 해시와 달라짐"
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def test_install_uses_repo_parts_when_no_whole_msi(monkeypatch, tmp_path):
    """미리 둔 whole MSI 가 없으면 저장소 조각을 합쳐 쓴다(외부 다운로드 없이)."""
    V.reset_install_attempt()
    monkeypatch.setattr(V, "find_tools", lambda: None)
    monkeypatch.setattr(V, "_is_windows", lambda: True)
    monkeypatch.setattr(V, "local_msi", lambda: None)
    built = tmp_path / "VeraCrypt_Setup_x64_1.26.31.msi"
    built.write_bytes(b"msi-from-parts")
    monkeypatch.setattr(V, "reassemble_parts", lambda d: built)
    downloaded = []
    ran = []
    V.install_veracrypt(download=lambda *a: downloaded.append(1) or True,
                        verify=lambda p, s: True, run=lambda m, t: ran.append(Path(m).name))
    assert downloaded == [], "조각이 있으면 내려받지 않음"
    assert ran == ["VeraCrypt_Setup_x64_1.26.31.msi"]


# ---------------------------------------------------------------------------
#  녹화를 멈추게 하지 않기(교차검증 2026-12-14): VeraCrypt 대화상자·자리 부족
# ---------------------------------------------------------------------------

def test_size_bytes():
    assert V._size_bytes("2G") == 2 << 30 and V._size_bytes("8G") == 8 << 30
    assert V._size_bytes("64M") == 64 << 20 and V._size_bytes("123") == 123


def test_run_kills_veracrypt_when_it_shows_a_dialog(monkeypatch):
    """실측: /silent 여도 '빈 공간 부족' 모달 대화상자를 띄우고 OK 를 기다리며 멈춤."""
    import sys
    import time as _time
    monkeypatch.setattr(V, "_visible_windows", lambda pid: ["VeraCrypt Volume Creation Wizard | OK | not enough"])
    t0 = _time.time()
    r = V._run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=900)
    assert _time.time() - t0 < 10, "대화상자가 보이면 기다리지 않고 끝냄"
    assert r.returncode != 0 and "대화상자" in r.stderr


def test_run_returns_normally_without_a_dialog(monkeypatch):
    import sys
    monkeypatch.setattr(V, "_visible_windows", lambda pid: [])
    r = V._run([sys.executable, "-c", "print('ok')"], timeout=60)
    assert r.returncode == 0 and "ok" in r.stdout


def test_create_refuses_early_when_the_drive_is_too_full(monkeypatch, tmp_path):
    """자리가 모자라면 VeraCrypt 를 띄우지도 않고(대화상자 방지) 바로 물러섬, 암호도 안 남김."""
    import collections
    monkeypatch.setattr(V, "filesystem_of", lambda p: "FAT32")
    monkeypatch.setattr(V.shutil, "disk_usage",
                        lambda p: collections.namedtuple("U", "total used free")(1, 1, 600 << 20))
    ran = []
    t = V.Tools(Path("vc.exe"), Path("fmt.exe"))
    with pytest.raises(V.VaultUnavailable):
        V.create(tmp_path / "D" / "sync-note-overflow", tmp_path / "state", "x", tools=t,
                 run=lambda *a, **k: ran.append(1))
    assert ran == [] and not list((tmp_path / "state").rglob("*.key"))


def test_create_leaves_no_key_when_veracrypt_fails(monkeypatch, tmp_path):
    import collections
    import types as _t
    monkeypatch.setattr(V, "filesystem_of", lambda p: "NTFS")
    monkeypatch.setattr(V.shutil, "disk_usage",
                        lambda p: collections.namedtuple("U", "total used free")(1, 1, 100 << 30))
    monkeypatch.setattr(V, "protect", lambda b: b)
    t = V.Tools(Path("vc.exe"), Path("fmt.exe"))
    with pytest.raises(V.VaultUnavailable):
        V.create(tmp_path / "D" / "sync-note-overflow", tmp_path / "state", "x", tools=t,
                 run=lambda *a, **k: _t.SimpleNamespace(returncode=-1, stdout="", stderr="dialog"))
    assert not list((tmp_path / "state").rglob("*.key")), "실패하면 봉인한 암호도 지움"


def test_install_is_deferred_during_a_live_capture(monkeypatch, capsys):
    """VB-CABLE 과 같은 게이트: 라이브 녹화·중계 중엔 드라이버 설치를 미룸(종료 코드 3)."""
    monkeypatch.setattr(V, "find_tools", lambda: None)
    monkeypatch.setattr(V, "live_capture", lambda: "운동과건강")
    called = []
    monkeypatch.setattr(V, "install_veracrypt", lambda **k: called.append(1))
    assert V.main(["--install"]) == 3
    assert called == [] and "미룹니다" in capsys.readouterr().out


def test_install_proceeds_when_nothing_is_live(monkeypatch):
    monkeypatch.setattr(V, "find_tools", lambda: None)
    monkeypatch.setattr(V, "live_capture", lambda: "")
    called = []
    monkeypatch.setattr(V, "install_veracrypt", lambda **k: called.append(1))
    assert V.main(["--install"]) == 1 and called == [1]


# ---------------------------------------------------------------------------
#  뒷정리: SYSTEM 고아 정리 작업, 주인 없는 마운트, 짝 잃은 컨테이너·암호 (2026-12-14)
# ---------------------------------------------------------------------------

def test_reaper_task_is_narrow_and_tamper_proof():
    """SYSTEM 으로 도는 것: 파일이 아닌 내장 명령, 일반 사용자는 실행만, /silent 고아만, 암호 안 남김."""
    root = Path(__file__).resolve().parents[1]
    ps = (root / "scripts" / "vault_reaper_task.ps1").read_text(encoding="utf-8")
    assert "-EncodedCommand" in ps, "SYSTEM 이 사용자 쓰기 가능 폴더의 파일을 실행하지 않음"
    assert "(A;;GRGX;;;AU)" in ps and "(A;;FA;;;SY)" in ps, "일반 사용자는 읽기·실행만"
    assert "S-1-5-18" in ps
    assert "/silent" in ps and "parentAlive" in ps and "-lt 20" in ps, "우리 무인 실행의 고아만"
    reaper = ps[ps.index("$reaper = @'"):ps.index("'@", ps.index("$reaper = @'"))]
    assert "$cl" in reaper and "$cl\"" not in reaper and "{6}" not in reaper
    log_line = next(ln for ln in reaper.splitlines() if "killed={1}" in ln)
    assert "CommandLine" not in log_line and "$cl" not in log_line, "명령줄(암호)을 로그에 안 남김"


def test_reap_orphans_only_wakes_the_task_when_veracrypt_runs(monkeypatch):
    import types as _t
    monkeypatch.setattr(V, "_is_windows", lambda: True)
    calls = []

    def run(cmd, **kw):
        calls.append(cmd[0])
        out = "VeraCrypt Format.exe  11724 Console" if cmd[0] == "tasklist" and has else ""
        return _t.SimpleNamespace(returncode=0, stdout=out)

    has = False
    assert V.reap_orphans(run=run) is False and calls == ["tasklist"]
    has = True
    calls.clear()
    assert V.reap_orphans(run=run) is True and calls == ["tasklist", "schtasks"]


def test_mounts_are_recorded_and_stale_ones_released(monkeypatch, tmp_path):
    """실측: 마운트한 채 프로세스가 죽으면 다시 마운트가 안 됨 → 지킴이가 먼저 내림."""
    import types as _t
    state = tmp_path / "state"
    v = V.Vault(tmp_path / "x.hc", V.key_path(state, "x"))
    V._note_mount(v, "Z")
    m = V._read_mounts(state / V.KEY_DIR)
    assert m["x"]["letter"] == "Z" and m["x"]["pid"] == os.getpid()
    ran = []
    t = V.Tools(Path("vc.exe"), Path("fmt.exe"))
    monkeypatch.setattr(V, "_is_veracrypt_letter", lambda letter: True)
    assert V.release_stale(state, tools=t, run=lambda c, **k: ran.append(c)) == 0, "주인 살아 있으면 안 건드림"
    monkeypatch.setattr(V, "_owner_alive", lambda rec: False)
    n = V.release_stale(state, tools=t,
                        run=lambda c, **k: ran.append(c) or _t.SimpleNamespace(returncode=0))
    assert n == 1 and ran[-1][1:3] == ["/dismount", "Z"]
    assert V._read_mounts(state / V.KEY_DIR) == {}
    V._note_mount(v, "Y")
    V._note_mount(v, None)
    assert V._read_mounts(state / V.KEY_DIR) == {}, "해제하면 기록도 지움"


def test_prune_never_deletes_lone_keys_or_unopenable_containers(tmp_path, monkeypatch):
    """정규화(2026-12-14): 정리는 지우지 않음 — 되살리기·격리만. 키링을 못 쓰면(UNKNOWN) 아무것도 안 함."""
    import time as _time
    state = tmp_path / "state"
    base = tmp_path / "D" / "sync-note-overflow"
    (base / V.VAULT_DIR).mkdir(parents=True)
    kd = state / V.KEY_DIR
    kd.mkdir(parents=True)
    old = _time.time() - 7200
    lone_c = base / V.VAULT_DIR / "lonec.hc"
    lone_c.write_bytes(b"x")
    lone_k = kd / "lonek.key"
    lone_k.write_bytes(b"k")
    for f in (lone_c, lone_k):
        os.utime(f, (old, old))
    assert V.prune_orphans([base], state) == 0           # 키링 꺼짐(테스트 기본) = UNKNOWN
    assert lone_c.exists() and lone_k.exists()


def test_orphan_keys_kept_while_an_overflow_drive_is_unplugged(tmp_path):
    import time as _time
    state = tmp_path / "state"
    kd = state / V.KEY_DIR
    kd.mkdir(parents=True)
    k = kd / "onusb.key"
    k.write_bytes(b"k")
    os.utime(k, (_time.time() - 7200,) * 2)
    missing = Path("Q:/no-such-drive/sync-note-overflow") if os.name == "nt" else tmp_path / "gone" / "x"
    if os.name != "nt":
        import pytest
        pytest.skip("드라이브 글자 개념은 Windows")
    assert V.prune_orphans([missing], state) == 0 and k.exists(), "빠진 USB 에 짝이 있을 수 있음"



# ---------------------------------------------------------------------------
#  <2> 정규화 삭제 안전장치: GitHub 릴리스·태그·SHA-256 교차확인 (2026-12-14)
# ---------------------------------------------------------------------------

class _FakeUp:
    def __init__(self, *, release=True, draft=False, tag=True, digest=True, size=7):
        self.release, self.draft, self.tag, self.digest, self.size = release, draft, tag, digest, size
        self.forgot = []

    def forget(self, tag):
        self.forgot.append(tag)

    def get_release(self, tag):
        return {"id": 1, "tag_name": tag, "draft": self.draft} if self.release else None

    def tag_exists(self, tag):
        return self.tag

    def find_asset(self, tag, name):
        import hashlib
        a = {"name": name, "size": self.size}
        if self.digest:
            a["digest"] = "sha256:" + hashlib.sha256(b"lecture").hexdigest()
        return a


@pytest.mark.parametrize("up,ok", [
    ({}, True),
    ({"release": False}, False),
    ({"draft": True}, False),
    ({"tag": False}, False),           # 초안처럼 태그 없이 에셋만
    ({"digest": False}, False),        # 해시 없으면 크기만으로 통과시키지 않음(엄격)
    ({"size": 8}, False),
])
def test_verify_on_github_needs_release_tag_and_sha(tmp_path, up, ok):
    import hashlib

    from syncnote import cli
    f = tmp_path / "a.mkv"
    f.write_bytes(b"lecture")
    u = _FakeUp(**up)
    rec = {"tag": "lecture-recordings-2026-12-14", "asset": "PC-1_a.mkv",
           "sha256": hashlib.sha256(b"lecture").hexdigest()}
    got, why = cli._verify_on_github(u, rec, f)
    assert got is ok, why
    assert u.forgot == ["lecture-recordings-2026-12-14"], "캐시가 아니라 GitHub 에 새로 물어봄"


def test_verify_on_github_fails_closed_on_errors(tmp_path):
    from syncnote import cli
    f = tmp_path / "a.mkv"
    f.write_bytes(b"x")

    class Boom(_FakeUp):
        def get_release(self, tag):
            raise RuntimeError("401")

    assert cli._verify_on_github(Boom(), {"tag": "t", "asset": "a"}, f)[0] is False
    assert cli._verify_on_github(_FakeUp(), {}, f)[0] is False, "업로드 기록 없으면 지우지 않음"


# ---------------------------------------------------------------------------
#  <1> 키링 백업: 예기치 않은 종료 복구, GitHub 확인 뒤에만 지움 (2026-12-14)
# ---------------------------------------------------------------------------

class _FakeKeyring:
    def __init__(self):
        self.d = {}

    def get_password(self, svc, user):
        return self.d.get((svc, user))

    def set_password(self, svc, user, pw):
        self.d[(svc, user)] = pw

    def delete_password(self, svc, user):
        self.d.pop((svc, user))


@pytest.fixture
def kr(monkeypatch):
    k = _FakeKeyring()
    monkeypatch.setattr(V, "_kr", lambda: k)
    monkeypatch.setattr(V, "protect", lambda b: b"P" + b)
    monkeypatch.setattr(V, "unprotect", lambda b: b[1:] if b[:1] == b"P" else (_ for _ in ()).throw(OSError("bad")))
    return k


def test_keyring_backup_holds_key_and_drive_and_letter(kr, tmp_path):
    v = V.Vault(tmp_path / "D" / "sync-note-overflow" / ".v" / "n1.hc", tmp_path / "k" / "n1.key")
    assert V.keyring_backup(v, "pw1")
    e = V.keyring_get("n1")
    assert e["pw"] == "pw1" and e["container"].endswith("n1.hc") and "drive" in e and "root" in e["drive"]
    assert V.keyring_names() == ["n1"]
    V.keyring_set_letter("n1", "Z")
    assert V.keyring_get("n1")["letter"] == "Z"
    V.keyring_forget("n1")
    assert V.keyring_get("n1") is None and V.keyring_names() == []


def test_password_falls_back_to_keyring_and_restores_the_key_file(kr, tmp_path):
    """예기치 않은 종료로 봉인 암호 파일이 없거나 깨져도 키링 백업으로 연다."""
    kp = tmp_path / "state" / V.KEY_DIR / "n2.key"
    v = V.Vault(tmp_path / "n2.hc", kp)
    V.keyring_backup(v, "pw2")
    assert v.password() == "pw2" and kp.exists(), "없던 파일을 되살림"
    kp.write_bytes(b"garbage")
    assert v.password() == "pw2", "깨진 파일이어도"


def test_pending_finds_vault_whose_key_file_was_lost(kr, tmp_path):
    base = tmp_path / "D" / "sync-note-overflow"
    (base / V.VAULT_DIR).mkdir(parents=True)
    c = base / V.VAULT_DIR / "n3.hc"
    c.write_bytes(b"x")
    state = tmp_path / "state"
    V.keyring_backup(V.Vault(c, V.key_path(state, "n3")), "pw3")
    got = V.pending([], state)                       # overflow_roots.json 을 잃었어도 키링으로
    assert [p.name for p in got] == ["n3"] and V.key_path(state, "n3").exists()


def test_prune_restores_from_keyring_instead_of_deleting(kr, tmp_path):
    import time as _time
    base = tmp_path / "D" / "sync-note-overflow"
    (base / V.VAULT_DIR).mkdir(parents=True)
    c = base / V.VAULT_DIR / "n4.hc"
    c.write_bytes(b"x")
    os.utime(c, (_time.time() - 7200,) * 2)
    state = tmp_path / "state"
    V.keyring_backup(V.Vault(c, V.key_path(state, "n4")), "pw4")
    assert V.prune_orphans([base], state) == 1, "처리 1건(되살림)"
    assert c.exists() and V.key_path(state, "n4").exists(), "암호 파일만 없으면 지우지 말고 되살림"


def test_destroy_keeps_keyring_unless_told(kr, tmp_path):
    c = tmp_path / "n5.hc"
    c.write_bytes(b"x")
    v = V.Vault(c, tmp_path / "n5.key")
    V.keyring_backup(v, "pw5")
    assert V.destroy(v)
    assert V.keyring_get("n5") is not None, "GitHub 확인 없이 지운 경우엔 백업을 남김"
    c.write_bytes(b"x")
    assert V.destroy(v, forget_key=True) and V.keyring_get("n5") is None


def test_sweep_forgets_keyring_only_after_github_verification(fake, monkeypatch, kr):
    layout, over, _ = fake
    v = _segment_in_vault(layout, over)
    V.keyring_backup(v, "pw")
    (gone, kept), _ = _sweep(layout, monkeypatch, confirm_ok=False)
    assert (gone, kept) == (0, 1) and V.keyring_get(v.name) is not None, "확인 실패: 컨테이너·키링 모두 남김"
    (gone, kept), _ = _sweep(layout, monkeypatch, confirm_ok=True)
    assert (gone, kept) == (1, 0) and V.keyring_get(v.name) is None, "확인되면 키링도 지움"



# ---------------------------------------------------------------------------
#  1단계 정규화: 세 가지 상태(있음/없음/모름), 주인 기록, 지우지 않고 격리 (2026-12-14)
# ---------------------------------------------------------------------------

def test_probe_keyring_tells_absent_from_unknown(monkeypatch):
    k = _FakeKeyring()
    monkeypatch.setattr(V, "_kr", lambda: k)
    assert V.probe_keyring("n").state == V.ABSENT
    k.d[(V._svc("n"), V._KR_USER)] = "{not json"
    assert V.probe_keyring("n").state == V.UNKNOWN, "깨진 항목은 '없음'이 아님"
    k.d[(V._svc("n"), V._KR_USER)] = json.dumps({"pw": "p"})
    assert V.probe_keyring("n").found

    class Broken(_FakeKeyring):
        def get_password(self, svc, user):
            raise RuntimeError("backend down")

    monkeypatch.setattr(V, "_kr", lambda: Broken())
    assert V.probe_keyring("n").state == V.UNKNOWN
    monkeypatch.setattr(V, "_kr", lambda: None)
    assert V.probe_keyring("n").state == V.UNKNOWN, "키링을 못 쓰면 없다고 단정하지 않음"


def test_probe_file_and_listing(tmp_path):
    f = tmp_path / "a.key"
    assert V.probe_file(f).state == V.ABSENT
    f.write_bytes(b"x")
    assert V.probe_file(f).found
    assert V.probe_file(tmp_path / "nodir" / "a.key").state == V.ABSENT, "드라이브가 읽히면 폴더째 없어도 확실히 없음"
    if os.name == "nt":
        assert V.probe_file(Path("Q:/x/a.key")).state == V.UNKNOWN, "드라이브가 없으면 모름"
    base = tmp_path / "sync-note-overflow"
    assert V.probe_listing(base).state == V.ABSENT
    (base / V.VAULT_DIR).mkdir(parents=True)
    (base / V.VAULT_DIR / "x.hc").write_bytes(b"x")
    assert [p.name for p in V.probe_listing(base).value] == ["x.hc"]
    if os.name == "nt":
        assert V.probe_listing(Path("Q:/no-drive/sync-note-overflow")).state == V.UNKNOWN


def test_owner_file_and_is_mine(tmp_path, monkeypatch):
    monkeypatch.setattr(V, "_machine_id", lambda: "M1")
    monkeypatch.setattr(V, "_user_sid", lambda: "S-1")
    c = tmp_path / "x.hc"
    c.write_bytes(os.urandom(64) + b"rest")
    monkeypatch.setattr(V, "hide", lambda p: None)
    V.write_owner(c)
    o = V.probe_owner(c)
    assert o.found and V.is_mine(o.value) and o.value["fp"] == V.fingerprint(c)
    assert not V.is_mine({**o.value, "machine": "M2"}) and not V.is_mine({**o.value, "user": "S-2"})


# 모든 조합: 암호 파일 × 키링 × 주인 — 불변식: 지우지 않음, 모름이면 손대지 않음, 남의 것은 안 건드림
@pytest.mark.parametrize("keyfile", ["found", "absent"])
@pytest.mark.parametrize("keyring", ["found", "absent", "unknown", "corrupt", "off"])
@pytest.mark.parametrize("owner", ["mine", "other_pc", "other_user", "none", "corrupt"])
def test_prune_decision_table(tmp_path, monkeypatch, keyfile, keyring, owner):
    import time as _time
    monkeypatch.setattr(V, "_machine_id", lambda: "M1")
    monkeypatch.setattr(V, "_user_sid", lambda: "S-1")
    monkeypatch.setattr(V, "hide", lambda p: None)
    monkeypatch.setattr(V, "protect", lambda b: b"P" + b)
    state = tmp_path / "state"
    base = tmp_path / "D" / "sync-note-overflow"
    (base / V.VAULT_DIR).mkdir(parents=True)
    (state / V.KEY_DIR).mkdir(parents=True)
    c = base / V.VAULT_DIR / "n.hc"
    c.write_bytes(os.urandom(64) + b"data")
    kp = V.key_path(state, "n")
    if keyfile == "found":
        kp.write_bytes(b"Pk")
    k = _FakeKeyring()
    if keyring == "found":
        k.d[(V._svc("n"), V._KR_USER)] = json.dumps({"pw": "pw"})
    elif keyring == "corrupt":
        k.d[(V._svc("n"), V._KR_USER)] = "{bad"
    if keyring == "unknown":
        class Broken(_FakeKeyring):
            def get_password(self, svc, user):
                raise RuntimeError("down")
        k = Broken()
    monkeypatch.setattr(V, "_kr", (lambda: None) if keyring == "off" else (lambda: k))
    op = V.owner_path(c)
    if owner == "corrupt":
        op.write_text("{bad", encoding="utf-8")
    elif owner != "none":
        op.write_text(json.dumps({"machine": "M2" if owner == "other_pc" else "M1",
                                  "user": "S-2" if owner == "other_user" else "S-1"}), encoding="utf-8")
    old = _time.time() - 7200
    os.utime(c, (old, old))
    before = c.read_bytes()

    V.prune_orphans([base], state)

    moved = list((base / V.VAULT_DIR / V.QUARANTINE_DIR).glob("*.hc")) if (base / V.VAULT_DIR / V.QUARANTINE_DIR).exists() else []
    alive = c if c.exists() else (moved[0] if moved else None)
    assert alive is not None and alive.read_bytes() == before, "어떤 경우에도 컨테이너 내용은 지워지지 않음"
    should_quarantine = keyfile == "absent" and keyring == "absent" and owner == "mine"
    assert bool(moved) == should_quarantine
    if keyfile == "absent" and keyring == "found":
        assert kp.exists(), "키링으로 되살림"
    if keyring in ("unknown", "corrupt", "off") or owner in ("other_pc", "other_user", "none", "corrupt"):
        assert c.exists(), "모름이거나 남의 것이면 제자리"


def test_quarantine_is_reported_as_an_incident(tmp_path, monkeypatch, caplog):
    import logging

    from syncnote import incidents
    monkeypatch.setattr(V, "hide", lambda p: None)
    c = tmp_path / ".v" / "n.hc"
    c.parent.mkdir()
    c.write_bytes(b"x")
    V.owner_path(c).write_text("{}", encoding="utf-8")
    with caplog.at_level(logging.ERROR, logger="syncnote.vault"):
        dest = V.quarantine(c, "테스트")
    assert dest is not None and dest.exists() and not c.exists() and V.owner_path(dest).exists()
    codes = [incidents.classify(r)[0] for r in caplog.records if getattr(r, "incident", None)]
    assert codes == ["SYS.DISK.VAULT_QUARANTINED"]


@windows_only
def test_owner_file_can_be_rewritten_while_hidden(tmp_path):
    """실측: 이미 있는 숨김 파일은 그냥 쓰기로 열면 Permission denied."""
    c = tmp_path / "x.hc"
    c.write_bytes(os.urandom(80))
    V.write_owner(c)
    assert V.is_hidden(V.owner_path(c))
    V.write_owner(c)                                  # 두 번째(숨김 상태에서 다시 씀)
    assert V.probe_owner(c).found and V.is_hidden(V.owner_path(c))


# ---------------------------------------------------------------------------
#  2단계 정규화: 이름이 아니라 지문으로 — 이름 충돌·복사본 (2026-12-14)
# ---------------------------------------------------------------------------

def _mine(monkeypatch):
    monkeypatch.setattr(V, "_machine_id", lambda: "M1")
    monkeypatch.setattr(V, "_user_sid", lambda: "S-1")
    monkeypatch.setattr(V, "hide", lambda p: None)


def test_identity_uses_owner_and_fingerprint(tmp_path, monkeypatch, kr):
    _mine(monkeypatch)
    c = tmp_path / "n.hc"
    c.write_bytes(os.urandom(64) + b"x")
    assert V.identity(c) == (V.MINE, ""), "주인 기록·키링 없음(옛 것) → 열어 봄"
    V.write_owner(c)
    assert V.identity(c)[0] == V.MINE
    V.keyring_backup(V.Vault(c, tmp_path / "n.key"), "pw")
    assert V.identity(c)[0] == V.MINE, "키링 지문과 같음"
    other = tmp_path / "o" / "n.hc"                    # 같은 이름, 다른 내용(지문)
    other.parent.mkdir()
    other.write_bytes(os.urandom(64) + b"x")
    who, why = V.identity(other)
    assert who == V.LOOKALIKE
    V.owner_path(other).write_text(json.dumps({"machine": "M2", "user": "S-1"}), encoding="utf-8")
    who, why = V.identity(other)
    assert who == V.NOT_MINE


def test_pending_lists_every_copy_and_skips_lookalikes(tmp_path, monkeypatch, kr):
    _mine(monkeypatch)
    state = tmp_path / "state"
    b1, b2, b3 = (tmp_path / d / "sync-note-overflow" for d in ("D", "E", "F"))
    for b in (b1, b2, b3):
        (b / V.VAULT_DIR).mkdir(parents=True)
    body = os.urandom(64) + b"x"
    for b in (b1, b2):                                 # 같은 컨테이너의 복사본 두 개
        (b / V.VAULT_DIR / "n.hc").write_bytes(body)
    (b3 / V.VAULT_DIR / "n.hc").write_bytes(os.urandom(64) + b"x")   # 이름만 같은 남
    v = V.Vault(b1 / V.VAULT_DIR / "n.hc", V.key_path(state, "n"))
    V.keyring_backup(v, "pw")
    got = V.pending([b1, b2, b3], state)
    assert sorted(str(g.container.parent.parent.parent.name) for g in got) == ["D", "E"]
    assert V.siblings(got[0], got) == [got[1]]


def test_keyring_locate_rejects_a_different_container_at_the_recorded_path(tmp_path, kr):
    c = tmp_path / "n.hc"
    c.write_bytes(os.urandom(64) + b"x")
    V.keyring_backup(V.Vault(c, tmp_path / "n.key"), "pw")
    e = V.keyring_get("n")
    assert V.keyring_locate(e) == c
    c.write_bytes(os.urandom(64) + b"x")               # 같은 경로에 다른 컨테이너
    assert V.keyring_locate(e) is None


def test_sweep_keeps_the_secret_until_the_last_copy_is_verified(fake, monkeypatch, kr):
    """복사본 둘: 첫 번째를 지워도 암호 파일·키링은 남고, 마지막을 지울 때 함께 지움."""
    import shutil as _sh

    from syncnote import storage
    layout, over, _ = fake
    v = _segment_in_vault(layout, over)
    V.keyring_backup(v, "pw")
    over2 = over.parent.parent.parent / "E" / "sync-note-overflow" / "recordings"
    (over2.parent / V.VAULT_DIR).mkdir(parents=True)
    copy = over2.parent / V.VAULT_DIR / v.container.name
    _sh.copyfile(v.container, copy)
    storage.remember_root(layout.state, over2)
    (gone, kept), _ = _sweep(layout, monkeypatch, confirm_ok=True)
    assert (gone, kept) == (2, 0)
    assert not v.container.exists() and not copy.exists()
    assert not v.key_file.exists() and V.keyring_get(v.name) is None, "마지막에 함께 지움"


def test_destroy_can_keep_the_key_file_for_a_copy(tmp_path, kr):
    c = tmp_path / "n.hc"
    c.write_bytes(b"x")
    k = tmp_path / "n.key"
    k.write_bytes(b"P")
    V.keyring_backup(V.Vault(c, k), "pw")
    assert V.destroy(V.Vault(c, k), keep_key_file=True)
    assert k.exists() and V.keyring_get("n") is not None


# ---------------------------------------------------------------------------
#  3단계 정규화: 목록 항목 대신 자격 증명 나열, 모든 드라이브 직접 보기 (2026-12-14)
# ---------------------------------------------------------------------------

def test_keyring_names_enumerates_credentials_without_the_index(monkeypatch, kr):
    monkeypatch.setattr(V, "_kr_enumerable", lambda: True)
    monkeypatch.setattr(V, "_cred_targets", lambda prefix: [
        "sync-note-vault/a", "sync-note-vault/b", "sync-note-vault/_index", "vault@sync-note-vault/a"])
    assert V.keyring_names() == ["a", "b"], "사용자@서비스 사본·옛 목록 항목은 빼고"
    kr.d[(V._svc(V._KR_INDEX), V._KR_USER)] = json.dumps(["zzz"])
    V.keyring_backup(V.Vault(Path("x/c.hc"), Path("x/c.key")), "pw")
    assert (V._svc(V._KR_INDEX), V._KR_USER) not in kr.d, "나열할 수 있으면 옛 목록은 지움"


def test_keyring_names_falls_back_to_the_index_when_enumeration_fails(monkeypatch, kr):
    V.keyring_backup(V.Vault(Path("x/c.hc"), Path("x/c.key")), "pw")
    monkeypatch.setattr(V, "_kr_enumerable", lambda: True)
    monkeypatch.setattr(V, "_cred_targets", lambda prefix: None)
    assert V.keyring_names() == ["c"]


def test_bases_include_overflow_folders_found_on_any_drive(monkeypatch, tmp_path):
    from syncnote.paths import Layout
    lay = Layout(tmp_path / "data")
    found = tmp_path / "E" / "sync-note-overflow"
    monkeypatch.setattr(V, "scan_drives", lambda names: [found] if "sync-note-overflow" in names else [])
    assert found in V.bases(lay), "overflow_roots.json 에 없어도"


@windows_only
def test_scan_drives_finds_vault_folders(monkeypatch, tmp_path):
    from syncnote import storage
    (tmp_path / "sync-note-overflow" / V.VAULT_DIR).mkdir(parents=True)
    (tmp_path / "other" ).mkdir()
    monkeypatch.setattr(storage, "list_drives", lambda: [(tmp_path, 3)])
    assert V.scan_drives({"sync-note-overflow", "other"}) == [tmp_path / "sync-note-overflow"]


# ---------------------------------------------------------------------------
#  4단계 정규화: TRY_BOTH, 영구/일시 실패, 연속 실패 이슈, 사라진 것 유예 (2026-12-14)
# ---------------------------------------------------------------------------

@pytest.fixture
def mnt(monkeypatch, tmp_path, kr):
    """마운트 흉내: 맞는 암호면 코드 0 + 드라이브 뿌리 폴더 생김, 아니면 코드 1(실측과 같음)."""
    import types as _t
    good = {"pw": "good"}
    roots = tmp_path / "roots"
    monkeypatch.setattr(V, "free_letter", lambda: "Z")
    monkeypatch.setattr(V, "_mount_root", lambda letter: roots / letter)
    monkeypatch.setattr(V, "_note_mount", lambda v, letter: None)

    def run(cmd, **kw):
        if "/dismount" in cmd:
            return _t.SimpleNamespace(returncode=0, stdout="", stderr="")
        pw = cmd[cmd.index("/password") + 1]
        if pw == good["pw"]:
            (roots / "Z").mkdir(parents=True, exist_ok=True)
            return _t.SimpleNamespace(returncode=0, stdout="", stderr="")
        return _t.SimpleNamespace(returncode=1, stdout="", stderr="")

    c = tmp_path / "n.hc"
    c.write_bytes(os.urandom(64) + b"x")
    v = V.Vault(c, tmp_path / "state" / V.KEY_DIR / "n.key")
    tools = V.Tools(Path("vc.exe"), Path("fmt.exe"))
    return v, run, tools, good, kr


def test_try_both_opens_with_keyring_and_repairs_the_key_file(mnt):
    v, run, tools, good, kr = mnt
    V._restore_key_file(v.key_file, "stale-wrong")
    V.keyring_backup(v, "good")
    V.mount(v, tools=tools, run=run)
    assert v.letter == "Z" and v.password() == "good", "키링 쪽으로 열고 암호 파일을 고침"


def test_try_both_repairs_a_wrong_keyring_backup(mnt):
    v, run, tools, good, kr = mnt
    V._restore_key_file(v.key_file, "good")
    V.keyring_backup(v, "old-wrong")
    V.mount(v, tools=tools, run=run)
    assert V.keyring_get("n")["pw"] == "good", "열린 암호 파일 쪽으로 키링을 맞춤"


def test_all_passwords_rejected_is_permanent_only_if_the_file_is_there(mnt):
    v, run, tools, good, kr = mnt
    V._restore_key_file(v.key_file, "a")
    V.keyring_backup(v, "b")
    with pytest.raises(V.VaultRejected):
        V.mount(v, tools=tools, run=run)
    v.container.unlink()
    with pytest.raises(V.VaultUnavailable) as e:
        V.mount(v, tools=tools, run=run)
    assert not isinstance(e.value, V.VaultRejected), "파일이 없으면 영구 거부가 아님(코드 1 은 같음)"


def test_failures_are_counted_and_reported_once(tmp_path, caplog):
    import logging

    from syncnote import incidents
    with caplog.at_level(logging.ERROR, logger="syncnote.vault"):
        for _ in range(V.STUCK_AFTER + 3):
            V.note_failure(tmp_path, "n", "드라이브 준비 안 됨")
    codes = [incidents.classify(r)[0] for r in caplog.records if getattr(r, "incident", None)]
    assert codes == ["SYS.DISK.VAULT_STUCK"], "한 번만"
    V.note_success(tmp_path, "n")
    assert "n" not in V._rstate(tmp_path).get("fail", {})


def test_sweep_quarantines_rejected_and_counts_transient(fake, monkeypatch):
    layout, over, _ = fake
    v = _segment_in_vault(layout, over)
    q = []
    monkeypatch.setattr(V, "quarantine", lambda c, why: q.append(c) or c)
    monkeypatch.setattr(V, "mount", lambda v, **k: (_ for _ in ()).throw(V.VaultUnavailable("잠시")))
    _sweep(layout, monkeypatch)
    assert q == [] and V._rstate(layout.state)["fail"][v.name]["n"] == 1
    monkeypatch.setattr(V, "mount", lambda v, **k: (_ for _ in ()).throw(V.VaultRejected("거부")))
    _sweep(layout, monkeypatch)
    assert q == [v.container]


def test_gone_container_reported_then_forgotten_after_grace(tmp_path, kr, caplog):
    import logging

    from syncnote import incidents
    base = tmp_path / "D" / "sync-note-overflow"
    (base / V.VAULT_DIR).mkdir(parents=True)
    c = base / V.VAULT_DIR / "g.hc"
    c.write_bytes(os.urandom(64) + b"x")
    state = tmp_path / "state"
    v = V.Vault(c, V.key_path(state, "g"))
    V._restore_key_file(v.key_file, "pw")
    V.keyring_backup(v, "pw")
    assert V.reconcile_gone(state, [base]) == 0 and "g" not in V._rstate(state).get("gone", {})
    c.unlink()                                       # 드라이브는 그대로, 컨테이너만 사라짐
    with caplog.at_level(logging.WARNING, logger="syncnote.vault"):
        assert V.reconcile_gone(state, [base]) == 0
        V.reconcile_gone(state, [base])
    codes = [incidents.classify(r)[0] for r in caplog.records if getattr(r, "incident", None)]
    assert codes == ["SYS.DISK.VAULT_GONE"] and V.keyring_get("g") is not None, "바로 지우지 않음"
    assert V.reconcile_gone(state, [base], now=_now() + V.GONE_GRACE_S + 1) == 1
    assert V.keyring_get("g") is None and not v.key_file.exists()


def test_quarantined_container_is_not_gone(tmp_path, kr, monkeypatch):
    monkeypatch.setattr(V, "hide", lambda p: None)
    base = tmp_path / "D" / "sync-note-overflow"
    (base / V.VAULT_DIR).mkdir(parents=True)
    c = base / V.VAULT_DIR / "q.hc"
    c.write_bytes(os.urandom(64) + b"x")
    V.keyring_backup(V.Vault(c, tmp_path / "q.key"), "pw")
    V.quarantine(c, "테스트")
    state = tmp_path / "state"
    V.reconcile_gone(state, [base], now=_now() + V.GONE_GRACE_S * 2)
    assert V.keyring_get("q") is not None, "격리된 것의 키링 백업은 지키기(사람이 열어 볼 수 있게)"


def _now():
    import time as _time
    return _time.time()


# ---------------------------------------------------------------------------
#  5단계 정규화: 읽기만 하는 정리 보고서(doctor·--report) (2026-12-14)
# ---------------------------------------------------------------------------

def test_report_classifies_without_side_effects(tmp_path, monkeypatch, kr):
    import time as _time
    from types import SimpleNamespace
    _mine(monkeypatch)
    state = tmp_path / "state"
    base = tmp_path / "D" / "sync-note-overflow"
    vdir = base / V.VAULT_DIR
    vdir.mkdir(parents=True)
    (state / V.KEY_DIR).mkdir(parents=True)

    def mk(name, *, key=False, keyring=False, owner="mine"):
        c = vdir / f"{name}.hc"
        c.write_bytes(os.urandom(64) + b"x")
        if owner == "mine":
            V.write_owner(c)
        elif owner == "other":
            V.owner_path(c).write_text(json.dumps({"machine": "M2", "user": "S-1"}), encoding="utf-8")
        if key:
            V._restore_key_file(V.key_path(state, name), "pw")
        if keyring:
            V.keyring_backup(V.Vault(c, V.key_path(state, name)), "pw")
        return c

    mk("ok", key=True, keyring=True)
    mk("rest", keyring=True)
    mk("lost")
    mk("other", owner="other")
    snapshot = sorted(p.name for p in tmp_path.rglob("*"))
    monkeypatch.setattr(V, "bases", lambda layout: [base])
    r = V.report(SimpleNamespace(state=state))
    verdicts = {row["name"]: row["verdict"] for row in r["rows"]}
    assert verdicts == {"ok": "ok", "rest": "restorable", "lost": "unopenable", "other": "not_mine"}
    assert sorted(p.name for p in tmp_path.rglob("*")) == snapshot, "보고서는 아무것도 바꾸지 않음"
    line = V.status_line(SimpleNamespace(state=state))
    assert "정상 1" in line and "되살릴 것 1" in line and "격리 대상" in line and "남의 것 1" in line
    _time.sleep(0)


def test_report_marks_unreadable_drive_unknown(tmp_path, monkeypatch):
    from types import SimpleNamespace
    gone_drive = Path("Q:/sync-note-overflow") if os.name == "nt" else None
    if gone_drive is None:
        pytest.skip("드라이브 글자는 Windows")
    monkeypatch.setattr(V, "bases", lambda layout: [gone_drive])
    r = V.report(SimpleNamespace(state=tmp_path))
    assert r["rows"][0]["verdict"] == V.UNKNOWN



def test_unreadable_fingerprint_is_unknown_not_lookalike(tmp_path, monkeypatch, kr):
    """실측: 마운트 중이면 VeraCrypt 가 파일을 잠가 지문을 못 읽음 — '이름만 같음'으로 보면 안 됨."""
    _mine(monkeypatch)
    c = tmp_path / "n.hc"
    c.write_bytes(os.urandom(64) + b"x")
    V.write_owner(c)
    V.keyring_backup(V.Vault(c, tmp_path / "n.key"), "pw")

    def locked(_c):
        raise PermissionError(13, "locked by VeraCrypt")

    monkeypatch.setattr(V, "fingerprint", locked)
    assert V.identity(c)[0] == V.UNKNOWN


# ---------------------------------------------------------------------------
#  백업 헤더 + 격리된 것 살리기 (2026-12-14)
# ---------------------------------------------------------------------------

def test_mount_falls_back_to_the_backup_header(mnt, monkeypatch, caplog):
    """실측: 주 헤더가 깨지면 보통은 코드 1, /m bk 로는 내용 그대로 열림."""
    import logging
    import types as _t

    from syncnote import incidents
    v, run, tools, good, kr = mnt
    V._restore_key_file(v.key_file, "good")

    def run_bk(cmd, **kw):
        if "/m" in cmd and cmd[cmd.index("/m") + 1] == "bk":
            return run(cmd, **kw)
        return _t.SimpleNamespace(returncode=1, stdout="", stderr="")

    with caplog.at_level(logging.WARNING, logger="syncnote.vault"):
        V.mount(v, tools=tools, run=run_bk)
    assert v.letter == "Z"
    codes = [incidents.classify(r)[0] for r in caplog.records if getattr(r, "incident", None)]
    assert codes == ["SYS.DISK.VAULT_BACKUP_HEADER"]


def test_mount_cmd_backup_header_flag():
    t = V.Tools(Path("vc.exe"), Path("fmt.exe"))
    c = V.mount_cmd(t, Path("x.hc"), "pw", "Z", backup_header=True)
    assert c[c.index("/m") + 1] == "bk" and c.index("/m") < c.index("/quit")
    assert "/m" not in V.mount_cmd(t, Path("x.hc"), "pw", "Z")


def test_orig_name_strips_the_quarantine_timestamp():
    assert V._orig_name(Path("a/20261214_090000_1.20261214014426.hc")) == "20261214_090000_1"
    assert V._orig_name(Path("a/vtest_lonec.20261214014426.hc")) == "vtest_lonec"
    assert V._orig_name(Path("a/plain.hc")) == "plain"


def test_rescue_reports_then_restores_with_a_typed_password(mnt, monkeypatch, tmp_path):
    from types import SimpleNamespace
    v, run, tools, good, kr = mnt
    _mine(monkeypatch)
    state = v.key_file.parent.parent
    base = tmp_path / "D" / "sync-note-overflow"
    q = base / V.VAULT_DIR / V.QUARANTINE_DIR / "n.20261214014426.hc"
    q.parent.mkdir(parents=True)
    q.write_bytes(os.urandom(64) + b"x")
    monkeypatch.setattr(V, "bases", lambda layout: [base])
    lay = SimpleNamespace(state=state)
    rows = V.rescue(lay, tools=tools, run=run)
    assert rows[0]["result"] == "no_password" and q.exists()
    rows = V.rescue(lay, tools=tools, run=run, typed=["nope"])
    assert rows[0]["result"] == "rejected"
    rows = V.rescue(lay, tools=tools, run=run, typed=["good"])
    assert rows[0]["result"] == "opened" and q.exists(), "보고만 — 옮기지 않음"
    rows = V.rescue(lay, apply=True, tools=tools, run=run, typed=["good"])
    dest = base / V.VAULT_DIR / "n.hc"
    assert rows[0]["result"] == "restored" and dest.exists() and not q.exists()
    assert V.key_path(state, "n").exists() and V.keyring_get("n")["pw"] == "good"
    assert V.owner_path(dest).exists()


def test_rescue_uses_a_keyring_entry_with_the_same_fingerprint(mnt, monkeypatch, tmp_path):
    from types import SimpleNamespace
    v, run, tools, good, kr = mnt
    base = tmp_path / "D" / "sync-note-overflow"
    q = base / V.VAULT_DIR / V.QUARANTINE_DIR / "renamed.20261214014426.hc"
    q.parent.mkdir(parents=True)
    q.write_bytes(v.container.read_bytes())            # 같은 지문, 다른 이름
    V.keyring_backup(v, "good")
    monkeypatch.setattr(V, "bases", lambda layout: [base])
    rows = V.rescue(SimpleNamespace(state=v.key_file.parent.parent), tools=tools, run=run)
    assert rows[0]["result"] == "opened" and rows[0]["via"] == "keyring"


def test_rescue_never_overwrites_an_existing_container(mnt, monkeypatch, tmp_path):
    from types import SimpleNamespace
    v, run, tools, good, kr = mnt
    base = tmp_path / "D" / "sync-note-overflow"
    q = base / V.VAULT_DIR / V.QUARANTINE_DIR / "n.20261214014426.hc"
    q.parent.mkdir(parents=True)
    q.write_bytes(os.urandom(64) + b"x")
    (base / V.VAULT_DIR / "n.hc").write_bytes(b"other")
    monkeypatch.setattr(V, "bases", lambda layout: [base])
    rows = V.rescue(SimpleNamespace(state=v.key_file.parent.parent), apply=True, tools=tools, run=run,
                    typed=["good"])
    assert rows[0]["result"] == "conflict" and q.exists() and (base / V.VAULT_DIR / "n.hc").read_bytes() == b"other"


# ---------------------------------------------------------------------------
#  정규화 C: 쓰는 순서 — 암호 파일·키링이 포맷보다 먼저 (2026-12-14)
# ---------------------------------------------------------------------------

def test_create_backs_up_before_formatting_and_finalizes_after(tmp_path, monkeypatch, kr):
    import types as _t
    monkeypatch.setattr(V, "hide", lambda p: None)
    monkeypatch.setattr(V, "filesystem_of", lambda p: "NTFS")
    monkeypatch.setattr(V, "owner_only", lambda p: True)
    seen = {}

    def run(cmd, **kw):
        c = Path(cmd[cmd.index("/create") + 1])
        seen["keyfile"] = V.key_path(tmp_path / "state", "n").exists()
        seen["keyring"] = (V.keyring_get("n") or {}).get("state")
        c.write_bytes(os.urandom(64) + b"x")
        return _t.SimpleNamespace(returncode=0, stdout="", stderr="")

    v = V.create(tmp_path / "D" / "sync-note-overflow", tmp_path / "state", "n",
                 tools=V.Tools(Path("vc.exe"), Path("fmt.exe")), run=run)
    assert seen == {"keyfile": True, "keyring": "creating"}, "포맷 전에 이미 두 곳에"
    e = V.keyring_get("n")
    assert e["state"] == "ok" and e["fp"] == V.fingerprint(v.container)


def test_failed_create_forgets_the_creating_backup(tmp_path, monkeypatch, kr):
    import types as _t
    monkeypatch.setattr(V, "hide", lambda p: None)
    monkeypatch.setattr(V, "filesystem_of", lambda p: "NTFS")
    with pytest.raises(V.VaultUnavailable):
        V.create(tmp_path / "D" / "sync-note-overflow", tmp_path / "state", "n",
                 tools=V.Tools(Path("vc.exe"), Path("fmt.exe")),
                 run=lambda *a, **k: _t.SimpleNamespace(returncode=1, stdout="", stderr=""))
    assert V.keyring_get("n") is None and not V.key_path(tmp_path / "state", "n").exists()


def test_interrupted_create_is_cleaned_without_grace(tmp_path, kr):
    """포맷 도중 전원이 나가 컨테이너가 안 생긴 것: 담긴 것이 없으니 30일 기다리지 않음."""
    base = tmp_path / "D" / "sync-note-overflow"
    (base / V.VAULT_DIR).mkdir(parents=True)
    state = tmp_path / "state"
    kp = V.key_path(state, "n")
    V._restore_key_file(kp, "pw") if os.name == "nt" else None
    V.keyring_backup(V.Vault(base / V.VAULT_DIR / "n.hc", kp), "pw", state="creating")
    assert V.reconcile_gone(state, [base]) == 1
    assert V.keyring_get("n") is None and not kp.exists()


def test_secrets_are_never_written_non_durably():
    src = (Path(__file__).resolve().parents[1] / "src" / "syncnote" / "vault.py").read_text(encoding="utf-8")
    assert "kp.write_bytes(" not in src and "key_file.write_bytes(" not in src


def test_backfill_finalizes_a_creating_entry_when_the_container_exists(tmp_path, monkeypatch, kr):
    """실측: 포맷 도중 부모가 죽어도 VeraCrypt Format 이 컨테이너를 끝까지 만듦 → 'creating' 을 마무리."""
    _mine(monkeypatch)
    monkeypatch.setattr(V, "protect", lambda b: b"P" + b)
    monkeypatch.setattr(V, "unprotect", lambda b: b[1:])
    base = tmp_path / "D" / "sync-note-overflow"
    (base / V.VAULT_DIR).mkdir(parents=True)
    c = base / V.VAULT_DIR / "n.hc"
    c.write_bytes(os.urandom(64) + b"x")
    state = tmp_path / "state"
    kp = V.key_path(state, "n")
    V._restore_key_file(kp, "pw")
    V.keyring_backup(V.Vault(c, kp), "pw", state="creating")
    V.pending([base], state)
    e = V.keyring_get("n")
    assert e["state"] == "ok" and e["fp"] == V.fingerprint(c) and V.owner_path(c).exists()


# ---------------------------------------------------------------------------
#  정규화 B: 하나의 복구 사다리 + 격리된 것 자동 재시도(간격) (2026-12-14)
# ---------------------------------------------------------------------------

def test_password_sources_ladder_order_and_dedup(tmp_path, monkeypatch, kr):
    monkeypatch.setattr(V, "protect", lambda b: b"P" + b)
    monkeypatch.setattr(V, "unprotect", lambda b: b[1:])
    c = tmp_path / "n.hc"
    c.write_bytes(os.urandom(64) + b"x")
    kp = tmp_path / "n.key"
    V._restore_key_file(kp, "file-pw")
    V.keyring_backup(V.Vault(c, kp), "file-pw")                   # 같은 암호 — 한 번만
    other = tmp_path / "other.hc"
    other.write_bytes(c.read_bytes())                              # 지문 같은 다른 이름
    V.keyring_backup(V.Vault(other, tmp_path / "o.key"), "fp-pw")
    monkeypatch.setattr(V, "_EXTERNAL_SOURCES", [lambda name, cont: ["ext-pw", "file-pw"]])
    got = V.password_sources("n", c, kp, typed=["typed-pw"])
    assert got == [("file", "file-pw"), ("keyring", "fp-pw"), ("external", "ext-pw"), ("typed", "typed-pw")]


def test_external_source_failure_does_not_break_the_ladder(tmp_path, monkeypatch, kr):
    c = tmp_path / "n.hc"
    c.write_bytes(os.urandom(64) + b"x")

    def broken(name, cont):
        raise RuntimeError("네트워크")

    monkeypatch.setattr(V, "_EXTERNAL_SOURCES", [broken])
    assert V.password_sources("n", c, tmp_path / "none.key", typed=["t"]) == [("typed", "t")]


def test_auto_rescue_restores_with_automatic_sources_and_backs_off(mnt, monkeypatch, tmp_path):
    from types import SimpleNamespace
    v, run, tools, good, kr = mnt
    _mine(monkeypatch)
    state = v.key_file.parent.parent
    base = tmp_path / "D" / "sync-note-overflow"
    q = base / V.VAULT_DIR / V.QUARANTINE_DIR / "n.20261214014426.hc"
    q.parent.mkdir(parents=True)
    q.write_bytes(os.urandom(64) + b"x")
    monkeypatch.setattr(V, "bases", lambda layout: [base])
    lay = SimpleNamespace(state=state)
    t0 = 1_000_000.0
    assert V.auto_rescue(lay, now=t0, tools=tools, run=run) == 0       # 아직 출처 없음
    sched = V._rstate(state)["rescue"][os.path.normcase(str(q))]
    assert sched["tries"] == 1 and sched["next"] == t0 + 3600
    V.keyring_backup(V.Vault(q, V.key_path(state, "n")), "good")      # 출처가 나중에 생김(예: 키링 복구)
    assert V.auto_rescue(lay, now=t0 + 60, tools=tools, run=run) == 0, "간격 전에는 다시 안 함"
    assert V.auto_rescue(lay, now=t0 + 3601, tools=tools, run=run) == 1
    assert (base / V.VAULT_DIR / "n.hc").exists() and not q.exists()
    assert V._rstate(state)["rescue"] == {}


def test_auto_rescue_never_uses_typed_passwords(mnt, monkeypatch, tmp_path):
    from types import SimpleNamespace
    v, run, tools, good, kr = mnt
    base = tmp_path / "D" / "sync-note-overflow"
    q = base / V.VAULT_DIR / V.QUARANTINE_DIR / "n.20261214014426.hc"
    q.parent.mkdir(parents=True)
    q.write_bytes(os.urandom(64) + b"x")
    monkeypatch.setattr(V, "bases", lambda layout: [base])
    seen = {}
    real = V.rescue
    monkeypatch.setattr(V, "rescue", lambda *a, **k: seen.update(k) or real(*a, **k))
    V.auto_rescue(SimpleNamespace(state=v.key_file.parent.parent), now=1.0, tools=tools, run=run)
    assert not seen.get("typed") and seen.get("apply") is True


# ---------------------------------------------------------------------------
#  정규화 A1: 올라간 녹화의 앞부분에서 컨테이너 암호 (2026-12-14)
# ---------------------------------------------------------------------------

def _mounted_vault_with_owner(tmp_path, monkeypatch, kr):
    _mine(monkeypatch)
    state = tmp_path / "state"
    c = tmp_path / "D" / "sync-note-overflow" / V.VAULT_DIR / "n.hc"
    c.parent.mkdir(parents=True)
    c.write_bytes(os.urandom(64) + b"x")
    V.write_owner(c)
    v = V.Vault(c, V.key_path(state, "n"))
    V.keyring_backup(v, "pw")
    (state / V.KEY_DIR).mkdir(parents=True, exist_ok=True)
    V._mounts_path(state / V.KEY_DIR).write_text(json.dumps({"n": {"letter": "Z", "pid": 1}}), encoding="utf-8")
    return state, c


def test_note_escrow_records_the_uploaded_location_on_the_drive_and_keyring(tmp_path, monkeypatch, kr):
    state, c = _mounted_vault_with_owner(tmp_path, monkeypatch, kr)
    for i in range(5):
        assert V.note_escrow(state, Path(f"Z:/recordings/a{i}.mkv"),
                             {"repo": "o/r", "tag": "t", "asset": f"PC_a{i}.mkv"})
    assert not V.note_escrow(state, Path("Y:/other.mkv"), {"repo": "o/r", "tag": "t", "asset": "x"}), "다른 드라이브"
    ptrs = V.escrow_pointers("n", c)
    assert [p["asset"] for p in ptrs] == ["PC_a4.mkv", "PC_a3.mkv", "PC_a2.mkv"], "최근 3개(주인 기록 먼저)"
    assert V.probe_owner(c).value["escrow"][0]["asset"] == "PC_a4.mkv", "USB 의 주인 기록에도(이 PC 를 잃어도)"


def test_password_from_tracks_json_head():
    data = json.dumps({"extra_tags": {"syncnote_vault_password": "pw-json"}}).encode()
    assert V.password_from_head(data) == "pw-json"
    assert V.password_from_head(b"{not json") == ""


def test_password_from_real_mkv_head(tmp_path):
    """실측: 태그는 mkv 맨 앞(467바이트 위치) — 앞 64KB 만으로 ffprobe 가 읽음."""
    import shutil as _sh
    import subprocess as _sp
    ff, fp = _sh.which("ffmpeg"), _sh.which("ffprobe")
    if not ff or not fp:
        pytest.skip("ffmpeg 없음")
    m = tmp_path / "t.mkv"
    _sp.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=60", "-c:a", "libopus",
             "-metadata", "syncnote_vault_password=pw-mkv", str(m)], check=True)
    head = m.read_bytes()[:V.ESCROW_HEAD_BYTES]
    assert len(head) < m.stat().st_size
    assert V.password_from_head(head, ffprobe=fp) == "pw-mkv"


def test_github_source_reads_only_the_head_of_big_assets(tmp_path, monkeypatch, kr):
    from syncnote import cli, release
    state, c = _mounted_vault_with_owner(tmp_path, monkeypatch, kr)
    V.note_escrow(state, Path("Z:/r/a.mkv"), {"repo": "o/r", "tag": "t", "asset": "PC_a.mkv"})
    calls = []

    class FakeUp:
        def __init__(self, owner, repo, **k):
            calls.append(("init", owner, repo))

        def find_asset(self, tag, name):
            return {"id": 1, "name": name, "size": 900_000_000}

        def download_asset(self, a):
            raise AssertionError("큰 파일 전체를 받으면 안 됨")

        def download_asset_range(self, a, start, end):
            calls.append(("range", start, end))
            return b"MKVHEAD"

    monkeypatch.setattr(release, "ReleaseUploader", FakeUp)
    monkeypatch.setattr(V, "password_from_head", lambda data, ffprobe=None: "pw-gh" if data == b"MKVHEAD" else "")
    got = cli.github_password_source(_Cfg())("n", c)
    assert got == ["pw-gh"] and ("range", 0, V.ESCROW_HEAD_BYTES - 1) in calls and ("init", "o", "r") in calls


def test_mount_via_external_source_repairs_file_and_keyring(mnt, monkeypatch):
    v, run, tools, good, kr = mnt
    monkeypatch.setattr(V, "_EXTERNAL_SOURCES", [lambda name, cont: ["good"]])
    V.mount(v, tools=tools, run=run)                   # 암호 파일·키링 모두 없음 → 외부 출처로
    assert v.letter == "Z" and v.password() == "good" and V.keyring_get("n")["pw"] == "good"


def test_github_source_grows_the_head_only_when_needed(tmp_path, monkeypatch, kr):
    from syncnote import cli, release
    state, c = _mounted_vault_with_owner(tmp_path, monkeypatch, kr)
    V.note_escrow(state, Path("Z:/r/a.mkv"), {"repo": "o/r", "tag": "t", "asset": "PC_a.mkv"})
    ranges = []

    class FakeUp:
        def __init__(self, *a, **k):
            pass

        def find_asset(self, tag, name):
            return {"id": 1, "name": name, "size": 50_000_000}

        def download_asset_range(self, a, start, end):
            ranges.append(end + 1)
            return b"BIG" if end + 1 >= 1024 * 1024 else b"SMALL"

    monkeypatch.setattr(release, "ReleaseUploader", FakeUp)
    monkeypatch.setattr(V, "password_from_head", lambda data, ffprobe=None: "pw" if data == b"BIG" else "")
    assert cli.github_password_source(_Cfg())("n", c) == ["pw"]
    assert ranges == [64 * 1024, 1024 * 1024], "64KB 로 안 되면 1MB, 거기서 멈춤"


def test_ladder_is_lazy_network_source_not_called_when_key_file_works(mnt, monkeypatch):
    v, run, tools, good, kr = mnt
    V._restore_key_file(v.key_file, "good")
    called = []
    monkeypatch.setattr(V, "_EXTERNAL_SOURCES", [lambda name, cont: called.append(1) or ["x"]])
    V.mount(v, tools=tools, run=run)
    assert called == [], "앞 단계로 열리면 네트워크 출처는 부르지 않음"


def test_prune_restores_from_external_source_instead_of_quarantining(tmp_path, monkeypatch, kr):
    import time as _time
    _mine(monkeypatch)
    monkeypatch.setattr(V, "protect", lambda b: b"P" + b)
    base = tmp_path / "D" / "sync-note-overflow"
    (base / V.VAULT_DIR).mkdir(parents=True)
    c = base / V.VAULT_DIR / "n.hc"
    c.write_bytes(os.urandom(64) + b"x")
    V.write_owner(c)
    os.utime(c, (_time.time() - 7200,) * 2)
    state = tmp_path / "state"
    (state / V.KEY_DIR).mkdir(parents=True)
    monkeypatch.setattr(V, "_EXTERNAL_SOURCES", [lambda name, cont: ["ext-pw"]])
    assert V.prune_orphans([base], state) == 1
    assert c.exists() and V.key_path(state, "n").exists() and V.keyring_get("n")["pw"] == "ext-pw"
    assert not (base / V.VAULT_DIR / V.QUARANTINE_DIR).exists(), "격리하지 않음"


# ---------------------------------------------------------------------------
#  멈춤 → 스크린샷 → 이슈 → 창 닫기 (사용자 결정 2026-12-15) + 보이지 않는 데스크톱
# ---------------------------------------------------------------------------

def _stuck_dir(tmp_path, n=2):
    d = tmp_path / "stuck"
    d.mkdir()
    (d / "windows.txt").write_text("reason: a window with nothing safe to press stayed 60 s\nwindow 1: 'VeraCrypt Setup'", encoding="utf-8")
    for i in range(1, n + 1):
        (d / f"window{i}.png").write_bytes(b"\x89PNG fake")
    return d


class _UpOk:
    def __init__(self):
        self.calls = []

    def upload(self, path, tag, prefix=""):
        self.calls.append((Path(path).name, tag, prefix))
        return {"assets": [{"browser_download_url": f"https://github.com/o/r/releases/download/{tag}/{prefix}{Path(path).name}"}]}


def test_report_stuck_uploads_screenshots_and_opens_an_incident(tmp_path, caplog):
    import logging

    from syncnote import incidents
    d = _stuck_dir(tmp_path)
    up = _UpOk()
    with caplog.at_level(logging.ERROR, logger="syncnote.vault"):
        msg = V.report_stuck_install(d, uploader=up, cfg=_Cfg())
    assert [c[1] for c in up.calls] == [V.DIAG_TAG] * 2 and all(c[2].startswith("PC-1_vcstuck_") for c in up.calls)
    assert msg.count("![설치 창") == 2 and "nothing safe to press" in msg
    codes = [incidents.classify(r)[0] for r in caplog.records if getattr(r, "incident", None)]
    assert codes == ["SYS.DISK.VAULT_INSTALL_STUCK"]
    assert not d.exists(), "올렸으면 PC 의 사본은 지움"
    assert incidents.redact(msg).count("releases/download") == 2, "가리기가 링크를 망가뜨리지 않음"


def test_report_stuck_still_reports_when_upload_fails(tmp_path, caplog):
    import logging

    class UpFail:
        def upload(self, *a, **k):
            raise RuntimeError("GitHub 401")

    d = _stuck_dir(tmp_path)
    with caplog.at_level(logging.ERROR, logger="syncnote.vault"):
        msg = V.report_stuck_install(d, uploader=UpFail(), cfg=_Cfg())
    assert "스크린샷 올리기 실패" in msg and "GitHub 401" in msg and str(d) in msg
    assert d.exists(), "못 올렸으면 PC 에 남김"
    assert any(getattr(r, "incident", None) == "SYS.DISK.VAULT_INSTALL_STUCK" for r in caplog.records)


def test_run_wizard_reports_on_exit_code_5_and_passes_hidden_desktop(monkeypatch, tmp_path):
    import types as _t
    seen = {}
    monkeypatch.setenv("SYNCNOTE_WIZARD_HIDDEN_DESKTOP", "1")
    monkeypatch.setattr(V.subprocess, "run",
                        lambda cmd, **kw: seen.update(cmd=cmd, timeout=kw.get("timeout")) or _t.SimpleNamespace(returncode=5, stdout="", stderr=""))
    reported = []
    monkeypatch.setattr(V, "report_stuck_install", lambda d: reported.append(Path(d)))
    V._run_wizard(Path("x.msi"), 300)
    cmd = seen["cmd"]
    assert "-HiddenDesktop" in cmd and "-StuckDir" in cmd and "-HardCapSec" in cmd
    assert seen["timeout"] > V.WIZARD_HARD_CAP_S, "드라이버의 상한보다 오래 기다려야 종료 코드 5 를 받음"
    assert reported and reported[0] == Path(cmd[cmd.index("-StuckDir") + 1])


def test_wizard_script_stuck_and_hidden_desktop_contract():
    ps = V.wizard_script().read_text(encoding="utf-8")
    code = chr(10).join(ln for ln in ps.splitlines() if not ln.lstrip().startswith("#"))
    for needed in ("Save-Stuck", "PrintWindow", "windows.txt", "exit 5", "UnknownStuckSec",
                   "Run-OnHiddenDesktop", "CreateDesktop", "lpDesktop", "[uint32]::MaxValue", ".child.txt"):
        assert needed in ps, f"빠지면 안 되는 부분: {needed}"
    assert "0xFFFFFFFF)" not in code, "PowerShell 에서 0xFFFFFFFF 는 Int32 -1 — uint 인자에 넣으면 예외(실측)"
    assert "ended a setup left on the hidden desktop" in ps, "보이지 않는 데스크톱에 남은 설치는 끝냄"
    assert "$w -lt 100 -or $hgt -lt 50" in ps, "작은 도움 창은 찍지 않음(설치 창만)"
