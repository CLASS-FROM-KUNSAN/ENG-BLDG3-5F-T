"""녹음 중 음성 감지(recorder/vad.py)와 마이크 트랙 증폭(전사 쪽).

2026-12-15 교차검증에서 찾은 것들의 회귀 방지입니다. 실제 Silero 모델 없이 가짜 ONNX 세션으로
갈래를 모두 시험합니다(리눅스 CI 에서도 돌아야 의미가 있습니다). 실제 모델로 잰 숫자는 vad.py 의
머리말에 있습니다.
"""

from __future__ import annotations

import queue
import time
import types

import pytest

np = pytest.importorskip("numpy")

from syncnote.recorder import vad as V  # noqa: E402


class _In:
    def __init__(self, name):
        self.name = name


class FakeSession:
    """말소리 확률 = 청크 최대치가 0.01 을 넘으면 1. 받은 입력과 상태를 기록합니다."""

    def __init__(self, kind="state"):
        self.kind = kind
        self.inputs = []
        self.states = []

    def get_inputs(self):
        names = ("input", "state", "sr") if self.kind == "state" else ("input", "h", "c")
        return [_In(n) for n in names]

    def run(self, _outs, feeds):
        x = feeds["input"]
        self.inputs.append(x.copy())
        prob = np.array([[1.0 if np.abs(x[:, -V.CHUNK:]).max() > 0.01 else 0.0]], np.float32)
        if self.kind == "state":
            self.states.append(float(feeds["state"].flat[0]))
            return prob, feeds["state"] + 1
        self.states.append(float(feeds["h"].flat[0]))
        return prob, feeds["h"] + 1, feeds["c"]


def _det(kind="state"):
    return V.SileroVADDetector(session=FakeSession(kind))


