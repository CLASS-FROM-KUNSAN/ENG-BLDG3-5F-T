"""Alfred 독립 채널: 명령 구성과 설정(순수 로직). 실제 캡처/중계는 실기에서 검증."""

from __future__ import annotations

import pytest

from syncnote import config as C
from syncnote.alfred import relay as R
from syncnote.alfred.config import AlfredConfig
from syncnote.alfred.pipeline import RecordSpec, build_record_cmd, gdigrab_input


def _cfg(extra=None):
    return C.Config(data=C._deep_merge(C.DEFAULTS, extra or {}))


# -- 영상 입력 선택 -----------------------------------------------------------
def test_window_title_wins_over_region():
    args = gdigrab_input(RecordSpec(audio_device="x", window_title="Alfred", region="0,0,10,10"))
    assert args[-2:] == ["-i", "title=Alfred"]


def test_region_builds_offset_and_size():
    args = gdigrab_input(RecordSpec(audio_device="x", region="100,200,640,480"))
    assert "-offset_x" in args and args[args.index("-offset_x") + 1] == "100"
    assert args[args.index("-video_size") + 1] == "640x480"
    assert args[-2:] == ["-i", "desktop"]


def test_no_source_falls_back_to_full_desktop():
    args = gdigrab_input(RecordSpec(audio_device="x"))
    assert args[-2:] == ["-i", "desktop"]
    assert "-offset_x" not in args


def test_bad_region_is_a_clear_error():
    with pytest.raises(ValueError, match="x,y,w,h"):
        gdigrab_input(RecordSpec(audio_device="x", region="nope"))


# -- 녹화 명령 ---------------------------------------------------------------
def test_record_cmd_has_video_audio_and_segment():
    spec = RecordSpec(audio_device="CABLE Output", window_title="Alfred", fps=15, crf=28)
    cmd = build_record_cmd("ffmpeg", spec, "out_%Y%m%d.mkv", segment_sec=600)
    assert "gdigrab" in cmd and "title=Alfred" in cmd
    assert "-f" in cmd and "dshow" in cmd and "audio=CABLE Output" in cmd
    assert cmd[cmd.index("-map")] == "-map"            # 영상·오디오 둘 다 매핑
    assert "libx264" in cmd and "aac" in cmd
    i = cmd.index("segment")
    assert cmd[i - 1] == "-f"
    assert cmd[cmd.index("-segment_time") + 1] == "600"
    assert cmd[-1] == "out_%Y%m%d.mkv"


def test_record_cmd_requires_audio_device():
    with pytest.raises(ValueError, match="audio_device"):
        build_record_cmd("ffmpeg", RecordSpec(audio_device=""), "o.mkv", segment_sec=60)


# -- 클라우드(linux 에뮬레이터) backend: x11grab + pulse ----------------------
def test_linux_backend_uses_x11grab_and_pulse():
    """PC 없이 깃허브에서 녹화: Android 에뮬레이터가 그리는 X 디스플레이를 x11grab, 오디오는
    pulse. 업로드(alfred upload)는 OS 무관이므로 캡처 입력만 바뀐다. docs/ALFRED_CLOUD.md"""
    spec = RecordSpec(backend="linux", display=":99", region="0,0,720,1280")
    cmd = build_record_cmd("ffmpeg", spec, "a_%Y%m%d.mkv", segment_sec=300)
    assert "x11grab" in cmd and "gdigrab" not in cmd
    assert cmd[cmd.index("-video_size") + 1] == "720x1280"
    assert ":99+0,0" in cmd                             # 디스플레이+영역
    assert "pulse" in cmd and "dshow" not in cmd        # pulse 오디오(dshow 아님)
    assert "libx264" in cmd and "segment" in cmd        # 인코딩·조각은 동일


def test_linux_backend_audio_defaults_to_pulse_default():
    # linux 는 audio_device 를 비워도 됨(pulse default). windows 와 달리 에러 아님.
    cmd = build_record_cmd("ffmpeg", RecordSpec(backend="linux"), "a.mkv", segment_sec=60)
    assert cmd[cmd.index("pulse") + 1 : cmd.index("pulse") + 3] == ["-i", "default"]


def test_linux_backend_whole_display_when_no_region():
    cmd = build_record_cmd("ffmpeg", RecordSpec(backend="linux", display=":99"), "a.mkv", segment_sec=60)
    assert cmd[cmd.index("x11grab") : ].count("-i") >= 1 and ":99" in cmd
    assert "-video_size" not in cmd                     # 영역 없으면 디스플레이 전체


# -- Google 로그인 세션(웹뷰어) 명령 — Alfred 클라우드 녹화 -------------------
def test_cli_has_session_subcommands():
    from syncnote.alfred.__main__ import build_parser
    p = build_parser()
    for cmd in ("login", "view", "session-secret"):
        ns = p.parse_args([cmd])
        assert hasattr(ns, "func")


def test_session_to_secret_writes_base64(tmp_path):
    import base64

    from syncnote.alfred import viewer
    st = tmp_path / "alfred_session.json"
    st.write_text('{"cookies":[]}', encoding="utf-8")
    viewer.session_to_secret(state_path=st, do_set=False)      # 파일로만(gh 안 부름)
    b64 = (tmp_path / "alfred_session.json.b64").read_text(encoding="ascii")
    assert base64.b64decode(b64) == st.read_bytes()            # 왕복 일치


def test_session_to_secret_requires_a_saved_session(tmp_path):
    from syncnote.alfred import viewer
    with pytest.raises(FileNotFoundError):
        viewer.session_to_secret(state_path=tmp_path / "nope.json", do_set=False)


# -- 중계 명령(강의 /live 와 분리된 mount) ------------------------------------
def test_relay_cmd_targets_separate_mount_and_vbcable():
    ac = AlfredConfig.from_cfg(_cfg({"alfred": {"audio_device": "CABLE Output",
                                                "relay_mount": "/alfred"}}))
    cmd = R.build_relay_cmd(ac, _cfg(), secret="pw", exe="ffmpeg")
    joined = " ".join(cmd)
    # 입력 형식은 OS 마다 다릅니다(Windows dshow 'audio=CABLE Output' vs Linux pulse
    # 'CABLE Output'). 장치 이름만 OS 무관하게 확인합니다.
    assert "CABLE Output" in joined
    assert joined.rstrip().endswith("/alfred")          # 강의 /live 아님
    assert "source:pw@" in joined                       # icecast 소스 인증
    assert "libmp3lame" in cmd


# -- 설정 기본값 -------------------------------------------------------------
def test_config_defaults_and_github_fallback():
    ac = AlfredConfig.from_cfg(_cfg({"github": {"owner": "o", "repo": "r"}}))
    assert ac.tag_prefix == "alfred"
    assert (ac.owner, ac.repo) == ("o", "r")            # alfred.owner/repo 비면 github 로
    assert ac.relay_mount == "/alfred"
    ac2 = AlfredConfig.from_cfg(_cfg({"alfred": {"owner": "x", "repo": "y"}}))
    assert (ac2.owner, ac2.repo) == ("x", "y")          # 전용 레포 우선
