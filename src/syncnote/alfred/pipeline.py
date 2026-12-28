"""Alfred 독립 채널의 ffmpeg 명령 구성(순수 함수 — 테스트 가능).

실행(프로세스 띄우기)은 __main__ 에서, 중계는 stream.capture 를 재사용합니다.
여기서는 '무슨 명령을 돌릴지' 만 만듭니다. 실기(VB-CABLE·Alfred 뷰어·icecast)가
없으면 실제 캡처는 검증할 수 없으므로, 명령을 투명하게 만들고 --print-cmd 로
운영자가 실기에서 그대로 확인·시험할 수 있게 합니다.

backend:
  "windows" : PC 의 Alfred 뷰어 창을 gdigrab(영상) + VB-CABLE 를 dshow(오디오)로. (기존 실기)
  "linux"   : 클라우드(GitHub Actions)의 Android **에뮬레이터**가 그리는 X 디스플레이를
              x11grab(영상) + 에뮬레이터 오디오를 pulse 로. PC 없이 깃허브에서 녹화하기 위함
              (docs/ALFRED_CLOUD.md). 업로드는 OS 와 무관하게 alfred upload 가 그대로 씁니다.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RecordSpec:
    audio_device: str = ""                 # windows: dshow 장치(VB-CABLE Output) / linux: pulse source(없으면 default)
    window_title: str = ""                 # windows: Alfred 뷰어 창 제목(gdigrab -i title=)
    region: str = ""                       # "x,y,w,h" (창 제목 대신 화면/디스플레이 영역)
    fps: int = 15
    crf: int = 28
    preset: str = "veryfast"
    audio_bitrate_kbps: int = 128
    backend: str = "windows"               # "windows"(gdigrab+dshow) | "linux"(x11grab+pulse, 클라우드 에뮬레이터)
    display: str = ":0"                     # linux: 에뮬레이터가 그리는 X 디스플레이(예 :0 / :99)


def gdigrab_input(spec: RecordSpec) -> list[str]:
    """Windows: Alfred 뷰어 영상을 어디서 따올지. 창 제목이 있으면 그 창, 없으면 영역/바탕화면."""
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


def x11grab_input(spec: RecordSpec) -> list[str]:
    """Linux(클라우드 에뮬레이터): Android 에뮬레이터가 그리는 X 디스플레이를 캡처.

    region 'x,y,w,h' 면 그 영역(display+x,y)만, 없으면 디스플레이 전체. 창 제목 캡처는
    리눅스 x11grab 에 없으므로(윈도우 전용), 에뮬레이터는 전용 디스플레이(예 :99)를 쓰고
    display/region 으로 영역을 고릅니다.
    """
    base = ["-f", "x11grab", "-draw_mouse", "0", "-framerate", str(int(spec.fps))]
    if spec.region:
        try:
            x, y, w, h = (int(v) for v in spec.region.split(","))
        except ValueError as exc:
            raise ValueError(f"alfred.region 은 'x,y,w,h' 여야 합니다: {spec.region!r}") from exc
        return [*base, "-video_size", f"{w}x{h}", "-i", f"{spec.display}+{x},{y}"]
    return [*base, "-i", spec.display]


def video_input(spec: RecordSpec) -> list[str]:
    return x11grab_input(spec) if spec.backend == "linux" else gdigrab_input(spec)


def audio_input(spec: RecordSpec) -> list[str]:
    if spec.backend == "linux":
        return ["-f", "pulse", "-i", spec.audio_device or "default"]
    return ["-f", "dshow", "-i", f"audio={spec.audio_device}"]


def build_record_cmd(exe: str, spec: RecordSpec, out_pattern: str, *, segment_sec: int) -> list[str]:
    """Alfred 뷰어(영상) + 오디오 -> 조각 mkv. backend 로 windows/linux 입력을 가릅니다.

    조각을 segment muxer 로 바로 끊어 중간에 꺼져도 직전 조각까지는 남습니다. out_pattern 은
    strftime 패턴(예: alfred_%Y%m%d_%H%M%S.mkv). windows 는 audio_device(VB-CABLE)가 필수,
    linux 는 비우면 pulse default 를 씁니다.
    """
    if spec.backend != "linux" and not spec.audio_device:
        raise ValueError("alfred.audio_device(VB-CABLE Output)가 필요합니다.")
    return [
        exe, "-hide_banner", "-loglevel", "warning", "-y",
        *video_input(spec),
        *audio_input(spec),
        "-map", "0:v", "-map", "1:a",
        "-c:v", "libx264", "-preset", spec.preset, "-crf", str(int(spec.crf)), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", f"{int(spec.audio_bitrate_kbps)}k",
        "-f", "segment", "-segment_time", str(int(segment_sec)),
        "-segment_format", "matroska", "-reset_timestamps", "1", "-strftime", "1",
        out_pattern,
    ]
