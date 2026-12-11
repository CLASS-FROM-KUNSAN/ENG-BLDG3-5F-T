"""전사 결과를 txt / srt / vtt / json 으로 씁니다."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[dict[str, Any]] = field(default_factory=list)
    # 모델이 준 신뢰도 신호. 나중에 임계값이 맞았는지 따지려면 결과 파일에 남아 있어야
    # 합니다(예전에는 로그에만 있어서, 전사 파일만 보고는 판단할 수 없었습니다).
    no_speech_prob: float | None = None
    avg_logprob: float | None = None
    # "confirmed" = 확정. 버린 구간은 이 파일이 아니라 <파일>.review.json 으로 갑니다.
    status: str = "confirmed"


def _timestamp(seconds: float, *, comma: bool = True) -> str:
    if seconds < 0:
        seconds = 0.0
    ms = int(round(seconds * 1000))
    hours, ms = divmod(ms, 3_600_000)
    minutes, ms = divmod(ms, 60_000)
    secs, ms = divmod(ms, 1000)
    sep = "," if comma else "."
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{sep}{ms:03d}"


def write_txt(path: Path, segments: Iterable[Segment], *, header: str = "") -> Path:
    lines = [header.rstrip(), ""] if header else []
    lines += [s.text.strip() for s in segments if s.text.strip()]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Path(path)


def write_srt(path: Path, segments: Iterable[Segment]) -> Path:
    out = []
    for i, seg in enumerate(segments, 1):
        if not seg.text.strip():
            continue
        out.append(str(i))
        out.append(f"{_timestamp(seg.start)} --> {_timestamp(seg.end)}")
        out.append(seg.text.strip())
        out.append("")
    Path(path).write_text("\n".join(out), encoding="utf-8")
    return Path(path)


def write_vtt(path: Path, segments: Iterable[Segment]) -> Path:
    out = ["WEBVTT", ""]
    for seg in segments:
        if not seg.text.strip():
            continue
        out.append(f"{_timestamp(seg.start, comma=False)} --> {_timestamp(seg.end, comma=False)}")
        out.append(seg.text.strip())
        out.append("")
    Path(path).write_text("\n".join(out), encoding="utf-8")
    return Path(path)


def write_json(path: Path, segments: Iterable[Segment], *, meta: dict | None = None) -> Path:
    payload = {"meta": meta or {}, "segments": [asdict(s) for s in segments]}
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return Path(path)


def write_review(path: Path, dropped: Iterable[dict], *, meta: dict | None = None) -> Path:
    """버린 구간을 '검토 필요' 로 남깁니다.

    조사 자료(docs/research/03-whisper-korean.md)의 요구: 의심 결과는 **삭제하지 말고**
    검토 상태로 따로 저장한다. 예전에는 버린 구간이 DEBUG 로그로만 흘러가, 전사가
    환각을 지운 것인지 교수의 실제 말을 지운 것인지 뒤에 확인할 길이 없었습니다.
    """
    rows = list(dropped)
    payload = {"meta": meta or {}, "dropped": rows}
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return Path(path)


WRITERS = {"txt": write_txt, "srt": write_srt, "vtt": write_vtt, "json": write_json}


def write_all(stem: Path, segments: list[Segment], formats: Iterable[str],
              *, header: str = "", meta: dict | None = None) -> list[Path]:
    written = []
    for fmt in formats:
        writer = WRITERS.get(fmt)
        if writer is None:
            continue
        target = Path(f"{stem}.{fmt}")
        if fmt == "txt":
            written.append(write_txt(target, segments, header=header))
        elif fmt == "json":
            written.append(write_json(target, segments, meta=meta))
        else:
            written.append(writer(target, segments))
    return written
