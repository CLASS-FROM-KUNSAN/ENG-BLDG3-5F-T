"""녹화가 끝난 뒤 돌리는 정밀 전사. 이쪽이 본체입니다.

대기열(queue) 모드:
  저사양 노트북에서 녹화 직후 바로 전사를 돌리면 발열과 배터리
  소모가 심합니다. 대기열에 쌓아 두었다가 충전기에 꽂았을 때
  한 번에 돌리는 쪽이 현실적입니다.
    python -m syncnote transcribe queue
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..logging_setup import get as get_logger
from ..paths import Layout
from . import formats, vadreset
from .cleanup import Cleaner
from .cleanup import from_config as cleaner_from_config
from .engine import EngineSpec
from .language import describe as describe_language
from .language import parse as parse_language
from .language import restrict as restrict_language
from .language import whisper_argument
from .perf import Profile, describe_estimate, human_duration

log = get_logger("transcribe.batch")

QUEUE_FILE = "transcribe_queue.json"


# ---------------------------------------------------------------------------
# 대기열
# ---------------------------------------------------------------------------
class Queue:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.items: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                self.items = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                log.warning("대기열 파일이 손상돼 새로 만듭니다: %s", self.path)
                self.items = []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), encoding="utf-8")

    def add(self, audio: Path, *, label: str, out_dir: Path, track: str = "system",
            language: str | None = None, vault: str = "", vault_rel: str = "") -> None:
        entry = {
            "audio": str(audio),
            "label": label,
            "out_dir": str(out_dir),
            "track": track,
            "language": language,
            "queued_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        if vault:
            # 다른 드라이브의 암호 컨테이너 안(vault.py). 드라이브 글자는 마운트할 때마다
            # 바뀌므로 '컨테이너 이름 + 안쪽 경로' 로 다시 찾습니다.
            entry["vault"], entry["vault_rel"] = vault, vault_rel
        if any(i["audio"] == entry["audio"] for i in self.items):
            return
        self.items.append(entry)
        self.save()
        log.info("전사 대기열에 추가: %s", Path(audio).name)

    def pop_all(self) -> list[dict[str, Any]]:
        items, self.items = list(self.items), []
        self.save()
        return items

    def remove(self, audio: str) -> None:
        self.items = [i for i in self.items if i["audio"] != audio]
        self.save()

    def __len__(self) -> int:
        return len(self.items)

    def describe(self, profile: Profile | None = None,
                 model: str = "small", device: str = "cpu") -> str:
        if not self.items:
            return "전사 대기열이 비어 있습니다."
        lines = [f"전사 대기 {len(self.items)}건", "=" * 50]
        for item in self.items:
            path = Path(item["audio"])
            size = f"{path.stat().st_size/1024/1024:.0f} MB" if path.exists() else "파일 없음"
            lang = f" [{item['language']}]" if item.get("language") else ""
            lines.append(f"  [{item['track']}]{lang} {path.name}  ({size})")
        if profile is not None:
            total = _queue_audio_seconds(self.items)
            if total > 0:
                lines.append("")
                lines.append(f"  오디오 합계 {human_duration(total)}")
                lines.append(f"  {describe_estimate(profile, total, model, device)}")
        return "\n".join(lines)


PROFILE_FILE = "perf_profile.json"


def _queue_audio_seconds(items: list[dict[str, Any]]) -> float:
    """대기열에 쌓인 오디오의 총 길이. 못 재면 0."""
    from ..recorder.ffmpeg_util import duration_of

    total = 0.0
    for item in items:
        path = Path(item.get("audio", ""))
        if not path.exists():
            continue
        try:
            total += duration_of(path) or 0.0
        except Exception:
            continue
    return total


# ---------------------------------------------------------------------------
# 디코딩·VAD 설정
# ---------------------------------------------------------------------------
# 기본값은 조사 자료의 환각 억제 권고다(docs/research/03-whisper-korean.md).
# 예전에는 beam_size=5 / condition_on_previous_text=True 가 코드에 박혀 있었는데,
# 자료의 비음성 실험에서는 beam 1 의 환각률이 가장 낮았고 키울수록 늘었다. 그리고
# cleanup.py 가 사후에 걸러 온 '반복 루프' 의 원인이 바로 이전 문맥 전달이다.
#
# 상수로 두지 않고 설정으로 뺀 이유: 자료가 "한 설정을 모든 환경의 정답으로 고정할 수
# 없다. 같은 녹음으로 비교하라" 고 반복해서 경계한다. 예전 값으로 되돌릴 수 있어야 한다.
PROMPT_MAX_CHARS = 400


#   ※ temperature 는 **사다리**(목록)로 둔다. 2026-12-11 실측에서 단일 값 0.0 으로
#     고정하니 Whisper 의 '온도 올려 재시도' 가 꺼져, VAD 를 끈 61초 오디오가
#     "1. 2. 2. 3. 3. 4. 5. 5. 5…" 로 무너졌다(핵심어 적중 9/11 -> 5/11). 그 재시도가
#     반복 루프의 탈출구다. 자료는 temperature 0 을 '비교의 출발점' 으로 말했을 뿐
#     영구 설정으로 권하지 않았다 — 사다리의 첫 값이 0 이면 그 요구는 이미 만족된다.
TEMPERATURE_LADDER: tuple[float, ...] = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


@dataclass
class DecodeOptions:
    beam_size: int = 1
    temperature: float | tuple[float, ...] = TEMPERATURE_LADDER
    condition_on_previous_text: bool = False
    initial_prompt: str = ""
    # faster-whisper 가 '무음' 이라 보고 구간을 통째로 건너뛰는 기준. 1.0 = 끔.
    # 건너뛴 구간은 cleanup 을 거치지 않아 review.json 에도 남지 않는다 — 실제 강의
    # (2026-12-11, 42분) 에서 기본 0.6 이 강의 30초 창 5개를 흔적 없이 지웠다.
    # 끄면 그 판단을 cleanup 이 하고, 버린 것은 review.json 에 남는다.
    no_speech_threshold: float = 1.0

    @classmethod
    def from_config(cls, cfg) -> DecodeOptions:
        raw = cfg.get("transcribe.decode.temperature", list(TEMPERATURE_LADDER))
        temp: float | tuple[float, ...]
        temp = tuple(float(t) for t in raw) if isinstance(raw, list) else float(raw)
        return cls(
            beam_size=max(1, int(cfg.get("transcribe.decode.beam_size", 1))),
            temperature=temp,
            condition_on_previous_text=bool(
                cfg.get("transcribe.decode.condition_on_previous_text", False)
            ),
            initial_prompt=build_prompt(
                str(cfg.get("transcribe.decode.initial_prompt", "") or ""),
                str(cfg.get("transcribe.decode.term_file", "") or ""),
            ),
            no_speech_threshold=float(cfg.get("transcribe.decode.no_speech_threshold", 1.0)),
        )

    def as_meta(self) -> dict[str, Any]:
        """어떤 설정으로 뽑은 전사인지 결과 파일에 남긴다(재현성)."""
        return {
            "beam_size": self.beam_size,
            "temperature": (list(self.temperature)
                            if isinstance(self.temperature, tuple) else self.temperature),
            "condition_on_previous_text": self.condition_on_previous_text,
            "initial_prompt_chars": len(self.initial_prompt),
            "no_speech_threshold": self.no_speech_threshold,
        }


@dataclass
class VadOptions:
    """faster-whisper 내부 Silero VAD 파라미터."""

    min_silence_ms: int = 800
    speech_pad_ms: int = 300
    min_speech_ms: int = 500
    threshold: float = 0.5
    # VAD 상태를 이 간격(초)마다 새로 시작합니다. 0 이면 faster-whisper 기본
    # (파일 끝까지 상태를 이어 감). 이유는 vadreset.py 머리말 — 실제 강의에서
    # 상태가 '말소리 없음' 에 고정돼 41분 중 41분이 버려졌습니다.
    reset_s: float = 30.0

    @classmethod
    def from_config(cls, cfg) -> VadOptions:
        return cls(
            min_silence_ms=max(0, int(cfg.get("transcribe.vad.min_silence_ms", 800))),
            speech_pad_ms=max(0, int(cfg.get("transcribe.vad.speech_pad_ms", 300))),
            min_speech_ms=max(0, int(cfg.get("transcribe.vad.min_speech_ms", 500))),
            threshold=float(cfg.get("transcribe.vad.threshold", 0.5)),
            reset_s=max(0.0, float(cfg.get("transcribe.vad.reset_s", 30))),
        )

    def as_parameters(self) -> dict[str, Any]:
        return {
            "min_silence_duration_ms": self.min_silence_ms,
            "speech_pad_ms": self.speech_pad_ms,
            "min_speech_duration_ms": self.min_speech_ms,
            "threshold": self.threshold,
        }

    def as_meta(self) -> dict[str, Any]:
        # reset_s 는 faster-whisper 의 VadOptions 인자가 아니라 as_parameters 에
        # 넣으면 안 됩니다(모델이 모르는 키로 실패). 기록용으로만 합칩니다.
        return {**self.as_parameters(), "state_reset_s": self.reset_s}


def build_prompt(prompt: str, term_file: str = "", *, limit: int = PROMPT_MAX_CHARS) -> str:
    """강의 용어 목록을 initial_prompt 로 만든다.

    자료의 경고를 그대로 반영한다 — 긴 문장을 넣지 말고 **반복되는 용어와 표기 규칙만**
    넣는다. 프롬프트가 길면 모델이 그 문장을 따라 쓰기 시작한다(그 자체가 환각이 된다).
    그래서 limit 를 넘기면 자른다.
    """
    parts = [prompt.strip()] if prompt.strip() else []
    if term_file:
        try:
            raw = Path(term_file).read_text(encoding="utf-8")
        except OSError as exc:            # 파일이 없거나 못 읽어도 전사는 계속한다
            log.warning("강의 용어 파일을 읽지 못했습니다(프롬프트 없이 진행): %s", exc)
            raw = ""
        terms = [ln.strip() for ln in raw.splitlines()]
        terms = [t for t in terms if t and not t.startswith("#")]
        if terms:
            parts.append(", ".join(terms))
    out = " ".join(parts).strip()
    if len(out) > limit:
        out = out[:limit].rstrip(" ,")
        log.info("강의 용어 프롬프트가 길어 %d자로 잘랐습니다.", limit)
    return out


# ---------------------------------------------------------------------------
# 전사
# ---------------------------------------------------------------------------
@dataclass
class Result:
    audio: Path
    outputs: list[Path]
    seconds_audio: float
    seconds_spent: float
    language: str = ""

    @property
    def speed(self) -> float:
        return self.seconds_audio / self.seconds_spent if self.seconds_spent else 0.0


def _gained_audio(audio: Path, gain_filter: str):
    """ffmpeg 로 증폭 필터를 거친 16kHz 모노 float32 배열. 못 하면 None(원본 파일로 전사).

    임시 파일을 쓰지 않습니다 — 암호 컨테이너 안의 녹음이 평문으로 디스크에 남지 않게 메모리로만
    받습니다. 크기는 faster-whisper 가 파일을 직접 디코딩할 때와 같습니다(16kHz float32).
    """
    import subprocess

    import numpy as np

    from ..recorder.ffmpeg_util import find_ffmpeg

    try:
        exe = find_ffmpeg()
        proc = subprocess.run(
            [exe, "-nostdin", "-v", "error", "-i", str(audio), "-af", gain_filter,
             "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
            capture_output=True, check=False,
        )
    except Exception as exc:  # noqa: BLE001 — ffmpeg 가 없으면 원본으로
        log.warning("  마이크 증폭 없이 전사합니다(ffmpeg 실행 실패: %s)", exc)
        return None
    if proc.returncode != 0 or not proc.stdout:
        tail = proc.stderr.decode("utf-8", "replace").strip()[-300:]
        log.warning("  마이크 증폭 없이 전사합니다(ffmpeg 코드 %s: %s)", proc.returncode, tail)
        return None
    log.info("  마이크 트랙 자동 증폭 후 전사: %s", gain_filter)
    return np.frombuffer(proc.stdout, dtype="<f4")


def transcribe_file(
    audio: Path,
    out_stem: Path,
    *,
    spec: EngineSpec,
    language: str = "ko",
    output_formats: tuple[str, ...] = ("txt", "srt"),
    vad_filter: bool = True,
    model=None,
    header: str = "",
    cleaner: Cleaner | None = None,
    perf: Profile | None = None,
    device: str = "cpu",
    decode: DecodeOptions | None = None,
    vad: VadOptions | None = None,
    review_max: int = 200,
    gain_filter: str = "",
) -> Result:
    """오디오 하나를 전사해 결과 파일들을 씁니다.

    gain_filter: 마이크 쪽 트랙이면 녹화 영상과 같은 자동 증폭 필터(recorder/autogain.py).
      녹음 WAV 는 증폭 전 원본이라, 조용한 강의실 마이크(-79 dBFS)는 Whisper 의 VAD 가 말소리를
      통째로 버렸습니다(2026-12-15 실측: 18초 중 0초 → 증폭하면 17.8초).
    """
    audio = Path(audio)
    if not audio.exists():
        raise FileNotFoundError(audio)

    model = model or spec.load()
    started = time.time()
    log.info("전사 시작: %s", audio.name)

    decode = decode or DecodeOptions()
    vad = vad or VadOptions()
    candidates = parse_language(language)
    log.info("  언어: %s", describe_language(candidates))
    if vad_filter:
        vadreset.install(vad.reset_s)
    source = _gained_audio(audio, gain_filter) if gain_filter else None
    segments_iter, info = model.transcribe(
        source if source is not None else str(audio),
        language=whisper_argument(candidates),
        vad_filter=vad_filter,
        vad_parameters=vad.as_parameters() if vad_filter else None,
        beam_size=decode.beam_size,
        temperature=decode.temperature,
        word_timestamps="json" in output_formats,
        condition_on_previous_text=decode.condition_on_previous_text,
        initial_prompt=decode.initial_prompt or None,
        no_speech_threshold=decode.no_speech_threshold,
    )

    cleaner = cleaner or Cleaner()
    segments: list[formats.Segment] = []
    # 버린 구간. 자료의 요구: 의심 결과는 삭제하지 말고 '검토 필요' 로 따로 남긴다.
    # 예전에는 DEBUG 로그로만 흘러가 뒤에 확인할 길이 없었다.
    dropped: list[dict[str, Any]] = []
    last_report = time.time()
    for seg in segments_iter:
        nsp = getattr(seg, "no_speech_prob", None)
        lp = getattr(seg, "avg_logprob", None)
        drop, reason = cleaner.should_drop(seg.text, nsp, lp)
        if drop:
            log.debug("[%.0fs] 제거(%s): %s", seg.start, reason, seg.text.strip()[:50])
            if len(dropped) < max(0, review_max):
                dropped.append({
                    "start": round(float(seg.start), 3),
                    "end": round(float(seg.end), 3),
                    "text": seg.text.strip(),
                    "reason": reason,
                    "no_speech_prob": round(nsp, 3) if nsp is not None else None,
                    "avg_logprob": round(lp, 3) if lp is not None else None,
                })
            continue
        words = []
        if getattr(seg, "words", None):
            words = [{"start": w.start, "end": w.end, "word": w.word} for w in seg.words]
        segments.append(formats.Segment(
            seg.start, seg.end, seg.text.strip(), words,
            no_speech_prob=round(nsp, 3) if nsp is not None else None,
            avg_logprob=round(lp, 3) if lp is not None else None,
        ))
        # 긴 파일에서 멈춘 것처럼 보이지 않도록 진행 상황을 찍습니다.
        if time.time() - last_report > 30:
            log.info("  ... %.0f분 지점까지 전사", seg.end / 60)
            last_report = time.time()
    cleaner.report(audio.name)

    if perf is not None:
        perf.record(
            float(getattr(info, "duration", 0.0) or 0.0),
            time.time() - started, spec.model, device,
        )

    spent = time.time() - started
    audio_seconds = float(getattr(info, "duration", 0.0) or 0.0)
    detected = restrict_language(info, candidates)

    out_stem = Path(out_stem)
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    meta = {
        "source": str(audio),
        "model": spec.model,
        "language": detected.code,
        "language_probability": round(detected.probability, 3),
        "language_candidates": list(candidates),
        "audio_seconds": audio_seconds,
        "transcribed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "elapsed_seconds": round(spent, 1),
        # 어떤 설정으로 뽑은 전사인지 남긴다 — 자료가 재현성을 위해 '버전과 실행 환경
        # 고정' 을 강조한다. 설정을 바꿔 비교하려면 결과 파일에 설정이 있어야 한다.
        "decode": decode.as_meta(),
        "vad": vad.as_meta() if vad_filter else None,
        "cleanup": {
            "kept": cleaner.stats.kept,
            "dropped": cleaner.stats.dropped,
            "dropped_phrase": cleaner.stats.dropped_phrase,
            "dropped_silence": cleaner.stats.dropped_silence,
            "dropped_repeat": cleaner.stats.dropped_repeat,
            "dropped_placeholder": cleaner.stats.dropped_placeholder,
        },
    }
    outputs = formats.write_all(out_stem, segments, output_formats, header=header, meta=meta)
    # 버린 것이 있으면 검토 파일을 쓴다(formats 설정과 무관 — 사람이 봐야 하는 자료다).
    if dropped:
        outputs.append(formats.write_review(
            Path(f"{out_stem}.review.json"), dropped, meta=meta))
        log.info("  검토 필요 %d개 구간: %s.review.json", len(dropped), Path(out_stem).name)

    log.info(
        "전사 완료: %s  (음성 %.1f분 / 소요 %.1f분 / 배속 %.1fx)",
        audio.name, audio_seconds / 60, spent / 60,
        audio_seconds / spent if spent else 0,
    )
    return Result(audio, outputs, audio_seconds, spent, detected.code)


def run_queue(cfg, layout: Layout, *, limit: int = 0,
              language: str | None = None,
              tally: dict[str, int] | None = None) -> list[Result]:
    """대기열을 비웁니다. 모델은 한 번만 로드해 재사용합니다.

    tally 를 주면 시도/성공/실패/사라진파일 을 따로 셉니다. 돌려주는
    리스트에는 **성공한 것만** 들어가서, 호출부에서는 "큐가 비어서
    0건" 과 "20건을 전부 실패해서 0건" 이 똑같이 빈 리스트로 보입니다.
    야간 무인 작업이 그대로 성공으로 기록됩니다 — upload_many 에서
    고친 것과 같은 모양입니다.
    """
    counts = tally if tally is not None else {}
    for k in ("attempted", "succeeded", "failed", "missing"):
        counts.setdefault(k, 0)
    queue = Queue(layout.state / QUEUE_FILE)
    if not len(queue):
        log.info("전사 대기열이 비어 있습니다.")
        return []

    spec = EngineSpec(
        model=str(cfg.get("transcribe.batch.model", "small")),
        device=str(cfg.get("transcribe.batch.device", "auto")),
        compute_type=str(cfg.get("transcribe.batch.compute_type", "int8")),
        cpu_threads=int(cfg.get("transcribe.batch.cpu_threads", 0)),
    )
    output_formats = tuple(cfg.get("transcribe.formats", ["txt", "srt"]))
    default_language = language or str(cfg.get("transcribe.language", "ko"))
    vad = bool(cfg.get("transcribe.batch.vad_filter", True))
    decode_opts = DecodeOptions.from_config(cfg)
    vad_opts = VadOptions.from_config(cfg)
    review_max = int(cfg.get("transcribe.cleanup.review_max", 200))
    log.info(
        "  디코딩: beam %d / temperature %s / 이전문맥 %s%s",
        decode_opts.beam_size, decode_opts.temperature,
        "전달" if decode_opts.condition_on_previous_text else "끊음",
        f" / 용어 프롬프트 {len(decode_opts.initial_prompt)}자"
        if decode_opts.initial_prompt else "",
    )

    from .engine import pick_device

    device, _compute = pick_device(spec.device)
    perf = Profile(layout.state / PROFILE_FILE)

    results: list[Result] = []
    items = list(queue.items)
    if limit:
        items = items[:limit]

    # 시작하기 전에 전체가 얼마나 걸릴지 알려 줍니다. 저사양 노트북에서
    # 3시간짜리를 medium 으로 돌리면 몇 시간이 걸리는데, 그걸 모르고
    # 시작하면 배터리로 나갔다가 중간에 꺼집니다.
    total_audio = _queue_audio_seconds(items)
    if total_audio > 0:
        log.info(
            "전사 대기 %d건, 오디오 %s — %s",
            len(items), human_duration(total_audio),
            describe_estimate(perf, total_audio, spec.model, device),
        )

    model = spec.load()

    mounted: dict = {}                   # 이번 실행에서 연 암호 컨테이너 — 끝나면 모두 해제
    try:
        return _run_items(items, queue, mounted, layout, counts, results, spec, language,
                          default_language, output_formats, vad, model, cfg, perf, device,
                          decode_opts, vad_opts, review_max)
    finally:
        from .. import vault as _vault
        for v in mounted.values():
            if v is not None:
                _vault.dismount(v)


def _vault_audio(item: dict, mounted: dict, layout: Layout) -> Path | None:
    """암호 컨테이너 안의 오디오면 열어서 지금 경로를 돌려줍니다. 못 열면 None(대기열에 남김)."""
    from .. import vault as _vault

    name = item["vault"]
    if name not in mounted:
        mounted[name] = _vault.open_by_name(layout, name)
    v = mounted[name]
    return (v.mounted_root / item.get("vault_rel", "")) if v is not None else None


def _gain_for(cfg, track: str) -> str:
    """마이크 쪽 트랙(mic·stereomix)이면 녹화 영상과 같은 자동 증폭 필터, 아니면 ""."""
    from ..recorder import autogain

    return autogain.from_config(cfg) if track in autogain.GAIN_TRACKS else ""


def _run_items(items, queue, mounted, layout, counts, results, spec, language, default_language,
               output_formats, vad, model, cfg, perf, device, decode_opts, vad_opts, review_max):
    for item in items:
        audio = Path(item["audio"])
        if item.get("vault") and not audio.exists():
            opened = _vault_audio(item, mounted, layout)
            if opened is None:
                # 컨테이너를 지금 못 엶(드라이브가 빠짐 등) — 지우지 않고 다음에. 예전 방식대로
                # '파일이 사라짐' 으로 지우면 그 수업 전사가 조용히 빠집니다.
                log.info("암호 컨테이너를 열 수 없어 다음에 전사합니다: %s", item["vault"])
                continue
            audio = opened
        if not audio.exists():
            log.warning("파일이 사라져 대기열에서 제거합니다: %s", audio)
            queue.remove(item["audio"])
            counts["missing"] += 1
            continue
        out_dir = Path(item["out_dir"])
        stem = out_dir / f"{audio.stem}"
        header = f"{item.get('label','')} / 트랙: {item.get('track','')}"
        # 과목마다 언어가 다를 수 있습니다(영어 수업 등).
        # 대기열에 적힌 값이 있으면 전역 설정보다 우선합니다.
        item_language = language or item.get("language") or default_language
        counts["attempted"] += 1
        try:
            results.append(
                transcribe_file(
                    audio, stem, spec=spec, language=item_language,
                    output_formats=output_formats, vad_filter=vad,
                    model=model, header=header,
                    # 파일마다 새로 만듭니다. 하나를 돌려쓰면 앞 파일의
                    # 마지막 문장이 다음 파일의 첫 문장과 '반복' 으로 묶입니다.
                    cleaner=cleaner_from_config(cfg),
                    perf=perf, device=device,
                    decode=decode_opts, vad=vad_opts, review_max=review_max,
                    gain_filter=_gain_for(cfg, item.get("track", "")),
                )
            )
            queue.remove(item["audio"])
            counts["succeeded"] += 1
        except Exception as exc:
            counts["failed"] += 1
            log.error("전사 실패(대기열에 남겨 둡니다): %s -> %s", audio.name, exc)

    return results


def enqueue_segment(cfg, layout: Layout, segment, label: str,
                    language: str | None = None, course=None) -> None:
    """녹화 세그먼트의 오디오를 대기열에 넣거나 바로 전사합니다."""
    if not cfg.get("transcribe.enabled", True) or not cfg.get("transcribe.batch.enabled", True):
        return

    want = str(cfg.get("transcribe.source_track", "system"))
    tracks = segment.wav_paths or {}
    targets = [(n, p) for n, p in tracks.items() if want == "both" or n == want]
    if not targets:
        log.debug("전사할 오디오 트랙이 없습니다(원하는 트랙: %s).", want)
        return

    out_dir = layout.transcript_dir(segment.started_at, course, label)
    queue = Queue(layout.state / QUEUE_FILE)
    vault_name = str(getattr(segment, "vault", "") or "")
    vault_root = getattr(segment, "vault_root", None)
    for name, path in targets:
        rel = ""
        if vault_name and vault_root is not None:
            try:
                rel = str(Path(path).relative_to(vault_root))
            except ValueError:
                rel = ""
        queue.add(Path(path), label=label, out_dir=out_dir, track=name,
                  language=language, vault=vault_name if rel else "", vault_rel=rel)

    if str(cfg.get("transcribe.batch.mode", "queue")) == "immediate":
        log.info("즉시 전사 모드입니다.")
        run_queue(cfg, layout)
