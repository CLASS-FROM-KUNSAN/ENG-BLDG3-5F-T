"""합치기가 실패한 세그먼트를 '따로따로' 올리기 위한 기록.

왜: 실기 GYM-2F 는 12-01~12-09 디스크가 가득 차 합치기(mux)가 수십 번 실패했습니다.
예전에는 그때
  - 반쯤 쓰인 합친 파일이 정상 이름으로 남아 녹화인 것처럼 올라갔고(47초·소리 없음),
  - 원본 화면 파일은 .work 에 남아 아무도 올리지 않았고(지킴이도 .work 는 건너뜀),
  - 전사가 꺼져 있으면 소리 WAV 는 그대로 지워졌습니다.

이제 합치기가 실패하면 원본을 그대로 올립니다:
  <세그먼트>.video.mkv   화면 원본(이미 인코딩된 것 — 옮기기만, 디스크 추가 사용 없음)
  audio/<세그먼트>.<트랙>.wav   소리 원본(WAV 그대로 — 사용자 결정)
  <세그먼트>.tracks.json   맞춰 합치는 데 필요한 정보(이 파일을 마지막에 올립니다)

합치기는 PC 가 다시 하지 않습니다 — PC 는 디스크가 모자라 실패한 것이므로. 저장소 쪽
GitHub Actions(.github/workflows/merge-tracks.yml)가 tracks.json 을 보고 합쳐서 원래
이름(<세그먼트>.mkv)으로 같은 릴리스에 올립니다(사용자 결정). tracks.json 이 '다 올라갔다'
는 표시이므로 반드시 다른 파일보다 나중에 올립니다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..logging_setup import get as get_logger

log = get_logger("recorder.separate")

SUFFIX = ".tracks.json"
VERSION = 1


def tracks_path(merged: Path) -> Path:
    merged = Path(merged)
    return merged.with_name(merged.stem + SUFFIX)


def _file_info(path: Path, started_at: float, name: str | None = None) -> dict:
    from ..state import sha256_file

    d = {"file": path.name, "started_at": started_at, "size": path.stat().st_size,
         "sha256": sha256_file(path)}
    if name is not None:
        d["name"] = name
    return d


def write_tracks(merged: Path, video: tuple[Path, float] | None,
                 audio: list[tuple[str, Path, float]], *, layout: str, meta=None,
                 segment_index: int = 1, ended_at: float | None = None,
                 mic_gain_filter: str = "", reason: str = "",
                 extra_tags: dict | None = None) -> Path:
    """merged(원래 합쳐졌어야 할 파일) 옆에 <이름>.tracks.json 을 씁니다."""
    data = {
        "version": VERSION,
        "merged_name": Path(merged).name,
        "video": _file_info(video[0], video[1]) if video else None,
        "tracks": [_file_info(p, s, n) for n, p, s in audio],
        "layout": layout,
        "meta": meta.to_state() if meta is not None else None,
        "segment_index": segment_index,
        "ended_at": ended_at,
        "mic_gain_filter": mic_gain_filter,
        "reason": reason[:500],
        # 합친 파일에 붙일 태그(암호 컨테이너 정보 등 — 저장소 쪽 합치기가 그대로 붙임)
        "extra_tags": dict(extra_tags or {}),
    }
    p = tracks_path(merged)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    log.warning("합치기 실패 — 원본을 따로 올리고 저장소 쪽에서 합칩니다: %s", p.name)
    return p


def read_tracks(path_or_bytes) -> dict:
    raw = path_or_bytes if isinstance(path_or_bytes, (bytes, str)) else Path(path_or_bytes).read_bytes()
    d = json.loads(raw)
    if int(d.get("version", 0)) != VERSION:
        raise ValueError(f"tracks.json 버전이 다릅니다: {d.get('version')}")
    return d


@dataclass
class FallbackFiles:
    """세그먼트에서 따로 올릴 파일들 — 올리는 순서대로(tracks.json 이 맨 뒤)."""
    media: list[Path]
    notes: list[Path]

    @property
    def ordered(self) -> list[Path]:
        seen: set[Path] = set()
        out: list[Path] = []
        for p in [*self.media, *self.notes]:
            if p not in seen:
                seen.add(p)
                out.append(p)
        return out
