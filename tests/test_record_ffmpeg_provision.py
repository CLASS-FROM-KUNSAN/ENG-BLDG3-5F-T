"""녹화 시작 시 ffmpeg 자동 프로비전(교차검증 #4, 2차 리뷰 C) — 영상 유실 방지.

핫패스라 바운드된 같은-프로세스 경로(pip imageio-ffmpeg)만, 짧은 타임아웃으로, 프로세스당
한 번만 시도한다. 여기서는 결선 메서드 `RecordingSession._try_provision_ffmpeg` 의 동작을 고정.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from syncnote import ffmpeg_fetch
from syncnote.recorder import session as _session
from syncnote.recorder.session import RecordingSession


@pytest.fixture(autouse=True)
def _reset_provision_flag():
    _session._ffmpeg_provision_tried = False   # 프로세스당 1회 가드를 테스트마다 초기화
    yield
    _session._ffmpeg_provision_tried = False


def _res():
    return SimpleNamespace(warnings=[])


def test_provision_success_returns_true(monkeypatch):
    monkeypatch.setattr(ffmpeg_fetch, "pip_install", lambda timeout=None: r"C:\x\ffmpeg.exe")
    res = _res()
    assert RecordingSession._try_provision_ffmpeg(res) is True
    assert res.warnings == []          # 성공이면 경고 없음


def test_provision_failure_returns_false_and_warns(monkeypatch):
    monkeypatch.setattr(ffmpeg_fetch, "pip_install", lambda timeout=None: "")
    res = _res()
    assert RecordingSession._try_provision_ffmpeg(res) is False
    assert any("ffmpeg 자동 설치" in w for w in res.warnings)


def test_provision_swallows_exceptions(monkeypatch):
    def boom(timeout=None):
        raise RuntimeError("pip 터짐")
    monkeypatch.setattr(ffmpeg_fetch, "pip_install", boom)
    res = _res()
    # 설치 시도가 터져도 녹화를 죽이지 않는다(소리만으로 계속) → False 반환, 예외 전파 안 함.
    assert RecordingSession._try_provision_ffmpeg(res) is False


def test_provision_uses_bounded_in_process_pip_only(monkeypatch):
    """winget/대용량 릴리스 다운로드는 핫패스에서 쓰지 않는다(지연·같은-프로세스 미검출 회피)."""
    called = []
    monkeypatch.setattr(ffmpeg_fetch, "pip_install",
                        lambda timeout=None: (called.append("pip"), "")[1])
    if hasattr(ffmpeg_fetch, "auto"):
        monkeypatch.setattr(ffmpeg_fetch, "auto",
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError("auto 를 쓰면 안 됨")))
    RecordingSession._try_provision_ffmpeg(_res())
    assert called == ["pip"], "핫패스는 pip_install 만 써야 한다"


def test_provision_passes_a_short_timeout(monkeypatch):
    """핫패스는 짧은 타임아웃으로 불러 느린 네트워크가 녹화 시작을 오래 막지 않게 한다(리뷰 C)."""
    seen = {}
    monkeypatch.setattr(ffmpeg_fetch, "pip_install",
                        lambda timeout=None: seen.setdefault("timeout", timeout) or "")
    RecordingSession._try_provision_ffmpeg(_res())
    assert seen["timeout"] == _session._HOT_PATH_FFMPEG_TIMEOUT <= 180


def test_provision_tries_only_once_per_process(monkeypatch):
    """실패하면 이 프로세스에서 다시 시도하지 않는다(매 수업 지연 방지)."""
    calls = []
    monkeypatch.setattr(ffmpeg_fetch, "pip_install",
                        lambda timeout=None: (calls.append(1), "")[1])
    assert RecordingSession._try_provision_ffmpeg(_res()) is False
    assert RecordingSession._try_provision_ffmpeg(_res()) is False
    assert len(calls) == 1, "프로세스당 한 번만 pip 설치를 시도해야 합니다"
