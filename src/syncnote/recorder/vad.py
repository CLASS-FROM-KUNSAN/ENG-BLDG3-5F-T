"""Silero VAD (ONNX Runtime) 기반 음성 활동 감지기.

녹음 중 마이크 블록(4096 프레임, 48kHz 에서 약 85ms)마다 "지금 사람 말소리가 있는가" 를 답합니다.
onnxruntime 이 없거나 모델 파일이 없으면 available=False — 호출한 쪽은 진폭(peak) 판정으로 돌아갑니다.

2026-12-15 교차검증(실제 Silero 모델 + TTS 말소리 18초)에서 고친 것:
  1) **블록마다 '말소리 아님'**: 예전 is_speech_present 는 매번 상태를 0 으로 되돌리고 '512샘플 청크
     5개 이상' 을 요구했는데, 85ms 블록에는 청크가 2개뿐이라 말소리 169블록 중 0블록을 말소리로
     봤습니다(use_vad=true 면 수업 내내 '무음'). 이제 블록 사이로 상태·남은 샘플을 이어 가는
     **스트리밍 판정**(feed)을 쓰고, 말소리가 끝난 뒤 잠깐(hangover) 말소리로 유지합니다.
  2) **트랙끼리 상태 공유**: 감지기 하나를 시스템·마이크·스테레오 믹스 스레드가 같이 써 RNN 상태가
     서로 섞였습니다. fork() 로 트랙마다 상태를 따로 둡니다(ONNX 세션은 공유 — run 은 스레드 안전).
  3) **모델 형식**: 공식 v5 모델(input/state/sr)만 알아, faster-whisper 에 들어 있는 모델
     (silero_vad_v6.onnx, input[576]/h/c)을 주면 추론이 매번 실패해 0 을 돌려줬습니다. 둘 다 받습니다.
     모델 경로를 비우면 faster-whisper 에 든 모델을 찾아 쓰므로 따로 받지 않아도 됩니다.
  4) **다운샘플링**: [::3] 추출은 8kHz 위 소리를 되접어(에일리어싱) 넣습니다. 정수배는 평균,
     아니면 평균 + 선형보간으로 16kHz 를 만듭니다(44.1kHz·32kHz·블루투스 16kHz 장치 포함).
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import numpy as np

from ..logging_setup import get as get_logger

log = get_logger("recorder.vad")

TARGET_SR = 16000
CHUNK = 512                      # 16kHz 에서 32ms — 두 모델 형식 모두 이 크기를 받습니다
CONTEXT = 64                     # input[576] 형식(faster-whisper 모델)이 앞에 붙이는 이전 샘플 수

_SESSIONS: dict[str, Any] = {}
_UNSET: Any = object()
_LOCK = threading.Lock()


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def model_candidates(model_path: str | Path | None = None) -> list[Path]:
    """찾아볼 모델 경로(앞쪽 우선). 상대 경로는 실행 폴더와 저장소 폴더 둘 다 봅니다."""
    out: list[Path] = []
    for raw in (model_path, os.environ.get("SILERO_VAD_PATH")):
        if raw:
            p = Path(raw)
            out += [p] if p.is_absolute() else [p, _repo_root() / p]
    out += [Path("models/silero_vad.onnx"), _repo_root() / "models" / "silero_vad.onnx"]
    try:
        import faster_whisper  # 전사 엔진에 Silero 모델이 함께 들어 있습니다

        assets = Path(faster_whisper.__file__).resolve().parent / "assets"
        out += sorted(assets.glob("silero_vad*.onnx"), reverse=True)
    except Exception:  # noqa: BLE001 — 전사 엔진이 없으면 그 후보만 없음
        pass
    return out


def get_vad_session(model_path: str | Path | None = None) -> Any:
    """ONNX InferenceSession(경로마다 하나). onnxruntime·모델이 없으면 None."""
    try:
        import onnxruntime as ort
    except ImportError:
        return None
    for path in model_candidates(model_path):
        if not path.is_file():
            continue
        key = str(path.resolve())
        with _LOCK:
            if key in _SESSIONS:
                return _SESSIONS[key]
            try:
                opts = ort.SessionOptions()
                opts.inter_op_num_threads = 1
                opts.intra_op_num_threads = 1
                opts.log_severity_level = 4
                sess = ort.InferenceSession(key, sess_options=opts,
                                            providers=["CPUExecutionProvider"])
            except Exception as exc:  # noqa: BLE001 — 손상된 파일이면 다음 후보
                log.warning("Silero VAD 모델을 열지 못했습니다(%s): %s", path, exc)
                continue
            _SESSIONS[key] = sess
            log.info("Silero VAD 모델: %s", path)
            return sess
    return None


def to_16k_mono(data: np.ndarray, orig_sr: int) -> np.ndarray:
    """어떤 채널 수·샘플레이트든 16kHz 모노 float32 로. 정수형이면 [-1, 1] 로 맞춥니다."""
    x = np.asarray(data)
    if np.issubdtype(x.dtype, np.integer):
        x = x.astype(np.float32) / 32768.0
    x = x.mean(axis=1) if x.ndim > 1 else x
    x = x.astype(np.float32, copy=False)
    sr = int(orig_sr)
    if sr == TARGET_SR or x.size == 0:
        return x
    if sr % TARGET_SR == 0:                     # 48k/32k: 평균 = 간단한 저역통과 + 추출
        f = sr // TARGET_SR
        n = (len(x) // f) * f
        return x[:n].reshape(-1, f).mean(axis=1)
    if sr > TARGET_SR:                          # 44.1k 등: 먼저 이동평균으로 고역을 깎고
        f = int(np.ceil(sr / TARGET_SR))
        x = np.convolve(x, np.full(f, 1.0 / f, dtype=np.float32), mode="same")
    n_out = max(1, int(round(len(x) * TARGET_SR / sr)))
    return np.interp(np.linspace(0, len(x) - 1, n_out), np.arange(len(x)), x).astype(np.float32)


class SileroVADDetector:
    """Silero VAD 추론 래퍼. 인스턴스 하나 = 소리 흐름 하나(상태를 가짐)."""

    # 말소리 확률이 threshold 를 넘은 뒤 이만큼은 말소리로 봅니다(단어 사이 짧은 쉼).
    HANGOVER_SEC = 1.0
    # feed 는 아주 작은 블록을 판정 전에 키웁니다: 최대치가 BOOST_TARGET(0.03 = -30 dBFS)이 되도록,
    # 최대 BOOST_MAX_DB 까지. 줄이지는 않습니다. 녹음 파일은 그대로입니다.
    # Silero 는 약 -70 dBFS 아래 말소리를 못 알아듣는데 강의실 마이크는 -79 dBFS 까지 내려갑니다.
    # 2026-12-15 실측(-79 dBFS 말소리 / 팬·험·백색잡음, 공식 v5 · faster-whisper 동봉 모델):
    #   키우지 않음      말소리 0%
    #   0.5(-6 dBFS)     말소리 95~99%, 공식 v5 가 팬 소음을 69~71% 말소리로 오판 ✗
    #   0.03(-30 dBFS)   말소리 90~99%, 소음 오판 0% (두 모델 모두) ✓
    BOOST_MAX_DB = 40.0
    BOOST_TARGET = 0.03

    def __init__(self, model_path: str | Path | None = None, threshold: float = 0.5,
                 *, session: Any = _UNSET) -> None:
        self.session = get_vad_session(model_path or None) if session is _UNSET else session
        self.threshold = float(threshold)
        names = {i.name for i in self.session.get_inputs()} if self.session is not None else set()
        # "state": 공식 v5(input/state/sr). "hc": faster-whisper 동봉 형식(input[576]/h/c).
        self.kind = "state" if "state" in names else ("hc" if {"h", "c"} <= names else "")
        if self.session is not None and not self.kind:
            log.warning("알 수 없는 Silero VAD 모델 형식(입력 %s) — VAD 를 쓰지 않습니다.", sorted(names))
            self.session = None
        self._sr = np.array(TARGET_SR, dtype=np.int64)
        self.reset()

    @property
    def available(self) -> bool:
        return self.session is not None

    def fork(self) -> SileroVADDetector:
        """세션은 같이 쓰고 상태는 따로 가진 새 감지기(트랙마다 하나)."""
        return SileroVADDetector(threshold=self.threshold, session=self.session)

    def reset(self) -> None:
        """은닉 상태와 스트리밍 버퍼를 비웁니다."""
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(CONTEXT, dtype=np.float32)
        self._pending = np.zeros(0, dtype=np.float32)
        self._hang = 0.0

    def step(self, chunk: np.ndarray) -> float:
        """512 샘플(16kHz 모노) 청크 하나의 말소리 확률. 상태를 이어 갑니다."""
        if self.session is None or chunk is None or chunk.size == 0:
            return 0.0
        c = np.asarray(chunk).reshape(-1)
        if np.issubdtype(c.dtype, np.integer):
            c = c.astype(np.float32) / 32768.0
        c = c.astype(np.float32, copy=False)
        c = c[:CHUNK] if c.size >= CHUNK else np.pad(c, (0, CHUNK - c.size))
        try:
            if self.kind == "state":
                out, self._state = self.session.run(
                    None, {"input": c.reshape(1, -1), "state": self._state, "sr": self._sr})
            else:
                x = np.concatenate([self._context, c]).reshape(1, -1)
                out, self._h, self._c = self.session.run(None, {"input": x, "h": self._h,
                                                                "c": self._c})
                self._context = c[-CONTEXT:].copy()
            return float(np.asarray(out).flat[0])
        except Exception as exc:  # noqa: BLE001 — 추론 실패는 '말소리 아님'
            log.debug("VAD 추론 오류: %s", exc)
            return 0.0

    def feed(self, data: np.ndarray, orig_sr: int = 48000) -> bool:
        """녹음 블록 하나를 이어서 넣고 '지금 말소리 중인가' 를 답합니다(스트리밍).

        블록 길이와 상관없이 동작합니다 — 512 샘플이 안 되는 꼬리는 다음 블록에 붙입니다.
        """
        if self.session is None or data is None or np.asarray(data).size == 0:
            return False
        new = to_16k_mono(data, orig_sr)
        peak = float(np.max(np.abs(new))) if new.size else 0.0
        if peak > 0.0:
            gain = min(10 ** (self.BOOST_MAX_DB / 20), self.BOOST_TARGET / peak)
            if gain > 1.0:
                new = new * np.float32(gain)
        x = np.concatenate([self._pending, new])
        n = (len(x) // CHUNK) * CHUNK
        self._pending = x[n:].copy()
        block_sec = len(x[:n]) / TARGET_SR
        # 모든 청크를 넣습니다(any 에 생성기를 주면 첫 말소리에서 멈춰 나머지가 상태에 안 들어감)
        probs = [self.step(x[i:i + CHUNK]) for i in range(0, n, CHUNK)]
        hit = any(p >= self.threshold for p in probs)
        self._hang = self.HANGOVER_SEC if hit else max(0.0, self._hang - block_sec)
        return hit or self._hang > 0.0

    def is_speech_present(self, audio_data: np.ndarray, orig_sr: int = 48000,
                          *, min_chunks: int = 5) -> bool:
        """긴 버퍼(1초 이상) 전체에 말소리가 min_chunks(기본 5 = 160ms) 이상 있는지.

        상태를 비우고 시작하며, 끝나면 다시 비웁니다(스트리밍 feed 와 섞이지 않게).
        녹음 블록마다 부를 때는 feed 를 쓰세요 — 짧은 블록에는 청크가 5개가 안 됩니다.
        """
        if self.session is None or audio_data is None or np.asarray(audio_data).size == 0:
            return False
        self.reset()
        x = to_16k_mono(audio_data, orig_sr)
        hits = sum(self.step(x[i:i + CHUNK]) >= self.threshold
                   for i in range(0, (len(x) // CHUNK) * CHUNK, CHUNK))
        self.reset()
        return hits >= int(min_chunks)
