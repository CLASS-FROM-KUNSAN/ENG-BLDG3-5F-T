"""VAD 상태 주기 초기화(vadreset) — 실제 강의에서 VAD 가 41분 중 41분을 버린 결함."""

from __future__ import annotations

import functools

import numpy as np
import pytest

from syncnote.transcribe import vadreset

SR = vadreset.SAMPLE_RATE


@pytest.fixture(autouse=True)
def _restore_vad():
    """전역(faster_whisper.vad) 을 바꾸는 테스트라 매번 원래대로 돌립니다."""
    yield
    vadreset.uninstall()


class _StuckModel:
    """실측한 고장을 흉내: 한 번의 호출에서 stuck_after 초를 넘으면 이후 전부 0.

    호출마다 상태가 새로 시작되는 점은 진짜 Silero 래퍼와 같습니다.
    """

    def __init__(self, stuck_after_s: float = 60):
        self.stuck = int(stuck_after_s * SR) // vadreset.FRAME
        self.calls: list[int] = []

    def __call__(self, audio, num_samples=512, context_size_samples=64):
        assert len(audio) % vadreset.FRAME == 0, "Silero 는 512 배수만 받는다"
        self.calls.append(len(audio))
        n = len(audio) // vadreset.FRAME
        probs = np.full(n, 0.9, dtype="float32")
        probs[self.stuck:] = 0.0
        return probs.reshape(-1, 1)


def _speech(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SR) // vadreset.FRAME * vadreset.FRAME, dtype="float32")


def test_stuck_model_loses_everything_after_the_first_minute():
    """고친 것이 무엇인지 고정: 감싸지 않으면 1분 뒤로는 전부 '말소리 없음'."""
    probs = _StuckModel(60)(_speech(600)).reshape(-1)
    assert (probs[: len(probs) // 10 - 10] > 0.5).all()
    assert (probs[len(probs) // 5:] == 0).all()


def test_windowed_vad_starts_a_fresh_state_every_window():
    model = _StuckModel(60)
    wrapper = vadreset.WindowedVad(model, 30)
    audio = _speech(600)
    probs = wrapper(audio)
    assert probs.shape == (len(audio) // vadreset.FRAME,)
    assert (probs > 0.5).all(), "30초마다 새로 시작하면 1분 고장에 닿지 않는다"
    assert len(model.calls) == -(-len(audio) // wrapper.window)  # 올림
    assert all(c % vadreset.FRAME == 0 for c in model.calls)


def test_windowed_vad_passes_short_audio_through_in_one_call():
    model = _StuckModel(60)
    vadreset.WindowedVad(model, 30)(_speech(10))
    assert len(model.calls) == 1


def test_window_is_a_whole_number_of_frames():
    w = vadreset.WindowedVad(_StuckModel(), 30.01)
    assert w.window % vadreset.FRAME == 0
    assert vadreset.WindowedVad(_StuckModel(), 0.001).window == vadreset.FRAME


def test_install_swaps_the_model_faster_whisper_uses_and_zero_restores_it():
    fv = pytest.importorskip("faster_whisper.vad")
    vadreset.uninstall()
    original = fv.get_vad_model
    assert not isinstance(original, functools.partial), "다른 테스트가 원상복구를 안 함"
    try:
        assert vadreset.install(30)
        wrapped = fv.get_vad_model()
        assert isinstance(wrapped, vadreset.WindowedVad)
        assert wrapped.window_s == 30
        assert vadreset.install(45)  # 다시 불러도 원본을 이중으로 감싸지 않는다
        again = fv.get_vad_model()
        assert again.window_s == 45
        assert not isinstance(again.model, vadreset.WindowedVad)
        vadreset.install(0)
        assert fv.get_vad_model is original
    finally:
        vadreset.uninstall()
    assert fv.get_vad_model is original


def test_installed_wrapper_recovers_speech_through_faster_whisper(monkeypatch):
    """faster-whisper 의 실제 구간 판정 함수를 거쳐도 고장이 사라지는지."""
    fv = pytest.importorskip("faster_whisper.vad")
    stuck = _StuckModel(60)
    monkeypatch.setattr(vadreset, "_original", lambda: stuck)
    monkeypatch.setattr(fv, "get_vad_model", lambda: stuck)
    audio = _speech(300)
    opts = fv.VadOptions(min_silence_duration_ms=800, speech_pad_ms=300,
                         min_speech_duration_ms=500, threshold=0.5)

    def kept(ts):
        return sum(t["end"] - t["start"] for t in ts) / SR

    assert kept(fv.get_speech_timestamps(audio, opts)) < 70
    vadreset.install(30)
    assert kept(fv.get_speech_timestamps(audio, opts)) > 290
