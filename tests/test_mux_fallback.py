"""합치기(mux) 실패 시 원본을 따로 올리고, 저장소 쪽(GitHub Actions)이 합치기.

실기 GYM-2F 12-01~12-09: 디스크가 가득 차 합치기가 수십 번 실패했다. 그때
반쯤 쓰인 합친 파일(47초·소리 없음)이 정상 녹화처럼 올라갔고, 화면 원본은 .work 에
남아 아무도 올리지 않았고, 전사가 꺼져 있으면 소리 WAV 는 지워졌다.
"""

from __future__ import annotations

import hashlib
import json
import struct
import time
import types
import wave
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from syncnote.paths import Layout
from syncnote.recorder import separate
from syncnote.recorder.meta import ClassMeta, RecordingMeta
from syncnote.recorder.session import RecordingSession, Segment, SessionResult


class Cfg:
    machine_label = "PC-1"

    def __init__(self, d=None):
        self._d = d or {}

    def get(self, key, default=None):
        return self._d.get(key, default)

    def section(self, _k):
        return {}


def _wav(path: Path, seconds: float = 1.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(struct.pack("<h", 0) * int(8000 * seconds))
    return path


def _meta():
    t0 = datetime(2026, 12, 9, 9, 0)
    return RecordingMeta("운동과건강", "schedule",
                         [ClassMeta("운동과건강", t0, t0 + timedelta(minutes=75), course_id="C1")],
                         window_start=t0, window_end=t0 + timedelta(minutes=80), pre_roll_min=2,
                         post_roll_min=3, machine="PC-1", version="0.1.0")


def _segment(tmp_path, *, mux_error: Exception | None, transcribe: bool = False,
             lose_video: bool = False):
    """화면 1개 + 소리 1트랙 세그먼트를 녹화한 것으로 치고 합치기 결과만 바꿉니다."""
    from syncnote.recorder import ffmpeg_util as fu
    from syncnote.recorder import session as sess_mod

    out = tmp_path / "rec"
    s = RecordingSession(Cfg({"transcribe.enabled": transcribe, "recording.audio.mic_enabled": False,
                              "recording.audio.mic_auto_gain": False}),
                         Layout(tmp_path), "운동과건강", meta=_meta())
    started = time.time()
    holder = {}

    class FakeVideo:
        def __init__(self, **kw):
            self.out_dir = Path(kw["out_dir"])
            self.started_at = started + 1.5
            self.is_running = True

        def start(self, stem):
            p = self.out_dir / f"{stem}.video.mkv"
            p.write_bytes(b"\x1aE\xdf\xa3 fake video " * 100)
            holder["video"] = p
            return p

        def stop(self):
            if lose_video:
                holder["video"].unlink()
            return holder["video"]

    def audio_stop():
        wav = _wav(out / ".work" / f"{holder['video'].name.split('.video')[0]}.system.wav")
        return [types.SimpleNamespace(name="system", path=wav, started_at=started,
                                      error=None, silent=False)]

    ar = MagicMock()
    ar.stop.side_effect = audio_stop
    ar.started_at = started

    def fake_mux(final, video, vstart, inputs, **kw):
        if mux_error is not None:
            Path(final).write_bytes(b"half-written")       # ffmpeg 가 남긴 반쯤 쓴 파일
            raise mux_error
        Path(final).write_bytes(b"merged")
        if kw.get("delete_video") and video:
            Path(video).unlink()
        return final

    with patch.object(sess_mod, "AudioRecorder", return_value=ar), \
         patch.object(sess_mod, "VideoRecorder", FakeVideo), \
         patch.object(sess_mod, "mux", side_effect=fake_mux), \
         patch.object(RecordingSession, "_wait_for_video_start", lambda self: None), \
         patch.object(fu, "duration_of", return_value=None):
        seg = s._record_segment(5, out, 0.001, "mkv", True, True,
                                SessionResult("운동과건강", datetime.now()))
    return out, seg


def test_mux_failure_uploads_originals_separately_and_tracks_json_last(tmp_path):
    out, seg = _segment(tmp_path, mux_error=OSError("No space left on device"))
    stem = seg.path.name.split(".video")[0]

    assert not (out / f"{stem}.mkv").exists(), "반쯤 쓰인 합친 파일이 녹화처럼 남으면 안 된다"
    video = out / f"{stem}.video.mkv"
    wav = out / "audio" / f"{stem}.system.wav"
    note = out / f"{stem}.tracks.json"
    assert video.exists() and wav.exists() and note.exists()
    assert not (out / ".work" / video.name).exists(), "화면 원본은 올라갈 곳으로 옮겨져야"

    assert seg.path == video
    assert seg.upload_files == [video, wav, note], "tracks.json 이 맨 뒤라야 저장소 쪽이 다 왔다고 본다"


def test_wav_is_kept_on_failure_even_when_transcription_is_off(tmp_path):
    """전사가 꺼져 있으면 예전에는 합치기가 실패해도 WAV 를 지웠다 — 소리가 영영 사라짐."""
    out, seg = _segment(tmp_path, mux_error=RuntimeError("code 1"), transcribe=False)
    assert list((out / "audio").glob("*.system.wav"))


def test_tracks_json_has_what_the_remote_merge_needs(tmp_path):
    out, seg = _segment(tmp_path, mux_error=RuntimeError("Error writing trailer"))
    note = next(p for p in seg.upload_files if p.name.endswith(separate.SUFFIX))
    d = separate.read_tracks(note)
    stem = note.name[: -len(separate.SUFFIX)]
    assert d["merged_name"] == f"{stem}.mkv"
    assert d["video"]["file"] == f"{stem}.video.mkv"
    assert [t["name"] for t in d["tracks"]] == ["system"]
    for info in [d["video"], *d["tracks"]]:
        f = out / info["file"] if info["file"].endswith(".mkv") else out / "audio" / info["file"]
        assert info["size"] == f.stat().st_size
        assert info["sha256"] == hashlib.sha256(f.read_bytes()).hexdigest()
    assert d["video"]["started_at"] > d["tracks"][0]["started_at"], "화면이 소리보다 늦게 켜진 차이를 남겨야 맞춰 합친다"
    assert d["segment_index"] == 5 and d["meta"]["label"] == "운동과건강"
    assert "trailer" in d["reason"]


def test_partial_file_is_kept_when_the_video_original_is_gone(tmp_path):
    """원본이 없으면 반쯤 쓰인 파일이 화면의 유일한 흔적일 수 있다 — 지우지 않는다(사용자 결정)."""
    out, seg = _segment(tmp_path, mux_error=RuntimeError("x"), lose_video=True)
    assert list(out.glob("*_part005.mkv"))
    assert not list(out.glob("*.tracks.json"))


def test_successful_mux_is_unchanged(tmp_path):
    out, seg = _segment(tmp_path, mux_error=None, transcribe=False)
    assert seg.path.suffix == ".mkv" and ".video" not in seg.path.name
    assert seg.extra_files == [] and seg.upload_files == [seg.path]
    assert not list(out.rglob("*.wav")), "전사가 꺼져 있고 합치기가 됐으면 예전처럼 WAV 는 지운다"
    assert not list(out.glob("*.tracks.json"))


# ---------------------------------------------------------------------------
#  올리기 — 순서대로, 실패하면 거기서 멈춤
# ---------------------------------------------------------------------------

def _on_done(tmp_path, monkeypatch, fail_on: str | None = None):
    from syncnote import cli

    uploaded: list[str] = []

    def fake_upload(cfg, store, uploader, path, day, in_class=False):
        if fail_on and path.name.endswith(fail_on):
            raise RuntimeError("네트워크")
        uploaded.append(path.name)

    monkeypatch.setattr(cli, "_upload_recording_file", fake_upload)
    monkeypatch.setattr(cli, "_uploader", lambda *a, **k: object())
    monkeypatch.setattr("syncnote.transcribe.batch.enqueue_segment", lambda *a, **k: None)
    layout = Layout(tmp_path / "data")
    files = []
    for name in ("s.video.mkv", "s.system.wav", "s.tracks.json"):
        p = tmp_path / name
        p.write_bytes(b"x")
        files.append(p)
    seg = Segment(5, files[0], datetime(2026, 12, 9, 9, 37), 60.0, ["system"],
                  {"system": files[1]}, extra_files=files[1:])
    on_done = cli._post_segment_factory(Cfg(), layout, MagicMock(), "운동과건강",
                                        upload=True, dry_run=False)
    on_done(seg)
    from syncnote.recorder import outbox
    return uploaded, [Path(i["path"]).name for i in outbox.items(layout.state)]


def test_on_done_uploads_every_separate_file_in_order(tmp_path, monkeypatch):
    uploaded, left = _on_done(tmp_path, monkeypatch)
    assert uploaded == ["s.video.mkv", "s.system.wav", "s.tracks.json"]
    assert left == []


def test_a_failed_track_holds_back_the_tracks_json(tmp_path, monkeypatch):
    """WAV 가 실패했는데 tracks.json 이 먼저 올라가면 저장소 쪽이 빈 자리를 기다리게 된다."""
    uploaded, left = _on_done(tmp_path, monkeypatch, fail_on=".wav")
    assert uploaded == ["s.video.mkv"]
    assert left == ["s.system.wav", "s.tracks.json"], "남은 것은 다음에 다시 올라가야"


def test_unmeasurable_duration_does_not_drop_a_merged_segment(tmp_path):
    """ffprobe 가 실패하면(None) 예전에는 '/ 60' 에서 죽어 합친 파일이 올라가지 않았다."""
    out, seg = _segment(tmp_path, mux_error=None)
    assert seg is not None and seg.path.exists() and seg.seconds >= 0


# ---------------------------------------------------------------------------
#  저장소 쪽 합치기(GitHub Actions) — remote_merge
# ---------------------------------------------------------------------------

P = "PC-1_lecture_"            # PC 가 붙인 접두사 — 코드가 아니라 에셋 이름에서 얻어야 한다


class FakeUp:
    """ReleaseUploader 의 필요한 부분만 흉내."""

    owner, repo = "o", "r"

    def __init__(self, files: dict[str, bytes], tag="lecture-recordings-2026-12-09", sizes=None):
        self.rel = {"id": 1, "tag_name": tag}
        self.assets = [{"id": i, "name": n, "size": (sizes or {}).get(n, len(b))}
                       for i, (n, b) in enumerate(files.items())]
        self.blobs = dict(files)
        self.uploaded: list[tuple[str, str, str]] = []
        self.failed_notes: dict[str, bytes] = {}

    def _request(self, method, url, **kw):
        return [self.rel] if kw.get("params", {}).get("page") == 1 else []

    def list_assets(self, rel, refresh=False):
        return self.assets

    def download_asset(self, asset):
        return self.blobs[asset["name"]]

    def upload(self, path, tag, prefix=""):
        self.uploaded.append((tag, prefix, Path(path).name))
        return {"assets": [{"name": prefix + Path(path).name}]}

    def upload_bytes(self, rel, body, *, name, label=None):
        self.failed_notes[name] = body
        self.blobs[name] = body
        self.assets.append({"id": 99, "name": name, "size": len(body)})


def _remote_files(tmp_path, *, drop=None):
    video, wav = b"V" * 500, b"A" * 800
    note = {
        "version": 1, "merged_name": "20261209_093744_part005.mkv",
        "video": {"file": "20261209_093744_part005.video.mkv", "started_at": 101.5,
                  "size": len(video), "sha256": hashlib.sha256(video).hexdigest()},
        "tracks": [{"name": "system", "file": "20261209_093744_part005.system.wav", "started_at": 100.0,
                    "size": len(wav), "sha256": hashlib.sha256(wav).hexdigest()}],
        "layout": "separate", "meta": _meta().to_state(), "segment_index": 5, "ended_at": 1900.0,
        "mic_gain_filter": "", "reason": "No space left on device",
    }
    files = {P + "20261209_093744_part005.video.mkv": video,
             P + "20261209_093744_part005.system.wav": wav,
             P + "20261209_093744_part005.tracks.json": json.dumps(note).encode()}
    if drop:
        files.pop(P + drop)
    return files


def test_remote_merge_rebuilds_with_the_pc_timing_and_uploads_under_the_original_name(tmp_path):
    from syncnote import remote_merge as rm

    seen = {}

    def fake_mux(out, video, vstart, inputs, **kw):
        seen.update(video=Path(video).read_bytes(), vstart=vstart,
                    tracks=[(i.name, i.started_at, i.path.read_bytes()) for i in inputs], kw=kw)
        Path(out).write_bytes(b"merged")
        return out

    up = FakeUp(_remote_files(tmp_path))
    tally = rm.run(up, mux=fake_mux)
    assert tally["merged"] == 1 and tally["failed"] == 0
    assert up.uploaded == [("lecture-recordings-2026-12-09", P, "20261209_093744_part005.mkv")]
    assert seen["vstart"] == 101.5 and seen["tracks"] == [("system", 100.0, b"A" * 800)]
    assert seen["video"] == b"V" * 500
    assert seen["kw"]["delete_video"] is False and seen["kw"]["delete_audio"] is False
    assert seen["kw"]["segment_index"] == 5 and seen["kw"]["meta"].label == "운동과건강"


def test_remote_merge_waits_until_every_track_is_there(tmp_path):
    """PC 가 tracks.json 을 마지막에 올려도, 재시도 순서가 꼬이면 WAV 가 아직 없을 수 있다."""
    from syncnote import remote_merge as rm

    up = FakeUp(_remote_files(tmp_path, drop="20261209_093744_part005.system.wav"))
    tally = rm.run(up, mux=lambda *a, **k: (_ for _ in ()).throw(AssertionError("합치면 안 됨")))
    assert tally["waiting"] == 1 and up.uploaded == []


def test_remote_merge_waits_while_an_upload_is_incomplete(tmp_path):
    from syncnote import remote_merge as rm

    files = _remote_files(tmp_path)
    up = FakeUp(files, sizes={P + "20261209_093744_part005.system.wav": 10})
    assert rm.run(up, mux=lambda *a, **k: None)["waiting"] == 1


def test_remote_merge_skips_when_the_merged_file_exists(tmp_path):
    from syncnote import remote_merge as rm

    files = _remote_files(tmp_path)
    files[P + "20261209_093744_part005.mkv"] = b"merged"
    up = FakeUp(files)
    assert rm.run(up, mux=lambda *a, **k: None)["done"] == 1 and up.uploaded == []


def test_remote_merge_rejects_a_corrupted_download_and_counts_attempts(tmp_path):
    from syncnote import remote_merge as rm

    files = _remote_files(tmp_path)
    up = FakeUp(files)
    up.blobs[P + "20261209_093744_part005.video.mkv"] = b"X" * 500     # 같은 크기, 다른 내용
    for expected in (1, 2, 3):
        rm.run(up, mux=lambda out, *a, **k: Path(out).write_bytes(b"m"))
        note = json.loads(up.failed_notes[P + "20261209_093744_part005" + rm.FAILED_SUFFIX])
        assert note["attempts"] == expected and "해시" in note["error"]
    tally = rm.run(up, mux=lambda *a, **k: None)
    assert tally["failed-out"] == 1, "3번 실패하면 5분마다 되풀이하지 않는다"
    assert up.uploaded == []


def test_remote_merge_reassembles_split_uploads(tmp_path):
    """WAV 가 2GiB 를 넘으면 PC 가 .partNNN + .parts.json 으로 올린다."""
    from syncnote import remote_merge as rm

    files = _remote_files(tmp_path)
    wav_name = P + "20261209_093744_part005.system.wav"
    wav = files.pop(wav_name)
    parts = [wav[:300], wav[300:600], wav[600:]]
    manifest = {"parts": [{"name": f"{wav_name}.part{i + 1:03d}", "size": len(b),
                           "sha256": hashlib.sha256(b).hexdigest()} for i, b in enumerate(parts)]}
    for i, b in enumerate(parts):
        files[f"{wav_name}.part{i + 1:03d}"] = b
    files[f"{wav_name}.parts.json"] = json.dumps(manifest).encode()
    got = {}

    def fake_mux(out, video, vstart, inputs, **kw):
        got["wav"] = inputs[0].path.read_bytes()
        Path(out).write_bytes(b"m")
        return out

    tally = rm.run(FakeUp(files), mux=fake_mux)
    assert tally["merged"] == 1 and got["wav"] == wav


def test_prefix_comes_from_the_asset_name_not_from_code():
    from syncnote import remote_merge as rm

    assert rm.split_prefix("가동_101_recording_x.tracks.json", "x.tracks.json") == "가동_101_recording_"
    assert rm.split_prefix("other.tracks.json", "x.tracks.json") is None


def test_merge_workflow_is_frequent_light_and_not_hardcoded():
    root = Path(__file__).resolve().parents[1]
    wf = (root / ".github/workflows/merge-tracks.yml").read_text(encoding="utf-8")
    assert "cron: '*/5 * * * *'" in wf
    assert "python -m syncnote.remote_merge --dry-run" in wf
    assert "steps.plan.outputs.ready != '0'" in wf, "합칠 게 없으면 ffmpeg 를 설치하지 않는다"
    assert "github.repository" not in wf, "올릴 저장소는 config 기준(repo_target) — 사용자 결정"
    assert "contents: write" in wf


# ---------------------------------------------------------------------------
#  '이미 올림' 판단 — 내용만이 아니라 이름까지
# ---------------------------------------------------------------------------

def _silent_wav(path: Path) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\0\0\0\0" * 4800)
    return path


class _Up:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def upload(self, path, tag, prefix=""):
        self.sent.append((tag, prefix + Path(path).name))
        return {"assets": [{"name": prefix + Path(path).name}]}


def _upload(store, up, path, in_class=True):
    from datetime import date

    from syncnote import cli

    cli._upload_recording_file(Cfg(), store, up, path, date(2026, 12, 9), in_class)


def test_two_silent_tracks_with_identical_bytes_are_both_uploaded(tmp_path):
    """마이크·시스템이 둘 다 무음이고 길이가 같으면 바이트까지 같다. 내용만 보고 건너뛰면
    한 트랙이 올라가지 않아 저장소 쪽 합치기가 영영 기다린다(실제로 재현됨)."""
    from syncnote.state import Store

    a = _silent_wav(tmp_path / "20261209_093744_part005.system.wav")
    b = _silent_wav(tmp_path / "20261209_093744_part005.mic.wav")
    assert a.read_bytes() == b.read_bytes()
    up = _Up()
    store = Store.open(tmp_path / "s.json")
    _upload(store, up, a)
    _upload(store, up, b)
    assert [n for _t, n in up.sent] == ["PC-1_lecture_20261209_093744_part005.system.wav",
                                        "PC-1_lecture_20261209_093744_part005.mic.wav"]


def test_same_file_is_not_uploaded_again_even_if_class_flag_differs(tmp_path):
    """지킴이는 올릴 목록에서 이미 빠진 파일의 수업 여부를 모를 수 있다 — 그래도 다른 태그로
    한 번 더 올리면 안 된다."""
    from syncnote.state import Store

    f = tmp_path / "20261209_090000_part001.mkv"
    f.write_bytes(b"video")
    up = _Up()
    store = Store.open(tmp_path / "s.json")
    _upload(store, up, f, in_class=True)
    _upload(store, up, f, in_class=False)
    _upload(store, up, f, in_class=True)
    assert len(up.sent) == 1


def test_split_upload_record_still_counts_as_uploaded(tmp_path):
    from syncnote.state import Store

    f = tmp_path / "20261209_090000_part001.mkv"
    f.write_bytes(b"big video")
    store = Store.open(tmp_path / "s.json")
    from syncnote.state import sha256_file

    store.mark_uploaded(sha256_file(f), tag="t", asset_name="PC-1_lecture_20261209_090000_part001.mkv.part001")
    up = _Up()
    _upload(store, up, f)
    assert up.sent == []


def test_remote_merge_builds_an_audio_only_file_with_real_ffmpeg(tmp_path):
    """ffmpeg 가 없는 PC 가 올린 소리만(tracks.json 의 video 가 null)을 저장소 쪽이 파일로."""
    import shutil
    import subprocess

    import pytest

    from syncnote import remote_merge as rm

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg 없음")
    wav = tmp_path / "w.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000",
                    "-t", "2", str(wav)], check=True)
    body = wav.read_bytes()
    note = {"version": 1, "merged_name": "20261209_100000_part006.mkv", "video": None,
            "tracks": [{"name": "system", "file": "20261209_100000_part006.system.wav", "started_at": 10.0,
                        "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}],
            "layout": "separate", "meta": None, "segment_index": 6, "ended_at": 12.0,
            "mic_gain_filter": "", "reason": "ffmpeg 없음"}
    up = FakeUp({P + "20261209_100000_part006.system.wav": body,
                 P + "20261209_100000_part006.tracks.json": json.dumps(note).encode()})
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    def keep(path, tag, prefix=""):
        shutil.copy(path, out_dir / Path(path).name)
        up.uploaded.append((tag, prefix, Path(path).name))
        return {"assets": []}

    up.upload = keep
    assert rm.run(up)["merged"] == 1
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                            str(out_dir / "20261209_100000_part006.mkv")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    assert probe.stdout.split() == ["audio"]
