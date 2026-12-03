"""alfred.* 설정을 읽어 독립 파이프라인 값으로. 강의 녹화 설정은 안 건드립니다."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .pipeline import RecordSpec


@dataclass
class AlfredConfig:
    enabled: bool
    spec: RecordSpec
    segment_minutes: float
    # 업로드
    tag_prefix: str
    owner: str
    repo: str
    # 중계(icecast)
    relay_enabled: bool
    relay_mount: str
    relay_bitrate_kbps: int
    relay_codec: str
    # 신원 검증 게이트(엉뚱한 카메라 수집 방지) — 정확 일치. 비우면 그 항목은 검사 안 함.
    # 레포에 PII 를 커밋하지 않도록 CI 에선 환경변수(ALFRED_EXPECT_ACCOUNT/DEVICE)로 덮습니다.
    expect_account: str
    expect_device: str

    @classmethod
    def from_cfg(cls, cfg) -> AlfredConfig:
        g = cfg.get
        return cls(
            enabled=bool(g("alfred.enabled", False)),
            spec=RecordSpec(
                audio_device=str(g("alfred.audio_device", "")),
                window_title=str(g("alfred.window_title", "")),
                region=str(g("alfred.region", "")),
                fps=int(g("alfred.fps", 15)),
                crf=int(g("alfred.video_crf", 28)),
                audio_bitrate_kbps=int(g("alfred.audio_bitrate_kbps", 128)),
                # backend: "windows"(PC 뷰어 gdigrab+dshow) | "linux"(클라우드 에뮬레이터
                # x11grab+pulse). 깃허브에서 PC 없이 녹화할 때 linux (docs/ALFRED_CLOUD.md).
                backend=str(g("alfred.backend", "windows")),
                display=str(g("alfred.display", ":0")),
            ),
            segment_minutes=float(g("alfred.segment_minutes", 10)),
            tag_prefix=str(g("alfred.tag_prefix", "alfred")),
            # 비우면 강의와 같은 github 레포로(전용 레포를 쓰려면 여기만 채우면 됨)
            owner=str(g("alfred.owner", "") or g("github.owner", "")),
            repo=str(g("alfred.repo", "") or g("github.repo", "")),
            relay_enabled=bool(g("alfred.relay_enabled", True)),
            relay_mount=str(g("alfred.relay_mount", "/alfred")),
            relay_bitrate_kbps=int(g("alfred.relay_bitrate_kbps", 96)),
            relay_codec=str(g("alfred.relay_codec", "mp3")),
            expect_account=str(g("alfred.expect_account", "")),
            expect_device=str(g("alfred.expect_device", "")),
        )


def alfred_dir(layout) -> Path:
    """녹화 조각이 쌓이는 전용 폴더(강의 recordings 와 분리)."""
    d = Path(layout.recordings).parent / "alfred"
    d.mkdir(parents=True, exist_ok=True)
    return d
