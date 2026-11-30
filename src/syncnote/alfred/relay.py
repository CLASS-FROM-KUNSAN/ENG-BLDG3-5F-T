"""Alfred 오디오를 icecast 의 **다른 mount(/alfred)** 로 따로 중계.

강의 중계(stream/*)와 같은 엔진(stream.capture)을 재사용하되, mount 만 분리해 '다른
트랙·다른 경로' 로 내보냅니다. 영상이 아니라 오디오 트랙 중계입니다(icecast 는 오디오
서버). 영상까지 원격으로 보려면 Alfred 앱/웹 뷰어를 그대로 쓰면 됩니다.
"""

from __future__ import annotations

from ..logging_setup import get as get_logger
from ..recorder.ffmpeg_util import find_ffmpeg
from ..stream import capture as C

log = get_logger("alfred.relay")


def build_relay_cmd(ac, cfg, *, secret: str, exe: str | None = None) -> list[str]:
    """VB-CABLE(dshow) -> icecast://.../alfred 명령. secret 은 icecast 소스 비밀번호."""
    exe = exe or find_ffmpeg()
    spec = C.EncodeSpec(codec=ac.relay_codec, bitrate_kbps=ac.relay_bitrate_kbps)
    input_args = C.ffmpeg_input_args(source="ffmpeg", device=ac.spec.audio_device)
    url = C.icecast_url(
        host=str(cfg.get("stream.icecast.host", "127.0.0.1")),
        port=int(cfg.get("stream.icecast.port", 8000)),
        mount=ac.relay_mount,                       # 강의 /live 와 분리
        user=str(cfg.get("stream.icecast.user", "source")),
        password=secret,
    )
    content_type = "audio/mpeg" if ac.relay_codec == "mp3" else "audio/aac"
    return C.build_ffmpeg(spec, exe=exe, input_args=input_args, output=url,
                          content_type=content_type)


def start_relay(ac, cfg, *, secret: str) -> C.Encoder:
    """중계 인코더를 띄웁니다(ffmpeg 가 dshow 를 직접 열고 icecast 로 바로 밈)."""
    enc = C.Encoder(build_relay_cmd(ac, cfg, secret=secret))
    enc.start()
    log.info("Alfred 중계 시작 -> icecast mount %s", ac.relay_mount)
    return enc
