"""웹 설정 편집(admin_server/settings.py). 기존 값은 사람이 고친 것만 바뀌어야 함."""

import re
from pathlib import Path

import pytest

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

from syncnote import settings_schema as S
from syncnote.admin_server import apps
from syncnote.admin_server import settings as W

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = (ROOT / "config.example.toml").read_text(encoding="utf-8")
MINE = """# 내 메모
[general]
data_dir = "D:/x"      # 여기만 씀
[github]
owner = "me"
repo = "mine"
[eclass]
username = "0000000"
[recording.video]
fps = 7   # 느린 PC

[[recording.timetable]]
name = "가짜 수업"
"""


@pytest.fixture
def st(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(MINE, encoding="utf-8", newline="")
    (tmp_path / W.EXAMPLE).write_text(EXAMPLE, encoding="utf-8")
    s = W.SettingsStore(apps.TimetableStore(lambda: cfg), state=lambda: tmp_path / "state")
    s.cfg = cfg
    return s


def fields(d):
    return {f["key"]: f for c in d["cats"] for s in c["sections"] for f in s["fields"]}


def values(text):
    return S._leaf_values(tomllib.loads(text))


def test_reading_shows_my_values_and_marks_what_is_new(st):
    f = fields(st.read())
    assert f["recording.video.fps"]["value"] == 7 and f["recording.video.fps"]["differs"] and not f["recording.video.fps"]["new"]
    assert f["admin_server.https"]["new"] and f["recording.triggers.watch"]["fill"]
    assert st.cfg.read_text(encoding="utf-8") == MINE                      # 읽기만으로는 안 바뀜


def test_adding_new_settings_changes_nothing_that_was_there(st):
    """'모두 추가' 뒤에도 원래 줄은 글자 그대로이고, 프로그램이 읽는 값도 하나도 달라지지 않음."""
    from syncnote import config as C
    before = C._deep_merge(C.DEFAULTS, tomllib.loads(MINE))
    out = st.write({"base": st.read()["base"], "changes": {}, "fill": True})
    text = st.cfg.read_text(encoding="utf-8")
    assert C._deep_merge(C.DEFAULTS, tomllib.loads(text)) == before
    left = iter(text.splitlines())
    assert all(any(line == x for x in left) for line in MINE.splitlines())   # 순서대로 모두 남음
    new = [k for k, f in fields(out).items() if f["new"]]
    assert set(new) == {"eclass.base_url", "eclass.login_url"}             # 넣으면 동작이 달라지는 것은 남겨 둠
    assert (st.cfg.parent / "config.toml.bak").read_text(encoding="utf-8") == MINE


def test_only_the_edited_value_changes(st):
    st.write({"base": st.read()["base"], "changes": {"recording.video.fps": 10, "recording.triggers.watch_processes": ["Zoom.exe"]}, "fill": False})
    text = st.cfg.read_text(encoding="utf-8")
    assert "fps = 10  # 느린 PC" in text and "# 내 메모" in text
    a, b = values(MINE), values(text)
    assert {k for k in b if a.get(k) != b[k]} == {"recording.video.fps", "recording.triggers.watch_processes"}


def test_a_changed_example_is_reported_but_never_applied(st):
    st.read()                                                              # 기준을 잡음
    ex = st.cfg.with_name(W.EXAMPLE)
    line = re.search(r"(?m)^fps\s*=\s*(\d+)", EXAMPLE[EXAMPLE.index("[recording.video]"):])
    at = EXAMPLE.index("[recording.video]") + line.start()
    ex.write_text(EXAMPLE[:at] + "fps = 33" + EXAMPLE[at + len(line.group(0)):], encoding="utf-8")
    f = fields(st.read())["recording.video.fps"]
    assert f["changed"] and f["was"] == int(line.group(1)) and f["example"] == 33 and f["value"] == 7
    assert st.counts()["changed"] == 1
    assert not fields(st.seen())["recording.video.fps"]["changed"]         # 확인하면 사라짐
    assert st.cfg.read_text(encoding="utf-8") == MINE


@pytest.mark.parametrize(("key", "value"), [
    ("admin_server.repo", "x/y"), ("admin_server.allowed_devices", []), ("eclass.base_url", "https://evil.example"),
    ("eclass.login_url", "https://evil.example"), ("github.owner", "x"), ("update.remote", "x"), ("update.branch", "x"),
    ("remote_ops.enabled", True), ("remote_ops.allow_destructive", True), ("stream.auth", "none"), ("stream.bind", "0.0.0.0"),
    ("stream.token", "x"), ("stream.tailscale.exe", "x.exe"), ("general.data_dir", "x"), ("alfred.expect_account", "x"),
    ("activity.enabled", True), ("eclass.risky.exam", True), ("backup.home.exclude_names", []), ("incidents.repo", "x/y")])
def test_gatekeeping_settings_cannot_be_changed_from_the_web(st, key, value):
    base = st.read()["base"]
    with pytest.raises(apps.AppError) as e:
        st.describe({"base": base, "changes": {key: value}, "fill": False})      # 승인을 묻기도 전에
    assert e.value.error == "pc_only"
    with pytest.raises(apps.AppError):
        st.write({"base": base, "changes": {key: value}, "fill": False})
    assert st.cfg.read_text(encoding="utf-8") == MINE


def test_every_new_setting_with_a_telling_name_is_locked_by_itself():
    keys = [f.dotted for s in S.parse(EXAMPLE) for f in s.fields]
    risky = re.compile(r"(^|[._])(token|password|secret|url|host|owner|repo|exe|dir|path)$")
    assert not [k for k in keys if risky.search(k) and not W.pc_only(k)]
    assert W.pc_only("recording.new.some_url") and not W.pc_only("recording.video.fps")


def test_private_values_never_leave_the_pc(st):
    st.cfg.write_text(MINE + '[stream]\ntoken = "s3cret-t0ken"\n[alfred]\nexpect_account = "acc-1"\n', encoding="utf-8")
    import json
    d = st.read()
    assert not re.search(r"s3cret-t0ken|acc-1|0000000", json.dumps(d, ensure_ascii=False))
    assert fields(d)["stream.token"]["hidden"]


def test_the_summary_names_text_settings_without_their_value(st):
    s = st.describe({"base": st.read()["base"], "changes": {"general.machine_label": "우리집", "recording.video.fps": 12}, "fill": True})
    assert "recording.video.fps=12" in s and "general.machine_label" in s and "우리집" not in s and "새 설정" in s


@pytest.mark.parametrize("bad", [
    {"recording.video.fps": "10"}, {"recording.video.fps": 1.5}, {"recording.video.fps": True}, {"recording.video.fps": float("nan")},
    {"recording.triggers.watch": 1}, {"recording.triggers.watch_processes": "x"}, {"recording.triggers.watch_processes": [1]},
    {"general.machine_label": "a\x7fb"}, {"no.such": 1}, {}])
def test_wrong_values_are_refused(st, bad):
    with pytest.raises(apps.AppError) as e:
        st.write({"base": st.read()["base"], "changes": bad, "fill": False})
    assert e.value.error == "bad_value" and st.cfg.read_text(encoding="utf-8") == MINE


def test_a_value_that_would_stop_recording_is_refused_but_old_problems_do_not_block(st):
    base = st.read()["base"]
    with pytest.raises(apps.AppError) as e:
        st.write({"base": base, "changes": {"recording.container": "avi"}, "fill": False})
    assert e.value.error == "settings_invalid"
    st.cfg.write_text(MINE.replace("fps = 7", "fps = -7"), encoding="utf-8")
    d = st.read()
    assert any("recording.video.fps" in p["keys"] for p in d["problems"])
    st.write({"base": d["base"], "changes": {"general.log_retention_days": 9}, "fill": False})      # 다른 것은 고칠 수 있음


def test_a_file_changed_elsewhere_is_not_overwritten(st):
    base = st.read()["base"]
    st.cfg.write_text(MINE + "\n# 서버 PC 에서 고침\n", encoding="utf-8")
    with pytest.raises(apps.AppError) as e:
        st.write({"base": base, "changes": {"recording.video.fps": 9}, "fill": False})
    assert e.value.error == "settings_conflict" and "서버 PC 에서 고침" in st.cfg.read_text(encoding="utf-8")


def test_unreadable_lines_are_kept_and_nothing_is_filled_in_for_them(st):
    st.cfg.write_text(MINE.replace("fps = 7   # 느린 PC", 'fps = 7\npreset = "fast'), encoding="utf-8")
    d = st.read()
    assert d["broken"] and not any(f["fill"] for f in fields(d).values())
    st.write({"base": d["base"], "changes": {"recording.video.fps": 8}, "fill": False})
    text = st.cfg.read_text(encoding="utf-8")
    assert S.BROKEN_MARK + 'preset = "fast' in text and tomllib.loads(text)["recording"]["video"]["fps"] == 8


def test_no_config_yet(tmp_path):
    s = W.SettingsStore(apps.TimetableStore(lambda: tmp_path / "config.toml"), state=lambda: tmp_path)
    with pytest.raises(apps.AppError) as e:
        s.read()
    assert e.value.error == "no_config" and "error" in s.counts()


def test_the_web_cannot_pick_an_arbitrary_model_or_a_value_outside_the_list(st):
    """faster-whisper 는 Hugging Face 저장소 이름도 내려받음 — 웹에서는 알려진 모델만."""
    base = st.read()["base"]
    for key, val in (("transcribe.batch.model", "someone/any-model"), ("transcribe.realtime.model", "large-v3"),
                     ("transcribe.batch.model", "C:/models/x")):
        with pytest.raises(apps.AppError) as e:
            st.plan({"base": base, "changes": {key: val}, "fill": False})
        assert e.value.code == 400 and key in e.value.message, (key, val)
    st.plan({"base": base, "changes": {"transcribe.batch.model": "medium"}, "fill": False})
    st.plan({"base": base, "changes": {"transcribe.realtime.model": "base"}, "fill": False})


def test_the_owner_decides_in_the_config_which_models_the_web_may_pick(st):
    st.cfg.write_text(MINE + '[admin_server]\nweb_models = ["base", "medium", "me/my-korean"]\n', encoding="utf-8")
    d = st.read()
    f = fields(d)
    assert f["transcribe.batch.model"]["choices"] == ["base", "medium", "me/my-korean"]      # 화면의 고르기 칸도 같은 목록
    assert f["transcribe.realtime.model"]["choices"] == ["base"]
    st.plan({"base": d["base"], "changes": {"transcribe.batch.model": "me/my-korean"}, "fill": False})
    with pytest.raises(apps.AppError) as e:
        st.plan({"base": d["base"], "changes": {"transcribe.batch.model": "large-v3"}, "fill": False})
    assert "web_models" in e.value.message
    with pytest.raises(apps.AppError) as e:                                # 목록 자체는 웹에서 못 늘림
        st.plan({"base": d["base"], "changes": {"admin_server.web_models": ["evil/x"]}, "fill": False})
    assert e.value.error == "pc_only"


def test_an_empty_model_list_closes_the_model_on_the_web(st):
    st.cfg.write_text(MINE + "[admin_server]\nweb_models = []\n", encoding="utf-8")
    d = st.read()
    assert "web_models" in fields(d)["transcribe.batch.model"]["lock"]
    with pytest.raises(apps.AppError):
        st.plan({"base": d["base"], "changes": {"transcribe.batch.model": "small"}, "fill": False})


def test_the_openai_model_name_is_not_limited_by_the_whisper_list(st):
    st.plan({"base": st.read()["base"], "changes": {"transcribe.openai.model": "gpt-4o-transcribe"}, "fill": False})


def test_a_wrong_model_list_is_reported():
    assert any("web_models" in p for p in S.problems('[admin_server]\nweb_models = "small"\n'))


def test_the_block_switch_is_an_ordinary_setting_too(st):
    from syncnote.recorder import detect
    st.write({"base": st.read()["base"], "changes": {detect.KEY: True}, "fill": False})
    assert detect.status(st.cfg).block
