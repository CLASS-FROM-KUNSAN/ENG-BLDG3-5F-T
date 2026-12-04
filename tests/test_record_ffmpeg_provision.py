"""녹화 시작 시 ffmpeg 자동 프로비전(교차검증 #4) — 영상 유실 방지.

핫패스라 바운드된 같은-프로세스 경로(pip imageio-ffmpeg)만 쓴다. 여기서는 그 결선 메서드
`RecordingSession._try_provision_ffmpeg` 의 동작을 고정한다(실제 네트워크/pip 없이 모킹).
"""

from __future__ import annotations

from types import SimpleNamespace

from syncnote import ffmpeg_fetch
from syncnote.recorder.session import RecordingSession


def _res():
    return SimpleNamespace(warnings=[])


def test_provision_success_returns_true(monkeypatch):
    monkeypatch.setattr(ffmpeg_fetch, "pip_install", lambda: r"C:\x\ffmpeg.exe")
    res = _res()
    assert RecordingSession._try_provision_ffmpeg(res) is True
    assert res.warnings == []          # 성공이면 경고 없음


def test_provision_failure_returns_false_and_warns(monkeypatch):
    monkeypatch.setattr(ffmpeg_fetch, "pip_install", lambda: "")
    res = _res()
    assert RecordingSession._try_provision_ffmpeg(res) is False
    assert any("ffmpeg 자동 설치" in w for w in res.warnings)


def test_provision_swallows_exceptions(monkeypatch):
    def boom():
        raise RuntimeError("pip 터짐")
    monkeypatch.setattr(ffmpeg_fetch, "pip_install", boom)
    res = _res()
    # 설치 시도가 터져도 녹화를 죽이지 않는다(소리만으로 계속) → False 반환, 예외 전파 안 함.
    assert RecordingSession._try_provision_ffmpeg(res) is False


def test_provision_uses_bounded_in_process_pip_only(monkeypatch):
    """winget/대용량 릴리스 다운로드는 핫패스에서 쓰지 않는다(지연·같은-프로세스 미검출 회피)."""
    called = []
    monkeypatch.setattr(ffmpeg_fetch, "pip_install",
                        lambda: (called.append("pip"), "")[1])
    # auto()(winget·release 포함)를 부르면 실패로 표시해 호출 여부를 잡는다.
    if hasattr(ffmpeg_fetch, "auto"):
        monkeypatch.setattr(ffmpeg_fetch, "auto",
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError("auto 를 쓰면 안 됨")))
    RecordingSession._try_provision_ffmpeg(_res())
    assert called == ["pip"], "핫패스는 pip_install 만 써야 한다"
