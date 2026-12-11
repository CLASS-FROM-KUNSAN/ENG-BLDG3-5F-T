"""Silero VAD 상태를 일정 간격마다 초기화합니다.

왜 필요한가 — 실제 강의 녹음(2026-12, 42분·61분)으로 확인:
  faster-whisper 는 파일 전체를 VAD 모델에 한 번에 넣고 LSTM 상태를 끝까지
  이어 갑니다. 수업 전 소음 구간을 지나며 상태가 '말소리 없음' 에 고정되면
  뒤에 강의가 시작돼도 회복하지 못합니다. 실측에서 42분 녹음의 41분 31초,
  61분 녹음의 55분이 버려졌습니다. 같은 구간을 1분씩 잘라 넣으면 정상
  판정(59/60초 등)이 나왔으므로 녹음이 아니라 상태가 원인입니다.

  상태를 30초마다 새로 시작하면 각각 26.9분·43.0분이 남았고, VAD 없이 직접
  전사해 본 지점들과 일치했습니다. 60초 간격은 몇몇 분이 다시 0 으로 붙었습니다.

방법 — faster_whisper.vad.get_speech_timestamps 는 같은 모듈의 get_vad_model()
로 모델을 얻습니다. 그 함수를 '창마다 새 상태로 부르는 래퍼' 를 돌려주게 바꿉니다.
구간 잇기·시각 복원 등 나머지는 faster-whisper 것을 그대로 씁니다. 확률을 창별로
뽑아 이어 붙인 뒤 임계값 처리를 하므로, 창 경계에서 구간이 잘리지는 않습니다.
"""

from __future__ import annotations

import functools
import threading

import numpy as np

from ..logging_setup import get as get_logger

log = get_logger("transcribe.vadreset")

SAMPLE_RATE = 16000
FRAME = 512  # Silero 가 한 번에 보는 샘플 수(16kHz 에서 32ms)

_lock = threading.Lock()
_original = None  # 바꾸기 전 faster_whisper.vad.get_vad_model


class WindowedVad:
    """원래 VAD 모델을 감싸 window 샘플마다 상태를 새로 시작합니다."""

    def __init__(self, model, window_s: float):
        self.model = model
        self.window = max(FRAME, int(window_s * SAMPLE_RATE) // FRAME * FRAME)
        self.window_s = window_s

    def __call__(self, audio: np.ndarray, *args, **kwargs) -> np.ndarray:
        if len(audio) <= self.window:
            return self.model(audio, *args, **kwargs)
        parts = [
            np.asarray(self.model(audio[i:i + self.window], *args, **kwargs)).reshape(-1)
            for i in range(0, len(audio), self.window)
        ]
        return np.concatenate(parts)


def install(window_s: float) -> bool:
    """window_s 초마다 상태를 초기화하도록 바꿉니다. 0 이하면 원래대로 돌립니다.

    여러 번 불러도 됩니다(마지막 값이 적용). faster-whisper 가 없으면 False.
    """
    global _original
    try:
        import faster_whisper.vad as fv  # type: ignore
    except ImportError:
        return False

    with _lock:
        if _original is None:
            _original = fv.get_vad_model
        _windowed.cache_clear()
        if window_s <= 0:
            fv.get_vad_model = _original
            return True
        # 모델은 실제로 VAD 를 돌릴 때 불러옵니다 — 설치만으로 ONNX 를 띄우지 않게.
        fv.get_vad_model = functools.partial(_windowed, float(window_s))
    log.debug("VAD 상태 초기화 간격: %s초", window_s)
    return True


@functools.lru_cache(maxsize=4)
def _windowed(window_s: float) -> WindowedVad:
    return WindowedVad(_original(), window_s)


def uninstall() -> None:
    install(0)
