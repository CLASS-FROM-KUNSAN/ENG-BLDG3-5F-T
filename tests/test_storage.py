"""C: 가 모자랄 때 — 비상 공간과 다른 드라이브로 넘기기(storage.py).

실기 GYM-2F 12-01~12-09: 디스크가 가득 차 합치기가 수십 번 실패하고, 세그먼트가 몇 초에
끊기고, 소리 트랙이 빠진 채 올라갔다. 녹화는 남은 공간을 한 번도 보지 않았다.
사용자 결정: 비상 5GB · 10GB 아래면 다른 드라이브 · USB 같은 이동식도.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from syncnote import storage as S

GB = S.GB
FIXED, REMOVABLE = S.DRIVE_FIXED, S.DRIVE_REMOVABLE


def _free(table: dict[str, int]):
    """드라이브 글자 -> 남은 바이트. 리눅스 CI 에서도 같게 PureWindowsPath 로 읽습니다."""
    from pathlib import PureWindowsPath

    def f(p):
        return table.get(PureWindowsPath(str(p)).drive.upper() + "\\")
    return f


SET = S.Settings(reserve_bytes=5 * GB, overflow_below=10 * GB, removable=True)
C = Path("C:/data/recordings")


def test_enough_space_stays_on_the_recording_drive():
    assert S.pick_root(C, SET, drives=[(Path("D:/"), FIXED)], free=_free({"C:\\": 50 * GB})) == C


def test_low_space_moves_to_a_fixed_drive_first():
    free = _free({"C:\\": 3 * GB, "D:\\": 20 * GB, "E:\\": 900 * GB})
    drives = [(Path("C:/"), FIXED), (Path("E:/"), REMOVABLE), (Path("D:/"), FIXED)]
    assert S.pick_root(C, SET, drives=drives, free=free) == Path("D:/sync-note-overflow/recordings"), \
        "이동식이 더 넉넉해도 붙박이 먼저"


def test_removable_is_used_when_no_fixed_drive_fits():
    free = _free({"C:\\": 3 * GB, "D:\\": 5 * GB, "E:\\": 64 * GB})
    drives = [(Path("D:/"), FIXED), (Path("E:/"), REMOVABLE)]
    assert S.pick_root(C, SET, drives=drives, free=free) == Path("E:/sync-note-overflow/recordings")
    no_usb = S.Settings(overflow_below=10 * GB, removable=False)
    assert S.pick_root(C, no_usb, drives=drives, free=free) == Path("D:/sync-note-overflow/recordings"), \
        "이동식을 끄면 기준 미달이어도 1GB 넘게 더 넉넉한 붙박이로"


def test_nothing_better_stays_put():
    free = _free({"C:\\": 3 * GB, "D:\\": 3 * GB + 100})
    assert S.pick_root(C, SET, drives=[(Path("D:/"), FIXED)], free=free) == C
    assert S.pick_root(C, SET, drives=[], free=free) == C


def test_unknown_free_space_keeps_the_old_behaviour():
    assert S.pick_root(C, SET, drives=[(Path("D:/"), FIXED)], free=lambda p: None) == C


def test_switched_off_never_moves():
    off = S.Settings(overflow_below=0)
    assert S.pick_root(C, off, drives=[(Path("D:/"), FIXED)], free=_free({"C:\\": 0, "D:\\": 99 * GB})) == C


def test_unplugged_drive_is_skipped_but_remembered(tmp_path):
    S.remember_root(tmp_path, tmp_path / "gone" / "recordings")
    assert S.known_roots(tmp_path) == []
    assert S.known_roots(tmp_path, existing_only=False) == [tmp_path / "gone" / "recordings"]


# ---------------------------------------------------------------------------
#  비상 공간
# ---------------------------------------------------------------------------

def test_reserve_is_taken_only_when_it_will_not_trigger_overflow(tmp_path):
    small = S.Settings(reserve_bytes=1024 * 1024, overflow_below=10 * GB)
    assert S.ensure_reserve(tmp_path, small, free=lambda p: 10 * GB) is False, \
        "잡으면 기준 아래로 떨어지므로 잡지 않음"
    assert S.ensure_reserve(tmp_path, small, free=lambda p: 11 * GB) is True
    assert S.reserve_path(tmp_path).stat().st_size == 1024 * 1024
    off = S.Settings(reserve_bytes=0)
    assert S.ensure_reserve(tmp_path, off) is False and not S.reserve_path(tmp_path).exists()


def test_reserve_is_released_at_danger_level_and_becomes_a_github_issue(tmp_path, caplog):
    from syncnote import incidents

    S.reserve_path(tmp_path).write_bytes(b"\0" * 1000)
    assert S.release_reserve_if_low(tmp_path, free=lambda p: 5 * GB) is False
    with caplog.at_level(logging.ERROR, logger="syncnote.storage"):
        assert S.release_reserve_if_low(tmp_path, free=lambda p: 200 * 1024 * 1024) is True
    assert not S.reserve_path(tmp_path).exists()
    rec = next(r for r in caplog.records if getattr(r, "incident", None))
    assert incidents.classify(rec)[0] == "SYS.DISK.RESERVE_USED"


def test_reserve_is_not_released_for_work_on_another_drive(tmp_path, monkeypatch):
    S.reserve_path(tmp_path).write_bytes(b"\0" * 10)
    # 비상 공간은 C:, 지금 일은 D: — 리눅스 CI 에서도 같게 드라이브 판정을 고정합니다.
    monkeypatch.setattr(S, "_anchor", lambda p: "D:" if str(p).startswith("D:") else "C:")
    assert S.release_reserve_if_low(tmp_path, Path("D:/x"), free=lambda p: 0) is False
    assert S.reserve_path(tmp_path).exists()


def test_reserve_is_released_when_the_merge_needs_more_than_is_free(tmp_path):
    S.reserve_path(tmp_path).write_bytes(b"\0" * 10)
    assert S.release_reserve_if_low(tmp_path, need=3 * GB, free=lambda p: 2 * GB) is True


# ---------------------------------------------------------------------------
#  실제 기기
# ---------------------------------------------------------------------------

@pytest.mark.skipif(os.name != "nt", reason="드라이브 목록은 Windows 에서만")
def test_real_drive_listing_finds_the_system_drive():
    drives = S.list_drives()
    sysdrive = (os.environ.get("SYSTEMDRIVE", "C:") + "\\").upper()
    assert any(str(d).upper() == sysdrive and k == FIXED for d, k in drives)


def test_real_free_space_reads(tmp_path):
    assert (S.free_bytes(tmp_path) or 0) > 0
    assert (S.free_bytes(tmp_path / "not" / "yet") or 0) > 0, "아직 없는 폴더는 상위로 잼"


def test_config_defaults_match_the_user_decisions():
    from syncnote import config as C

    d = C.DEFAULTS["recording"]["storage"]
    assert (d["reserve_gb"], d["overflow_below_gb"], d["overflow_removable"]) == (5, 10, True)


def test_guard_watches_recordings_on_the_overflow_drive(tmp_path):
    """다른 드라이브에 쓴 녹화도 지킴이가 '확인됨' 까지."""
    from syncnote.recorder import guard as G

    main = tmp_path / "C" / "recordings"
    over = tmp_path / "D" / "sync-note-overflow" / "recordings"
    a = main / "2026-12-09" / "운동과건강" / "20261209_090000_part001.mkv"
    b = over / "2026-12-09" / "운동과건강" / "20261209_093000_part002.mkv"
    for f in (a, b):
        f.parent.mkdir(parents=True)
        f.write_bytes(b"x")
    sent = []
    hooks = G.Hooks(busy=lambda: None, recover=lambda: None, verify=lambda p: None,
                    rebuild=lambda p, s=True: "x", digest=lambda p: str(p),
                    record=lambda d: None,
                    upload=lambda p: sent.append(p.name) or {"tag": "t", "asset": p.name},
                    remote=lambda p, r: True, forget=lambda d: None)
    g = G.Guard([main, over], G.Ledger(tmp_path / "ledger.json"), hooks)
    g.tick()
    assert sorted(sent) == [a.name, b.name]
    g.roots = [main]                     # USB 를 뺐다 — 장부에서는 빠지지만
    g.tick()
    g.roots = [main, over]               # 다시 꽂으면 다시 봄(이미 올린 기록으로 중복 없음)
    assert b.exists()


def _session(tmp_path):
    from syncnote.paths import Layout
    from syncnote.recorder.session import RecordingSession

    class Cfg:
        machine_label = "PC-1"

        def get(self, k, d=None):
            return d

        def section(self, _k):
            return {}

    lay = Layout(tmp_path)
    return RecordingSession(Cfg(), lay, "운동과건강"), lay.recordings / "2026-12-09" / "운동과건강"


def test_overflow_goes_into_an_encrypted_container_and_is_an_issue_once(tmp_path, monkeypatch, caplog):
    """사용자 결정: 다른 드라이브에는 VeraCrypt 컨테이너(세그먼트마다)로만."""
    from syncnote import incidents
    from syncnote import vault as V

    s, out = _session(tmp_path)
    over = tmp_path / "D" / "sync-note-overflow" / "recordings"
    mounted = tmp_path / "Z"
    monkeypatch.setattr(S, "pick_root", lambda *a, **k: over)
    made = []

    def create(base, state, name):
        made.append((base, name))
        return V.Vault(base / ".v" / f"{name}.hc", state / "vault_keys" / f"{name}.key")

    def mount(v):
        v.letter = "Z"
        return v

    monkeypatch.setattr(V, "create", create)
    monkeypatch.setattr(V, "mount", mount)
    monkeypatch.setattr(V.Vault, "mounted_root", property(lambda self: mounted))
    monkeypatch.setattr(V, "metadata", lambda v: {"syncnote_vault": v.container.name, "syncnote_vault_password": "pw"})
    monkeypatch.setattr(V, "dismount", lambda v, **k: True)
    with caplog.at_level(logging.WARNING, logger="syncnote.recorder.session"):
        zero = s._segment_dir(out)            # 아직 준비 전 — 기다리지 않고 원래 자리
        s._spare_thread.join(5)
        first = s._segment_dir(out)
        s._close_vault()
        s._spare_thread.join(5)
        second = s._segment_dir(out)
        s._spare_thread.join(5)
    assert zero == out, "컨테이너를 만드는 동안 녹화가 기다리지 않음"
    assert first == mounted / "recordings" / "2026-12-09" / "운동과건강" and first.is_dir()
    assert second == first and len(made) == 3, "세그먼트마다 컨테이너 하나(+다음 것 미리)"
    assert made[0][0] == over.parent, "<드라이브>/sync-note-overflow 아래"
    assert s._vault_tags["syncnote_vault_password"] == "pw", "올리는 파일 메타데이터에 남길 암호"
    issues = [r for r in caplog.records if getattr(r, "incident", None)]
    assert [incidents.classify(r)[0] for r in issues] == ["SYS.DISK.OVERFLOW"]


def test_without_veracrypt_it_stays_on_the_recording_drive(tmp_path, monkeypatch, caplog):
    """사용자 결정: 컨테이너를 못 쓰면 다른 드라이브에 암호 없이 두지 않고 원래 자리에."""
    from syncnote import incidents
    from syncnote import vault as V

    s, out = _session(tmp_path)
    monkeypatch.setattr(S, "pick_root", lambda *a, **k: tmp_path / "D" / "sync-note-overflow" / "recordings")
    monkeypatch.setattr(V, "create", lambda *a, **k: (_ for _ in ()).throw(V.VaultUnavailable("설치 안 됨")))
    with caplog.at_level(logging.ERROR, logger="syncnote.recorder.session"):
        assert s._segment_dir(out) == out
        s._spare_thread.join(5)
        assert s._segment_dir(out) == out
        s._spare_thread.join(5)
        assert s._segment_dir(out) == out
    assert not (tmp_path / "D").exists(), "다른 드라이브에 아무것도 만들지 않음"
    issues = [r for r in caplog.records if getattr(r, "incident", None)]
    assert len(issues) == 1 and incidents.classify(issues[0])[0] == "SYS.DISK.VAULT_UNAVAILABLE"


def test_unreadable_free_space_keeps_the_old_place(tmp_path, monkeypatch):
    s, out = _session(tmp_path)
    monkeypatch.setattr(S, "pick_root", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    assert s._segment_dir(out) == out


def test_slow_container_creation_never_stalls_the_segment_loop(tmp_path, monkeypatch):
    """실측: FAT32 USB 에 2GB 컨테이너 만들기 111초. 세그먼트 경계에서 그만큼 기다리면 소리가 빔.
    준비가 안 됐으면 즉시 원래 자리로 — 만들기는 뒤에서."""
    import threading
    import time

    from syncnote import vault as V

    s, out = _session(tmp_path)
    monkeypatch.setattr(S, "pick_root", lambda *a, **k: tmp_path / "D" / "sync-note-overflow" / "recordings")
    gate = threading.Event()

    def slow_create(base, state, name):
        gate.wait(10)
        return V.Vault(base / ".v" / f"{name}.hc", state / f"{name}.key")

    monkeypatch.setattr(V, "create", slow_create)
    monkeypatch.setattr(V, "mount", lambda v: v)
    t0 = time.time()
    assert s._segment_dir(out) == out
    assert s._segment_dir(out) == out, "준비 중에 다시 불려도 기다리지 않고, 두 번 만들지 않음"
    assert time.time() - t0 < 1.0
    gate.set()
    s._spare_thread.join(5)


def test_unused_spare_is_destroyed_when_the_session_ends(tmp_path, monkeypatch):
    import threading

    from syncnote import vault as V

    s, out = _session(tmp_path)
    monkeypatch.setattr(S, "pick_root", lambda *a, **k: tmp_path / "D" / "sync-note-overflow" / "recordings")
    gate = threading.Event()
    destroyed = []

    def create(base, state, name):
        gate.wait(10)
        return V.Vault(base / ".v" / f"{name}.hc", state / f"{name}.key")

    monkeypatch.setattr(V, "create", create)
    monkeypatch.setattr(V, "mount", lambda v: v)
    monkeypatch.setattr(V, "destroy", lambda v, **k: destroyed.append(v.name) or True)
    s._segment_dir(out)                       # 준비 시작
    s._close_spare()                          # 세션 끝(아직 만드는 중) — 기다리지 않음
    gate.set()
    s._spare_thread.join(5)
    assert len(destroyed) == 1, "끝난 뒤 완성된 준비분은 쓰지 않고 지움"

    s2, out2 = _session(tmp_path / "b")
    monkeypatch.setattr(V, "create", lambda base, state, name: V.Vault(base / ".v" / f"{name}.hc", state / f"{name}.key"))
    s2._segment_dir(out2)
    s2._spare_thread.join(5)
    s2._close_spare()                         # 준비 완료 상태에서 세션 끝
    assert len(destroyed) == 2
