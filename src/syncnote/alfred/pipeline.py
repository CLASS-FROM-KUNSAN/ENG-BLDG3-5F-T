"""Alfred 독립 채널의 ffmpeg 명령 구성(순수 함수 — 테스트 가능).

실행(프로세스 띄우기)은 __main__ 에서, 중계는 stream.capture 를 재사용합니다.
여기서는 '무슨 명령을 돌릴지' 만 만듭니다. 실기(VB-CABLE·Alfred 뷰어·icecast)가
없으면 실제 캡처는 검증할 수 없으므로, 명령을 투명하게 만들고 --print-cmd 로
운영자가 실기에서 그대로 확인·시험할 수 있게 합니다.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RecordSpec:
    audio_device: str                      # dshow 오디오 장치(VB-CABLE Output)
    window_title: str = ""                 # Alfred 뷰어 창 제목(gdigrab -i title=)
    region: str = ""                       # "x,y,w,h" (창 제목 대신 화면 영역)
    fps: int = 15
    crf: int = 28
    preset: str = "veryfast"
    audio_bitrate_kbps: int = 128


def gdigrab_input(spec: RecordSpec) -> list[str]:
    """Alfred 뷰어 영상을 어디서 따올지. 창 제목이 있으면 그 창, 없으면 영역/바탕화면.

    창 하나가 화면보다 좁으니 window_title 을 우선합니다(강의 녹화 recorder/video 와
    같은 규칙). region 은 'x,y,w,h'.
    """
    base = ["-f", "gdigrab", "-framerate", str(int(spec.fps))]
    if spec.window_title:
        return [*base, "-i", f"title={spec.window_title}"]
    if spec.region:
        try:
            x, y, w, h = (int(v) for v in spec.region.split(","))
        except ValueError as exc:
            raise ValueError(f"alfred.region 은 'x,y,w,h' 여야 합니다: {spec.region!r}") from exc
        return [*base, "-offset_x", str(x), "-offset_y", str(y),
                "-video_size", f"{w}x{h}", "-i", "desktop"]
    return [*base, "-i", "desktop"]        # 전체 바탕화면(마지막 수단)


def build_record_cmd(exe: str, spec: RecordSpec, out_pattern: str, *, segment_sec: int) -> list[str]:
    """Alfred 뷰어(영상) + VB-CABLE(오디오) -> 조각 mkv.

    강의 녹화와 달리 조각을 segment muxer 로 바로 끊어, 중간에 꺼져도 직전 조각까지는
    남게 합니다(강의 recorder 의 세그먼트 개념을 아주 단순화한 형태). out_pattern 은
    strftime 패턴(예: alfred_%Y%m%d_%H%M%S.mkv).
    """
    if not spec.audio_device:
        raise ValueError("alfred.audio_device(VB-CABLE Output)가 필요합니다.")
    return [
        exe, "-hide_banner", "-loglevel", "warning", "-y",
        *gdigrab_input(spec),
        "-f", "dshow", "-i", f"audio={spec.audio_device}",
        "-map", "0:v", "-map", "1:a",
        "-c:v", "libx264", "-preset", spec.preset, "-crf", str(int(spec.crf)), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", f"{int(spec.audio_bitrate_kbps)}k",
        "-f", "segment", "-segment_time", str(int(segment_sec)),
        "-segment_format", "matroska", "-reset_timestamps", "1", "-strftime", "1",
        out_pattern,
    ]
