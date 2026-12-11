"""올라간 것이 '정말 같은 것' 인지 — 크기만이 아니라 GitHub 의 SHA-256(digest)까지.

실측: GitHub 가 에셋마다 주는 digest("sha256:...")가 로컬 sha256 과 정확히 일치했다
(recordings-2026-12-08 의 실제 녹화 파일). 그런데 녹화 업로드·지킴이 확인은 크기만 봤다.
"""

from __future__ import annotations

import hashlib
import json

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