def _tone(seconds, level, sr=48000, freq=300.0):
    t = np.arange(int(seconds * sr)) / sr
    x = (level * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return np.stack([x, x], axis=1)


def _blocks(x, n=4096):
    return [x[i:i + n] for i in range(0, len(x) - n + 1, n)]


# --- 1) 블록(85ms)마다 판정 --------------------------------------------------
def test_short_recording_blocks_are_judged_as_speech():
    """예전: 블록마다 상태를 지우고 '512샘플 청크 5개' 를 요구 → 85ms 블록(청크 2개)은 늘 '말소리 아님'.
    실제 모델로 잰 말소리 169블록 중 0블록. use_vad=true 면 수업 내내 '무음' 이었습니다."""
    d = _det()
    blocks = _blocks(_tone(2.0, 0.3))
    assert all(d.feed(b, 48000) for b in blocks)
    old = _det()
    assert not any(old.is_speech_present(b, 48000) for b in blocks)     # 긴 버퍼용 함수의 한계(그대로)


def test_feed_carries_state_and_leftover_samples_between_blocks():
    s = FakeSession()
    d = V.SileroVADDetector(session=s)
    blocks = _blocks(_tone(1.0, 0.3))
    for b in blocks:
        d.feed(b, 48000)
    total16k = len(blocks) * 4096 // 3
    assert len(s.inputs) == total16k // V.CHUNK                  # 꼬리 샘플을 버리지 않음
    assert s.states == list(range(len(s.states)))                # 상태가 블록 사이로 이어짐


def test_hangover_then_silence():
    d = _det()
    for b in _blocks(_tone(0.5, 0.3)):
        assert d.feed(b, 48000)
    quiet = _blocks(np.zeros((48000 * 2, 2), np.float32))
    verdicts = [d.feed(b, 48000) for b in quiet]
    assert verdicts[0] is True                                   # 단어 사이 짧은 쉼은 말소리
    assert verdicts[-1] is False                                 # 1초 넘게 조용하면 무음
    assert sum(verdicts) * 4096 / 48000 == pytest.approx(d.HANGOVER_SEC, abs=0.1)


# --- 2) 트랙마다 상태 --------------------------------------------------------
def test_fork_shares_the_session_but_not_the_state():
    """예전: 감지기 하나를 시스템·마이크·스테레오 믹스 스레드가 같이 써 RNN 상태가 섞였습니다."""
    base = _det()
    a, b = base.fork(), base.fork()
    assert a.session is base.session is b.session
    a.feed(_tone(0.5, 0.3), 48000)
    assert float(a._state.flat[0]) > 0
    assert float(b._state.flat[0]) == 0


def test_unavailable_detector_forks_to_unavailable():
    d = V.SileroVADDetector(session=None)
    assert not d.available and not d.fork().available
    assert d.feed(_tone(0.1, 0.3), 48000) is False


# --- 3) 모델 형식 ------------------------------------------------------------
def test_faster_whisper_model_format_gets_context_samples():
    """faster-whisper 동봉 모델(input[576]/h/c). 예전에는 v5 입력 이름으로 불러 매번 실패 → 0."""
    s = FakeSession("hc")
    d = V.SileroVADDetector(session=s)
    assert d.kind == "hc"
    assert d.feed(_tone(0.2, 0.3), 48000)
    assert {x.shape for x in s.inputs} == {(1, V.CONTEXT + V.CHUNK)}
    # 두 번째 청크의 앞 64샘플 = 첫 청크의 끝 64샘플
    assert np.allclose(s.inputs[1][0, :V.CONTEXT], s.inputs[0][0, -V.CONTEXT:])


def test_unknown_model_format_is_not_used():
    s = FakeSession()
    s.get_inputs = lambda: [_In("x")]
    assert not V.SileroVADDetector(session=s).available


def test_model_search_includes_the_transcriber_bundled_model(monkeypatch, tmp_path):
    monkeypatch.delenv("SILERO_VAD_PATH", raising=False)
    fw = tmp_path / "faster_whisper"
    (fw / "assets").mkdir(parents=True)
    (fw / "assets" / "silero_vad_v6.onnx").write_bytes(b"x")
    monkeypatch.setitem(__import__("sys").modules, "faster_whisper",
                        types.SimpleNamespace(__file__=str(fw / "__init__.py")))
    cands = V.model_candidates("")
    assert cands[-1].name == "silero_vad_v6.onnx"
    assert any(p.as_posix().endswith("models/silero_vad.onnx") for p in cands[:-1])


# --- 4) 16kHz 만들기 ----------------------------------------------------------
@pytest.mark.parametrize("sr", [48000, 44100, 32000, 22050, 16000, 8000])
def test_any_samplerate_becomes_16k(sr):
    x = np.zeros((sr, 2), np.float32)
    assert abs(len(V.to_16k_mono(x, sr)) - 16000) <= 2


def test_downsampling_does_not_fold_high_frequencies_back():
    """[::3] 은 15kHz 를 1kHz 로 되접어 넣었습니다(에일리어싱). 평균으로 줄이면 크게 깎입니다."""
    t = np.arange(48000) / 48000
    hiss = np.sin(2 * np.pi * 15000 * t).astype(np.float32)
    rms = lambda v: float(np.sqrt(np.mean(v ** 2)))         # noqa: E731
    assert rms(hiss[::3]) > 0.5                               # 예전 방식: 거의 그대로 남음
    assert rms(V.to_16k_mono(hiss, 48000)) < 0.1


def test_int16_input_is_scaled():
    x = np.full(4800, 16384, np.int16)
    assert V.to_16k_mono(x, 48000).max() == pytest.approx(0.5)


# --- 5) 아주 작은 마이크 ------------------------------------------------------
def test_quiet_block_is_boosted_before_judging_but_loud_one_is_not():
    """Silero 는 약 -70 dBFS 아래 말소리를 못 알아듣습니다. 강의실 마이크는 -79 dBFS 까지."""
    s = FakeSession()
    d = V.SileroVADDetector(session=s)
    assert d.feed(_tone(0.2, 5e-4), 48000)                   # -66 dBFS 최대치 → 키워서 판정
    assert np.abs(np.concatenate(s.inputs)).max() == pytest.approx(d.BOOST_TARGET, rel=0.05)
    s.inputs.clear()
    d.reset()
    d.feed(_tone(0.2, 1e-5), 48000)                          # 상한 +40 dB 까지만
    assert np.abs(np.concatenate(s.inputs)).max() == pytest.approx(1e-3, rel=0.05)
    s.inputs.clear()
    d.reset()
    d.feed(_tone(0.2, 0.3), 48000)
    assert np.abs(np.concatenate(s.inputs)).max() == pytest.approx(0.3, rel=0.05)   # 줄이지 않음


# --- 6) 녹음기 배선 ------------------------------------------------------------
class _Rec:
    def __init__(self, sr):
        self.sr = sr

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def record(self, numframes):
        time.sleep(numframes / self.sr)
        return _tone(numframes / self.sr, 0.3)[:numframes]


class _Src:
    name = "fake"

    def recorder(self, samplerate, channels, blocksize):
        return _Rec(samplerate)


def test_vad_is_used_only_on_mic_tracks_each_with_its_own_state(tmp_path, monkeypatch):
    """시스템 소리(루프백)의 음악·영상 소리는 말소리가 아니어도 '장치가 살아 있다' 는 뜻입니다."""
    from syncnote.recorder import audio as A

    monkeypatch.setattr(A.devices, "resolve_system_source", lambda n, fallback=True: _Src())
    monkeypatch.setattr(A.devices, "find_mix_source", lambda n, exclude="": _Src())
    base = _det()
    rec = A.AudioRecorder(out_dir=tmp_path, system_enabled=True, mic_enabled=True,
                          mic_source=_Src(), stereo_mix_enabled=True, vad_detector=base)
    rec.start("seg")
    time.sleep(0.2)
    rec.stop()
    by = {t.track_name: t.vad_detector for t in rec.tracks}
    assert by["system"] is None
    assert by["mic"] is not None and by["stereomix"] is not None
    assert len({id(base), id(by["mic"]), id(by["stereomix"])}) == 3


def test_tap_blocks_carry_the_track_name(tmp_path):
    from syncnote.recorder.audio import AudioTrack

    tap: queue.Queue = queue.Queue()
    track = AudioTrack("mic", _Src(), tmp_path / "m.wav", tap=tap)
    track.start()
    time.sleep(0.3)
    track.stop()
    track.join(timeout=5)
    name, block = tap.get_nowait()
    assert name == "mic" and block.ndim == 2


# --- 7) 전사 쪽 마이크 증폭 ----------------------------------------------------
def _cfg(**over):
    return types.SimpleNamespace(get=lambda k, d=None: over.get(k, d))


def test_batch_transcription_boosts_only_mic_side_tracks():
    """녹음 WAV 는 증폭 전 원본. 실측 -79 dBFS 말소리: 그대로 18초 중 0초 남김 → 증폭하면 17.8초."""
    from syncnote.recorder import autogain
    from syncnote.transcribe import batch

    assert batch._gain_for(_cfg(), "mic") == autogain.mic_filter(40)
    assert batch._gain_for(_cfg(), "stereomix") == autogain.mic_filter(40)
    assert batch._gain_for(_cfg(), "system") == ""
    assert batch._gain_for(_cfg(**{"recording.audio.mic_auto_gain": False}), "mic") == ""


def test_batch_falls_back_to_the_raw_file_when_ffmpeg_fails(monkeypatch, tmp_path):
    from syncnote.recorder import ffmpeg_util
    from syncnote.transcribe import batch

    def boom():
        raise ffmpeg_util.FFmpegMissing()
    monkeypatch.setattr(ffmpeg_util, "find_ffmpeg", boom)
    assert batch._gained_audio(tmp_path / "x.wav", "dynaudnorm") is None


def _rt(tmp_path, gain_max_db=40.0):
    from syncnote.transcribe.engine import EngineSpec
    from syncnote.transcribe.realtime import RealtimeTranscriber

    return RealtimeTranscriber(out_path=tmp_path / "rt.txt", spec=EngineSpec(),
                               print_to_console=False, gain_max_db=gain_max_db)


def test_realtime_boosts_quiet_mic_chunks_only(tmp_path):
    w = _rt(tmp_path)
    quiet = np.full(1000, 1e-4, np.float32)
    assert np.abs(w._boost(quiet, "mic")).max() == pytest.approx(1e-2)       # +40 dB 상한
    assert np.abs(w._boost(quiet, "system")).max() == pytest.approx(1e-4)
    loud = np.full(1000, 0.8, np.float32)
    assert np.abs(w._boost(loud, "mic")).max() == pytest.approx(0.8)         # 줄이지 않음
    assert np.abs(_rt(tmp_path, 0.0)._boost(quiet, "mic")).max() == pytest.approx(1e-4)


def test_realtime_keeps_tracks_apart_when_both_are_tapped(tmp_path):
    """source_track = "both": 예전에는 시스템·마이크 블록을 한 버퍼에 번갈아 붙여 전사했습니다."""
    seen = []

    class Model:
        def transcribe(self, audio, **kw):
            seen.append(float(np.mean(audio)))
            return [types.SimpleNamespace(text="말", no_speech_prob=0.0, avg_logprob=0.0)], None

    w = _rt(tmp_path, 0.0)
    w.chunk_sec, w.overlap_sec = 0.2, 0.0
    w.spec.load = lambda: Model()                         # type: ignore[method-assign]
    w.start()
    for _ in range(6):
        w.audio_queue.put(("system", np.full((2400, 2), 0.1, np.float32)))
        w.audio_queue.put(("mic", np.full((2400, 2), 0.3, np.float32)))
    time.sleep(0.5)
    w.stop()
    w.join(timeout=15)
    assert seen and all(m == pytest.approx(0.1) or m == pytest.approx(0.3) for m in seen)
    text = w.out_path.read_text(encoding="utf-8")
    assert "[system]" in text and "[mic]" in text
