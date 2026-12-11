"""합친 녹화 파일 '안' 이 기대한 대로인지 — 이상하면 GitHub 이슈(incident)로만 올립니다.

왜: 지킴이의 검사(verify_media)는 '끝까지 풀리는가' 만 봅니다. 실기 GYM-2F 12-08 에는
30분짜리 수업이 **소리 트랙 없이** 정상으로 올라갔고, 12-09 에는 30분 세그먼트가 63초·47초로
끝났는데 아무것도 알리지 않았습니다.

여기서 보는 것(ffprobe):
  - 화면을 녹화했는데 영상 트랙이 없음            REC.FILE.NO_VIDEO
  - 소리를 녹음했는데 소리 트랙이 없음            REC.FILE.NO_AUDIO
  - 소리 트랙 수가 설정(track_layout)과 다름      REC.FILE.TRACKS
  - 실제로 녹화한 시간보다 파일이 많이 짧음        REC.FILE.SHORT
  - 수업 제목 태그가 없음                         REC.FILE.NO_TAGS
  - 화면과 소리의 시작이 30초 넘게 어긋남           REC.FILE.OFFSET
원칙(사용자 결정): 화면에 알림을 띄우지 않고 GitHub 이슈로 올립니다. 업로드·다음 단계는
어떤 경우에도 막지 않습니다 — 이 모듈은 예외를 밖으로 내보내지 않습니다.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..logging_setup import get as get_logger

log = get_logger("recorder.media_check")

SHORT_RATIO = 0.8          # 녹화한 시간의 80% 보다 짧으면
SHORT_SLACK_S = 30.0       # 그리고 30초 넘게 모자라면(짧은 세그먼트의 오차는 봐줌)
OFFSET_LIMIT_S = 30.0


@dataclass
class Expect:
    video: bool                 # 화면 트랙이 있어야 함
    audio_tracks: int           # 소리 트랙 수(0 = 소리 없음이 맞음, -1 = 세지 않음)
    seconds: float | None       # 실제로 녹화한 시간(벽시계). 모르면 None
    title: bool = False         # 수업 제목 태그가 있어야 함


def expected_audio_tracks(n_inputs: int, layout: str) -> int:
    """mux() 가 만드는 소리 트랙 수와 같은 규칙."""
    if n_inputs <= 0:
        return 0
    want_mix = layout in {"mixed", "both"} and n_inputs >= 2
    want_separate = layout in {"separate", "both"} or n_inputs < 2
    return (n_inputs if want_separate else 0) + (1 if want_mix else 0)


def probe(path: Path) -> dict | None:
    from .ffmpeg_util import find_ffprobe

    exe = find_ffprobe()
    if not exe:
        return None
    r = subprocess.run([exe, "-v", "error", "-show_entries",
                        "format=duration:format_tags=title:stream=codec_type,start_time,duration",
                        "-of", "json", str(path)], capture_output=True, timeout=60)
    if r.returncode != 0:
        return None
    return json.loads(r.stdout.decode("utf-8", "replace") or "{}")


def problems(info: dict, expect: Expect) -> list[tuple[str, str]]:
    streams = info.get("streams") or []
    video = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    out: list[tuple[str, str]] = []
    if expect.video and not video:
        out.append(("REC.FILE.NO_VIDEO", "화면을 녹화했는데 파일에 영상 트랙이 없습니다"))
    if expect.audio_tracks > 0 and not audio:
        out.append(("REC.FILE.NO_AUDIO", f"소리 {expect.audio_tracks}트랙을 녹음했는데 파일에 소리 트랙이 없습니다"))
    elif expect.audio_tracks > 0 and len(audio) != expect.audio_tracks:
        out.append(("REC.FILE.TRACKS", f"소리 트랙이 {len(audio)}개입니다(기대 {expect.audio_tracks}개)"))
    try:
        dur = float((info.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    if expect.seconds and expect.seconds > 0:
        short_by = expect.seconds - dur
        if dur < expect.seconds * SHORT_RATIO and short_by > SHORT_SLACK_S:
            out.append(("REC.FILE.SHORT",
                        f"파일 길이 {dur:.0f}초 — 실제로 녹화한 {expect.seconds:.0f}초보다 {short_by:.0f}초 짧습니다"))
    if expect.title and not ((info.get("format") or {}).get("tags") or {}).get("title"):
        out.append(("REC.FILE.NO_TAGS", "수업 제목 태그가 없습니다"))
    starts = {}
    for kind, group in (("video", video), ("audio", audio)):
        vals = []
        for s in group:
            try:
                vals.append(float(s.get("start_time")))
            except (TypeError, ValueError):
                continue
        if vals:
            starts[kind] = min(vals)
    if len(starts) == 2 and abs(starts["video"] - starts["audio"]) > OFFSET_LIMIT_S:
        out.append(("REC.FILE.OFFSET",
                    f"화면과 소리의 시작이 {abs(starts['video'] - starts['audio']):.0f}초 어긋납니다"))
    return out


def check_and_report(path: Path, expect: Expect, *, where: str = "") -> list[tuple[str, str]]:
    """검사하고, 문제마다 incident 로 남깁니다(→ GitHub 이슈). 절대 예외를 내보내지 않습니다."""
    try:
        info = probe(Path(path))
        if info is None:
            return []                       # ffprobe 가 없거나 못 읽음 — 지킴이 검사가 따로 봄
        found = problems(info, expect)
        for code, msg in found:
            log.warning("녹화 파일 점검%s: %s — %s", f"({where})" if where else "", Path(path).name, msg,
                        extra={"incident": code})
        return found
    except Exception as exc:  # noqa: BLE001 — 점검이 녹화·업로드를 방해하면 안 됨
        log.debug("녹화 파일 점검 생략(%s): %s", Path(path).name, exc)
        return []
