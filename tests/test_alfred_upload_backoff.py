"""Alfred 업로드 백오프 — 체계적 실패(토큰/네트워크)에 매 호출 전 폴더를 다시 시도하지 않는다.

로컬 파일은 유실되지 않고(스토어가 중복도 방지), 성공하면 백오프 해제, 수동(force)은 무시,
인증 실패(401)는 바로 알린다.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from syncnote.alfred import upload as U


def _ac():
    return SimpleNamespace(owner="o", repo="r", tag_prefix="alfred")


def _layout(tmp):
    return SimpleNamespace(state=str(tmp))


class _FakeUp:
    def __init__(self, fail=None):
        self.fail = fail
        self.calls = 0

    def upload(self, path, tag, prefix=""):
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return {"assets": [{"name": path.name}]}


def _folder(tmp, n=1):
    d = tmp / "clips"
    d.mkdir(exist_ok=True)
    for i in range(n):
        (d / f"c{i}.mkv").write_bytes(b"x" * 10)
    return d


def test_backs_off_after_systemic_failure(tmp_path, monkeypatch):
    fake = _FakeUp(fail=Exception("GitHub 토큰이 거부됐습니다(401)"))
    monkeypatch.setattr(U, "uploader", lambda ac, dry_run=False: fake)
    folder = _folder(tmp_path)
    assert U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC") == (0, 1)
    # 두 번째 호출은 백오프 중이라 업로드를 시도조차 하지 않는다.
    assert U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC") == (0, 0)
    assert fake.calls == 1


def test_force_bypasses_backoff(tmp_path, monkeypatch):
    fake = _FakeUp(fail=Exception("네트워크"))
    monkeypatch.setattr(U, "uploader", lambda ac, dry_run=False: fake)
    folder = _folder(tmp_path)
    U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC")   # 백오프 설정
    U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC", force=True)
    assert fake.calls == 2, "수동(force)은 백오프를 무시하고 지금 시도해야 한다"


def test_success_clears_backoff(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    bad = _FakeUp(fail=Exception("네트워크"))
    monkeypatch.setattr(U, "uploader", lambda ac, dry_run=False: bad)
    U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC")   # 실패 → 백오프
    good = _FakeUp()
    monkeypatch.setattr(U, "uploader", lambda ac, dry_run=False: good)
    # force 로 백오프를 넘어 성공시키면 백오프가 풀린다.
    ok, failed = U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC", force=True)
    assert ok == 1 and failed == 0
    # 이제 백오프가 풀려서 force 없이도 업로드를 시도한다(올릴 게 없으면 0,0).
    (folder / "new.mkv").write_bytes(b"y" * 10)
    ok2, _ = U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC")
    assert ok2 == 1, "성공 뒤에는 백오프가 풀려 새 조각을 바로 올린다"


def test_auth_failure_is_logged(tmp_path, monkeypatch, caplog):
    fake = _FakeUp(fail=Exception("GitHub 토큰이 거부됐습니다(401)"))
    monkeypatch.setattr(U, "uploader", lambda ac, dry_run=False: fake)
    folder = _folder(tmp_path)
    with caplog.at_level(logging.ERROR):
        U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC")
    assert any("인증 실패" in r.getMessage() for r in caplog.records)


def test_dry_run_does_not_touch_backoff(tmp_path, monkeypatch):
    fake = _FakeUp(fail=Exception("네트워크"))
    monkeypatch.setattr(U, "uploader", lambda ac, dry_run=False: fake)
    folder = _folder(tmp_path)
    U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC", dry_run=True)
    # dry_run 은 백오프를 설정하지 않는다 → 다음 일반 호출이 정상 시도.
    assert U.upload_pending(_ac(), _layout(tmp_path), folder, machine_label="PC") == (0, 1)


if __name__ == "__main__":
    pytest.main([__file__, "-q"])


def test_is_auth_failure_precision():
    assert U._is_auth_failure("GitHub 토큰이 거부됐습니다(401)")
    assert not U._is_auth_failure("read 4013 bytes")
    assert not U._is_auth_failure("네트워크 끊김")
