"""전사 대기열.

faster-whisper 없이 대기열 로직만 검증합니다.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from syncnote.transcribe.batch import QUEUE_FILE, Queue


def make_queue(tmp_path) -> Queue:
    return Queue(tmp_path / QUEUE_FILE)


def test_add_and_persist(tmp_path):
    q = make_queue(tmp_path)
    q.add(tmp_path / "a.wav", label="자료구조", out_dir=tmp_path / "out", track="system")
    assert len(q) == 1

    again = make_queue(tmp_path)
    assert len(again) == 1
    assert again.items[0]["label"] == "자료구조"
    assert again.items[0]["track"] == "system"


def test_duplicate_add_is_ignored(tmp_path):
    """같은 녹화를 두 번 등록하면 전사를 두 번 돌리게 됩니다."""
    q = make_queue(tmp_path)
    for _ in range(3):
        q.add(tmp_path / "a.wav", label="x", out_dir=tmp_path)
    assert len(q) == 1


def test_remove(tmp_path):
    q = make_queue(tmp_path)
    q.add(tmp_path / "a.wav", label="x", out_dir=tmp_path)
    q.add(tmp_path / "b.wav", label="y", out_dir=tmp_path)
    q.remove(str(tmp_path / "a.wav"))
    assert len(q) == 1
    assert make_queue(tmp_path).items[0]["audio"].endswith("b.wav")


def test_pop_all_clears(tmp_path):
    q = make_queue(tmp_path)
    q.add(tmp_path / "a.wav", label="x", out_dir=tmp_path)
    items = q.pop_all()
    assert len(items) == 1
    assert len(q) == 0
    assert len(make_queue(tmp_path)) == 0


def test_corrupt_queue_is_recreated(tmp_path):
    """대기열 파일이 깨졌다고 녹화가 막히면 안 됩니다."""
    path = tmp_path / QUEUE_FILE
    path.write_text("이건 JSON 이 아닙니다", encoding="utf-8")
    q = Queue(path)
    assert len(q) == 0
    q.add(tmp_path / "a.wav", label="x", out_dir=tmp_path)
    assert len(Queue(path)) == 1


def test_describe_empty(tmp_path):
    assert "비어 있습니다" in make_queue(tmp_path).describe()


def test_describe_marks_missing_file(tmp_path):
    q = make_queue(tmp_path)
    q.add(tmp_path / "ghost.wav", label="x", out_dir=tmp_path)
    assert "파일 없음" in q.describe()


def test_describe_shows_size(tmp_path):
    f = tmp_path / "a.wav"
    f.write_bytes(b"\0" * (3 * 1024 * 1024))
    q = make_queue(tmp_path)
    q.add(f, label="x", out_dir=tmp_path)
    assert "3 MB" in q.describe()


# ---------------------------------------------------------------------------
class FakeSegment:
    def __init__(self, wavs, started_at=None):
        self.wav_paths = wavs
        self.started_at = started_at or datetime(2026, 11, 11, 9, 0)
        self.index = 1
        self.path = Path("x.mkv")
        self.seconds = 60.0


class FakeConfig:
    def __init__(self, **over):
        self.values = {
            "transcribe.enabled": True,
            "transcribe.batch.enabled": True,
            "transcribe.source_track": "system",
            "transcribe.batch.mode": "queue",
        }
        self.values.update(over)

    def get(self, key, default=None):
        return self.values.get(key, default)


def test_enqueue_picks_requested_track(tmp_path):
    from syncnote.paths import Layout
    from syncnote.transcribe.batch import enqueue_segment

    layout = Layout(tmp_path)
    layout.ensure()
    seg = FakeSegment({"system": tmp_path / "s.wav", "mic": tmp_path / "m.wav"})

    enqueue_segment(FakeConfig(), layout, seg, "자료구조")
    q = Queue(layout.state / QUEUE_FILE)
    assert len(q) == 1
    assert q.items[0]["track"] == "system"


def test_enqueue_both_tracks(tmp_path):
    from syncnote.paths import Layout
    from syncnote.transcribe.batch import enqueue_segment

    layout = Layout(tmp_path)
    layout.ensure()
    seg = FakeSegment({"system": tmp_path / "s.wav", "mic": tmp_path / "m.wav"})

    enqueue_segment(FakeConfig(**{"transcribe.source_track": "both"}), layout, seg, "x")
    assert len(Queue(layout.state / QUEUE_FILE)) == 2


def test_enqueue_noop_when_disabled(tmp_path):
    from syncnote.paths import Layout
    from syncnote.transcribe.batch import enqueue_segment

    layout = Layout(tmp_path)
    layout.ensure()
    seg = FakeSegment({"system": tmp_path / "s.wav"})
    enqueue_segment(FakeConfig(**{"transcribe.enabled": False}), layout, seg, "x")
    assert len(Queue(layout.state / QUEUE_FILE)) == 0


def test_enqueue_noop_when_track_absent(tmp_path):
    """마이크만 녹음했는데 system 을 전사하라고 하면 조용히 넘어갑니다."""
    from syncnote.paths import Layout
    from syncnote.transcribe.batch import enqueue_segment

    layout = Layout(tmp_path)
    layout.ensure()
    seg = FakeSegment({"mic": tmp_path / "m.wav"})
    enqueue_segment(FakeConfig(), layout, seg, "x")
    assert len(Queue(layout.state / QUEUE_FILE)) == 0


# ---------------------------------------------------------------------------
# 환각 필터가 실제로 전사 경로에 연결돼 있는지
# ---------------------------------------------------------------------------
class _Seg:
    def __init__(self, start, end, text, no_speech_prob=0.1):
        self.start = start
        self.end = end
        self.text = text
        self.no_speech_prob = no_speech_prob
        self.words = None


class _Info:
    language = "ko"
    duration = 60.0


class _Model:
    def __init__(self, segments):
        self.segments = segments
        self.kwargs: dict = {}

    def transcribe(self, path, **kw):
        self.kwargs = kw
        return iter(self.segments), _Info()


# ---------------------------------------------------------------------------
#  디코딩 설정 — 환각을 '만들지 않게' 하는 쪽
#  조사 자료(docs/research/03-whisper-korean.md): 비음성 오디오 실험에서 beam 을 키우면
#  환각이 늘고 beam 1 이 가장 낮았다. 무음 뒤 이전 문맥 전달은 반복을 누적시킨다 —
#  cleanup 의 '반복 루프' 규칙이 사후에 막아 온 것이 그 현상이다.
#  예전에는 beam 5 / 이전문맥 True 가 코드에 박혀 있어 바꿀 수 없었다.
# ---------------------------------------------------------------------------
def test_decode_defaults_follow_the_hallucination_research():
    from syncnote.transcribe.batch import DecodeOptions

    d = DecodeOptions()
    assert d.beam_size == 1
    assert d.condition_on_previous_text is False


def test_temperature_keeps_the_fallback_ladder():
    """온도를 하나로 고정하면 Whisper 의 '올려 재시도' 가 꺼져 반복 루프를 못 벗어난다.

    2026-12-11 실측: temperature=0.0 단일 값으로 VAD 를 끈 61초 오디오를 돌리니
    "1. 2. 2. 3. 3. 4. 5. 5. 5…" 로 무너졌다(핵심어 적중 9/11 -> 5/11).
    자료가 말한 '결정적 디코딩' 은 사다리의 첫 값이 0 이면 이미 만족된다.
    """
    from syncnote.transcribe.batch import DecodeOptions

    ladder = DecodeOptions().temperature
    assert isinstance(ladder, tuple) and len(ladder) > 1, ladder
    assert ladder[0] == 0.0, "결정적으로 시작해야"
    assert ladder == tuple(sorted(ladder)), "올라가는 순서여야 탈출구가 된다"


def test_decode_options_reach_the_model(tmp_path):
    from syncnote.transcribe.batch import DecodeOptions, VadOptions, transcribe_file
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "정상 문장")])
    transcribe_file(
        audio, tmp_path / "out", spec=EngineSpec(), model=model,
        output_formats=("txt",),
        decode=DecodeOptions(beam_size=3, temperature=0.2,
                             condition_on_previous_text=True, initial_prompt="용어: 해시"),
        vad=VadOptions(min_silence_ms=500, speech_pad_ms=100,
                       min_speech_ms=200, threshold=0.7),
    )
    kw = model.kwargs
    assert kw["beam_size"] == 3
    assert kw["temperature"] == 0.2
    assert kw["condition_on_previous_text"] is True
    assert kw["initial_prompt"] == "용어: 해시"
    assert kw["vad_parameters"] == {
        "min_silence_duration_ms": 500, "speech_pad_ms": 100,
        "min_speech_duration_ms": 200, "threshold": 0.7,
    }


def test_empty_prompt_is_passed_as_none(tmp_path):
    """빈 문자열을 넘기면 모델이 빈 프롬프트를 문맥으로 쓴다 — None 이어야 한다."""
    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "정상 문장")])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("txt",))
    assert model.kwargs["initial_prompt"] is None


def test_vad_parameters_are_not_sent_when_the_filter_is_off(tmp_path):
    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "정상 문장")])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("txt",), vad_filter=False)
    assert model.kwargs["vad_parameters"] is None


def test_used_settings_land_in_json_meta(tmp_path):
    """어떤 설정으로 뽑은 전사인지 파일에 남아야 설정을 바꿔 비교할 수 있습니다."""
    import json

    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "정상 문장")])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("json",))
    meta = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["meta"]
    assert meta["decode"]["beam_size"] == 1
    assert meta["decode"]["condition_on_previous_text"] is False
    assert meta["vad"]["min_silence_duration_ms"] == 800


# --- 강의 용어 프롬프트 ---------------------------------------------------
def test_term_file_becomes_a_prompt(tmp_path):
    from syncnote.transcribe.batch import build_prompt

    terms = tmp_path / "terms.txt"
    terms.write_text("# 주석은 빠짐\n이진탐색\n해시\n\n시간복잡도\n", encoding="utf-8")
    out = build_prompt("한국어 대학 강의.", str(terms))
    assert "이진탐색, 해시, 시간복잡도" in out
    assert "주석은" not in out
    assert out.startswith("한국어 대학 강의.")


def test_a_long_prompt_is_cut():
    """프롬프트가 길면 모델이 그 문장을 따라 쓰기 시작한다 — 그게 또 환각이 된다."""
    from syncnote.transcribe.batch import build_prompt

    assert len(build_prompt("가" * 900, limit=100)) <= 100


def test_a_missing_term_file_does_not_stop_transcription(tmp_path):
    from syncnote.transcribe.batch import build_prompt

    assert build_prompt("용어 힌트", str(tmp_path / "없는파일.txt")) == "용어 힌트"


def test_transcribe_file_drops_hallucinations(tmp_path):
    """파일로 떨어지는 결과에 상투어가 남으면 안 됩니다."""
    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.cleanup import Cleaner
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)

    model = _Model([
        _Seg(0, 3, "자 오늘은 자료구조입니다"),
        _Seg(3, 6, "시청해주셔서 감사합니다"),        # 상투어
        _Seg(6, 9, "어", 0.97),                        # 무음
        _Seg(9, 12, "트리의 높이는 log n 입니다"),
    ])

    result = transcribe_file(
        audio, tmp_path / "out", spec=EngineSpec(), model=model,
        output_formats=("txt", "json"), cleaner=Cleaner(),
    )
    text = (tmp_path / "out.txt").read_text(encoding="utf-8")
    assert "자료구조" in text
    assert "log n" in text
    assert "시청해주셔서" not in text
    # txt + json + 검토 파일. 버린 것이 있으면 review.json 이 항상 따라옵니다.
    assert len(result.outputs) == 3
    assert (tmp_path / "out.review.json") in result.outputs


def test_dropped_segments_are_kept_for_review(tmp_path):
    """버린 구간을 '검토 필요' 로 남겨야 합니다.

    환각을 지운 것인지 교수의 실제 말을 지운 것인지, 전사본만 보고는 알 수 없습니다.
    예전에는 버린 구간이 DEBUG 로그로만 흘러가 뒤에 확인할 길이 없었습니다
    (docs/research/03-whisper-korean.md: "의심 결과는 삭제하지 말고 검토 필요로 저장").
    """
    import json

    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.cleanup import Cleaner
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([
        _Seg(0, 3, "정상 문장"),
        _Seg(3, 6, "시청해주셔서 감사합니다"),
    ])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("txt",), cleaner=Cleaner())

    payload = json.loads((tmp_path / "out.review.json").read_text(encoding="utf-8"))
    assert len(payload["dropped"]) == 1
    row = payload["dropped"][0]
    assert row["text"] == "시청해주셔서 감사합니다"
    assert row["start"] == 3 and row["end"] == 6          # 시각이 있어야 원본을 찾을 수 있다
    assert row["reason"], "왜 버렸는지 없으면 임계값을 판단할 수 없습니다"


def test_no_review_file_when_nothing_was_dropped(tmp_path):
    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.cleanup import Cleaner
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "정상 문장")])
    result = transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                             output_formats=("txt",), cleaner=Cleaner())
    assert not (tmp_path / "out.review.json").exists()
    assert len(result.outputs) == 1


def test_review_max_zero_writes_nothing(tmp_path):
    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.cleanup import Cleaner
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "구독과 좋아요")])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("txt",), cleaner=Cleaner(), review_max=0)
    assert not (tmp_path / "out.review.json").exists()


def test_segment_confidence_lands_in_json(tmp_path):
    """임계값이 맞았는지 따지려면 신뢰도가 결과 파일에 남아 있어야 합니다."""
    import json

    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.cleanup import Cleaner
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "정상 문장", 0.12)])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("json",), cleaner=Cleaner())
    seg = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["segments"][0]
    assert seg["no_speech_prob"] == 0.12
    assert seg["status"] == "confirmed"


def test_cleanup_counts_land_in_json_meta(tmp_path):
    import json

    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.cleanup import Cleaner
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([
        _Seg(0, 3, "정상 문장"),
        _Seg(3, 6, "구독과 좋아요"),
    ])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("json",), cleaner=Cleaner())
    meta = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["meta"]
    assert meta["cleanup"]["kept"] == 1
    assert meta["cleanup"]["dropped_phrase"] == 1


def test_disabled_cleaner_keeps_hallucinations(tmp_path):
    """끄면 그대로 남아야 합니다 — 사용자가 끌 수 있다는 것을 보장."""
    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.cleanup import Cleaner
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "시청해주셔서 감사합니다")])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("txt",), cleaner=Cleaner(enabled=False))
    assert "시청해주셔서" in (tmp_path / "out.txt").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 과목별 언어가 대기열을 타고 전사까지 가는지
# ---------------------------------------------------------------------------
def test_queue_carries_language(tmp_path):
    q = make_queue(tmp_path)
    q.add(tmp_path / "a.wav", label="영어2", out_dir=tmp_path, language="en")
    q.add(tmp_path / "b.wav", label="자료구조", out_dir=tmp_path)
    again = make_queue(tmp_path)
    assert again.items[0]["language"] == "en"
    assert again.items[1]["language"] is None


def test_enqueue_segment_passes_language(tmp_path):
    from syncnote.paths import Layout
    from syncnote.transcribe.batch import enqueue_segment

    layout = Layout(tmp_path)
    layout.ensure()
    seg = FakeSegment({"system": tmp_path / "s.wav"})
    enqueue_segment(FakeConfig(), layout, seg, "영어2", language="en")
    assert Queue(layout.state / QUEUE_FILE).items[0]["language"] == "en"


class _InfoLang:
    duration = 60.0

    def __init__(self, language="ko", probability=0.9, all_probs=None):
        self.language = language
        self.language_probability = probability
        self.all_language_probs = all_probs


class _ModelLang:
    """transcribe 에 넘어온 language 인자를 기록합니다."""

    def __init__(self, info=None):
        self.seen_language = "<not called>"
        self.info = info or _InfoLang()

    def transcribe(self, path, **kw):
        self.seen_language = kw.get("language")
        return iter([_Seg(0, 3, "hello")]), self.info


@pytest.mark.parametrize(
    "setting,expected",
    [("ko", "ko"), ("en", "en"), ("auto", None), ("ko+en", None)],
)
def test_language_setting_reaches_the_model(tmp_path, setting, expected):
    """영어 수업에 ko 가 넘어가면 소리 나는 대로 한글을 뱉습니다."""
    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _ModelLang()
    transcribe_file(audio, tmp_path / f"out_{setting}", spec=EngineSpec(),
                    model=model, language=setting, output_formats=("txt",))
    assert model.seen_language == expected


def test_detected_language_lands_in_meta(tmp_path):
    import json

    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.engine import EngineSpec

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    # 모델은 일본어라고 했지만 후보는 ko+en -> ko 로 교정돼야 합니다
    info = _InfoLang("ja", 0.6, [("ja", 0.6), ("ko", 0.3), ("en", 0.1)])
    model = _ModelLang(info)
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    language="ko+en", output_formats=("json",))
    meta = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["meta"]
    assert meta["language"] == "ko"
    assert meta["language_candidates"] == ["ko", "en"]


# VAD 상태 주기 초기화 — 실제 강의에서 41분 중 41분을 버린 결함(vadreset.py)
def test_transcribe_file_installs_reset_and_records_it(tmp_path, monkeypatch):
    import json

    from syncnote.transcribe import vadreset
    from syncnote.transcribe.batch import VadOptions, transcribe_file
    from syncnote.transcribe.engine import EngineSpec

    seen: list[float] = []
    monkeypatch.setattr(vadreset, "install", lambda s: seen.append(s) or True)
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "정상 문장")])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("txt", "json"), vad=VadOptions(reset_s=20))
    assert seen == [20]
    assert "reset_s" not in model.kwargs["vad_parameters"], "faster-whisper 가 모르는 키"
    meta = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert meta["meta"]["vad"]["state_reset_s"] == 20


def test_transcribe_file_leaves_vad_alone_when_the_filter_is_off(tmp_path, monkeypatch):
    from syncnote.transcribe import vadreset
    from syncnote.transcribe.batch import transcribe_file
    from syncnote.transcribe.engine import EngineSpec

    seen: list[float] = []
    monkeypatch.setattr(vadreset, "install", lambda s: seen.append(s) or True)
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(),
                    model=_Model([_Seg(0, 3, "정상 문장")]),
                    output_formats=("txt",), vad_filter=False)
    assert seen == []


def test_whisper_internal_silence_skip_is_off_by_default(tmp_path):
    """faster-whisper 가 '무음' 으로 건너뛴 구간은 cleanup·review.json 을 거치지 않고
    흔적 없이 사라진다. 실제 42분 강의에서 기본 0.6 이 강의 30초 창 5개를 지웠다.
    기본은 끔(1.0) 이어야 버린 것이 모두 review.json 에 남는다."""
    from syncnote.transcribe.batch import DecodeOptions, transcribe_file
    from syncnote.transcribe.engine import EngineSpec

    assert DecodeOptions().no_speech_threshold == 1.0
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"\0" * 100)
    model = _Model([_Seg(0, 3, "정상 문장")])
    transcribe_file(audio, tmp_path / "out", spec=EngineSpec(), model=model,
                    output_formats=("txt",))
    assert model.kwargs["no_speech_threshold"] == 1.0

    model = _Model([_Seg(0, 3, "정상 문장")])
    transcribe_file(audio, tmp_path / "out2", spec=EngineSpec(), model=model,
                    output_formats=("txt",), decode=DecodeOptions(no_speech_threshold=0.6))
    assert model.kwargs["no_speech_threshold"] == 0.6


def test_no_speech_threshold_must_be_a_ratio(tmp_path):
    from syncnote import config as cfgmod

    assert cfgmod.DEFAULTS["transcribe"]["decode"]["no_speech_threshold"] == 1.0
    path = tmp_path / "c.toml"
    path.write_text('[transcribe.decode]\nno_speech_threshold = 1.5\n', encoding="utf-8")
    with pytest.raises(cfgmod.ConfigError) as exc:
        cfgmod.load(path)
    assert "transcribe.decode.no_speech_threshold" in str(exc.value)
