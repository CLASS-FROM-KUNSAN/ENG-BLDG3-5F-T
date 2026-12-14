"""정전에도 반쪽 파일이 안 남게(정규화 C, 2026-12-14)."""

import os
from pathlib import Path

import pytest

from syncnote import durable


def test_durable_write_replaces_atomically_and_fsyncs(tmp_path, monkeypatch):
    p = tmp_path / "k.key"
    synced = []
    real = os.fsync
    monkeypatch.setattr(durable.os, "fsync", lambda fd: synced.append(fd) or real(fd))
    durable.durable_write(p, b"new")
    assert p.read_bytes() == b"new" and synced, "디스크까지(fsync)"
    assert [x.name for x in tmp_path.iterdir()] == ["k.key"], "임시 파일이 남지 않음"


def test_crash_before_replace_keeps_the_old_file(tmp_path, monkeypatch):
    p = tmp_path / "k.key"
    p.write_bytes(b"old")

    def boom(self, target):
        raise OSError("전원 꺼짐 흉내")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(OSError):
        durable.durable_write(p, b"new")
    assert p.read_bytes() == b"old", "바꿔치기 전에 죽으면 옛 파일 그대로(반쪽 없음)"
    assert [x.name for x in tmp_path.iterdir()] == ["k.key"]


@pytest.mark.skipif(os.name != "nt", reason="Windows 숨김 속성")
def test_hidden_file_can_be_rewritten_and_stays_hidden(tmp_path):
    import ctypes
    p = tmp_path / "x.owner"
    durable.durable_write_text(p, "1", hidden=True)
    durable.durable_write_text(p, "2", hidden=True)   # 이미 있는 숨김 파일 위에
    assert p.read_text(encoding="utf-8") == "2"
    assert ctypes.windll.kernel32.GetFileAttributesW(str(p)) & 0x2
