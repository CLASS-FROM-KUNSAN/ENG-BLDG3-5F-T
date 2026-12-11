"""올라간 것이 '정말 같은 것' 인지 — 크기만이 아니라 GitHub 의 SHA-256(digest)까지.

실측: GitHub 가 에셋마다 주는 digest("sha256:...")가 로컬 sha256 과 정확히 일치했다
(recordings-2026-12-08 의 실제 녹화 파일). 그런데 녹화 업로드·지킴이 확인은 크기만 봤다.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from syncnote.release import ReleaseError, ReleaseUploader, digest_of


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ---------------------------------------------------------------------------
#  ① 업로드 직후 — 응답의 digest 와 보낸 것
# ---------------------------------------------------------------------------

class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text, self.content, self.headers = json.dumps(body), b"x", {}

    @property
    def ok(self):
        return 200 <= self.status_code < 300

    def json(self):
        return self._body


class _Session:
    """POST 에 돌려줄 digest 를 정할 수 있는 가짜 GitHub."""

    def __init__(self, digest_for):
        self.headers, self.digest_for = {}, digest_for

    def request(self, method, url, **kw):
        if method == "GET":
            return _Resp(200, [])
        data = kw.get("data")
        body = data.read() if hasattr(data, "read") else data
        name = kw["params"]["name"]
        return _Resp(201, {"name": name, "size": len(body), "digest": self.digest_for(name, body)})


def _uploader(digest_for, **kw):
    up = ReleaseUploader("o", "r", token="t", retry_backoff=0.001, **kw)
    up._session = _Session(digest_for)
    up._release_cache["tag"] = {"id": 1, "tag_name": "tag", "upload_url": "https://u/a{?name}"}
    up._asset_cache[1] = []
    return up


def test_digest_of_accepts_only_well_formed_sha256():
    good = "sha256:" + "a" * 64
    assert digest_of({"digest": good}) == "a" * 64
    assert digest_of({"digest": None}) is None
    assert digest_of({"digest": "md5:abc"}) is None
    assert digest_of({}) is None


def test_upload_matching_digest_passes(tmp_path):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"lecture" * 100)
    up = _uploader(lambda n, b: "sha256:" + _sha(b))
    assert up.upload(f, "tag", prefix="PC-1_lecture_")["split"] is False


def test_upload_same_size_different_content_is_caught(tmp_path):
    """크기는 같고 내용만 다른 것은 크기 비교로는 못 잡는다."""
    f = tmp_path / "a.mkv"
    f.write_bytes(b"lecture" * 100)
    up = _uploader(lambda n, b: "sha256:" + _sha(b"X" * len(b)))
    with pytest.raises(ReleaseError, match="내용이 다릅니다"):
        up.upload(f, "tag")


def test_old_assets_without_digest_fall_back_to_size(tmp_path):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"x" * 10)
    up = _uploader(lambda n, b: None)
    up.upload(f, "tag")


def test_each_split_part_is_checked_against_its_own_hash(tmp_path):
    f = tmp_path / "big.mkv"
    f.write_bytes(bytes(range(256)) * 9000)            # 약 2.2MB, 1MB 조각 3개
    bad_part = "big.mkv.part002"
    up = _uploader(lambda n, b: "sha256:" + (_sha(b"z") if n.endswith(bad_part) else _sha(b)),
                   split_size_mb=1)
    with pytest.raises(ReleaseError, match="part002"):
        up.upload(f, "tag")


# ---------------------------------------------------------------------------
#  ① 지킴이의 '확인됨' — 릴리스 쪽 digest 와 로컬 해시
# ---------------------------------------------------------------------------

class _Remote:
    def __init__(self, assets: dict[str, dict], blobs: dict[str, bytes] | None = None):
        self.assets, self.blobs = assets, blobs or {}

    def find_asset(self, tag, name):
        return self.assets.get(name)

    def download_asset(self, asset):
        return self.blobs[asset["name"]]


def _confirm(remote, path, sha):
    from syncnote.cli import _confirm_remote

    return _confirm_remote(remote, {"tag": "t", "asset": "PC-1_x.mkv", "sha256": sha}, path)


def test_confirm_uses_github_digest(tmp_path):
    f = tmp_path / "x.mkv"
    f.write_bytes(b"video")
    sha = _sha(b"video")
    ok = _Remote({"PC-1_x.mkv": {"name": "PC-1_x.mkv", "size": 5, "digest": "sha256:" + sha}})
    assert _confirm(ok, f, sha) is True
    other = _Remote({"PC-1_x.mkv": {"name": "PC-1_x.mkv", "size": 5, "digest": "sha256:" + _sha(b"other")}})
    assert _confirm(other, f, sha) is False, "크기가 같아도 내용이 다르면 다시 올려야"
    nodigest = _Remote({"PC-1_x.mkv": {"name": "PC-1_x.mkv", "size": 5}})
    assert _confirm(nodigest, f, sha) is True, "digest 가 없는 옛 에셋은 크기로"
    assert _confirm(_Remote({}), f, sha) is False


def test_confirm_split_upload_checks_manifest_and_every_part(tmp_path):
    from syncnote.cli import _confirm_remote

    data = b"A" * 30 + b"B" * 30
    f = tmp_path / "x.mkv"
    f.write_bytes(data)
    parts = [data[:30], data[30:]]
    manifest = {"sha256": _sha(data), "original_size": len(data),
                "parts": [{"name": f"PC-1_x.mkv.part{i + 1:03d}", "size": 30, "sha256": _sha(p)}
                          for i, p in enumerate(parts)]}
    assets = {f"PC-1_x.mkv.part{i + 1:03d}": {"name": f"PC-1_x.mkv.part{i + 1:03d}", "size": 30,
                                              "digest": "sha256:" + _sha(p)} for i, p in enumerate(parts)}
    assets["PC-1_x.mkv.parts.json"] = {"name": "PC-1_x.mkv.parts.json"}
    remote = _Remote(assets, {"PC-1_x.mkv.parts.json": json.dumps(manifest).encode()})
    rec = {"tag": "t", "asset": "PC-1_x.mkv.part001", "sha256": _sha(data)}
    assert _confirm_remote(remote, rec, f) is True

    assets["PC-1_x.mkv.part002"]["digest"] = "sha256:" + _sha(b"broken")
    assert _confirm_remote(remote, rec, f) is False, "조각 하나가 다르면 확인되지 않아야"

    assets["PC-1_x.mkv.part002"]["digest"] = "sha256:" + _sha(parts[1])
    assert _confirm_remote(remote, {**rec, "sha256": _sha(b"other file")}, f) is False
    del assets["PC-1_x.mkv.parts.json"]
    assert _confirm_remote(remote, rec, f) is False, "매니페스트(마지막 업로드)가 없으면 미완료"


# ---------------------------------------------------------------------------
#  ② 합친 파일 '안' 점검 — 이상하면 GitHub 이슈(incident)로만
# ---------------------------------------------------------------------------

def _info(*, video=True, audio=1, dur=1800.0, title=True, vstart=1.5, astart=0.0):
    streams = ([{"codec_type": "video", "start_time": str(vstart)}] if video else []) + \
              [{"codec_type": "audio", "start_time": str(astart)} for _ in range(audio)]
    fmt = {"duration": str(dur), **({"tags": {"title": "운동과건강"}} if title else {})}
    return {"streams": streams, "format": fmt}


def _codes(info, **expect):
    from syncnote.recorder.media_check import Expect, problems

    return [c for c, _m in problems(info, Expect(**{"video": True, "audio_tracks": 1,
                                                    "seconds": 1800.0, "title": True, **expect}))]


def test_normal_file_raises_nothing():
    assert _codes(_info()) == []


def test_the_12_08_case_no_audio_track():
    """실기 12-08: 30분 수업이 소리 트랙 없이 '정상' 으로 올라갔다."""
    assert _codes(_info(audio=0)) == ["REC.FILE.NO_AUDIO"]


def test_the_12_09_case_much_shorter_than_recorded():
    """실기 12-09: 30분 세그먼트가 63초로 끝났다."""
    assert _codes(_info(dur=63)) == ["REC.FILE.SHORT"]
    assert _codes(_info(dur=1790)) == [], "몇 초 모자란 것은 정상"
    assert _codes(_info(dur=20), seconds=40.0) == [], "짧은 세그먼트의 작은 차이는 봐줌"


def test_other_mismatches():
    assert _codes(_info(video=False)) == ["REC.FILE.NO_VIDEO"]
    assert _codes(_info(audio=1), audio_tracks=2) == ["REC.FILE.TRACKS"]
    assert _codes(_info(title=False)) == ["REC.FILE.NO_TAGS"]
    assert _codes(_info(vstart=95.0)) == ["REC.FILE.OFFSET"]
    assert _codes(_info(audio=0), audio_tracks=0) == [], "소리를 안 켰으면 없는 게 맞다"


def test_expected_audio_tracks_follows_mux_rules():
    from syncnote.recorder.media_check import expected_audio_tracks as e

    assert (e(2, "separate"), e(2, "mixed"), e(2, "both"), e(1, "mixed"), e(0, "both")) == (2, 1, 3, 1, 0)


def test_problems_become_incidents_not_popups(caplog):
    """사용자 결정: 알림을 띄우지 말고 GitHub 이슈로. incident 코드를 단 경고로 남아야
    incidents 가 이슈로 올린다."""
    import logging

    from syncnote import incidents
    from syncnote.recorder import media_check as mc

    mc_probe = mc.probe
    try:
        mc.probe = lambda p: _info(audio=0)
        with caplog.at_level(logging.WARNING, logger="syncnote.recorder.media_check"):
            found = mc.check_and_report(Path("x.mkv"), mc.Expect(True, 1, 1800.0, True), where="녹화 직후")
    finally:
        mc.probe = mc_probe
    assert [c for c, _ in found] == ["REC.FILE.NO_AUDIO"]
    rec = next(r for r in caplog.records if getattr(r, "incident", None))
    assert incidents.classify(rec) == ("REC.FILE.NO_AUDIO", "error", "녹화 파일에 소리 트랙 없음")


def test_check_never_raises():
    from syncnote.recorder import media_check as mc

    mc_probe = mc.probe
    try:
        mc.probe = lambda p: (_ for _ in ()).throw(OSError("ffprobe 사라짐"))
        assert mc.check_and_report(Path("x.mkv"), mc.Expect(True, 1, None)) == []
    finally:
        mc.probe = mc_probe


def test_real_ffprobe_catches_a_video_only_file(tmp_path):
    import shutil
    import subprocess

    from syncnote.recorder.media_check import Expect, check_and_report

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe 없음")
    f = tmp_path / "20261208_160821_part001.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x100:rate=5",
                    "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(f)], check=True)
    found = check_and_report(f, Expect(video=True, audio_tracks=1, seconds=3.0, title=False))
    assert [c for c, _ in found] == ["REC.FILE.NO_AUDIO"]


# ---------------------------------------------------------------------------
#  ⑦ Alfred — 녹화 지킴이 밖의 고아, 클라우드 실패 삼킴
# ---------------------------------------------------------------------------

def test_alfred_sweep_uploads_leftovers_and_skips_the_piece_being_written(tmp_path, monkeypatch):
    from syncnote import cli
    from syncnote.alfred import upload as aup
    from syncnote.alfred.config import alfred_dir
    from syncnote.paths import Layout
    from syncnote.recorder import lock as rec_lock

    class Cfg:
        machine_label = "PC-1"

        def __init__(self, d):
            self.d = d

        def get(self, k, default=None):
            return self.d.get(k, default)

    layout = Layout(tmp_path)
    folder = alfred_dir(layout)
    for n in ("alfred_20261209_090000.mkv", "alfred_20261209_091000.mkv"):
        (folder / n).write_bytes(b"x")
    seen = {}
    monkeypatch.setattr(aup, "upload_pending",
                        lambda ac, lay, fol, **kw: seen.update(kw) or (1, 0))

    assert cli._sweep_alfred(Cfg({"alfred.enabled": False}), layout) == (0, 0)
    assert not seen, "Alfred 를 안 쓰면 손대지 않음"

    cli._sweep_alfred(Cfg({"alfred.enabled": True}), layout)
    assert seen["exclude"] == (), "녹화 중이 아니면 전부 올림"

    monkeypatch.setattr(rec_lock, "read", lambda p: object())
    monkeypatch.setattr(rec_lock, "_stale", lambda info: False)
    cli._sweep_alfred(Cfg({"alfred.enabled": True}), layout)
    assert seen["exclude"] == {folder / "alfred_20261209_091000.mkv"}, "쓰이는 중인 마지막 조각은 빼고"


def test_alfred_cloud_upload_failure_is_not_swallowed_and_segments_are_kept():
    import re

    root = Path(__file__).resolve().parents[1]
    wf = (root / ".github/workflows/alfred-cloud-capture.yml").read_text(encoding="utf-8")
    assert "alfred upload || true" not in wf, "실패를 삼키면 러너와 함께 녹화가 사라진다"
    step = wf[wf.index("Save segments as artifact"):]
    assert "always()" in step.split("uses:")[0], "앞 단계가 실패해도 아티팩트는 남겨야"
    data_dir = re.search(r'data_dir = "([^"]+)"', wf).group(1)
    assert f"path: {data_dir}/alfred/alfred_*.mkv" in step, "아티팩트 경로가 실제 data_dir 과 같아야"
