"""PC 가 합치지 못해 따로 올린 원본을, 저장소 쪽(GitHub Actions)에서 합쳐 올립니다.

PC 쪽(recorder/separate.py)은 합치기가 실패하면 같은 릴리스에 이것들을 올립니다:
  <접두사><세그먼트>.video.mkv          화면 원본
  <접두사><세그먼트>.<트랙>.wav          소리 원본(WAV)
  <접두사><세그먼트>.tracks.json         맞춰 합칠 정보 — 맨 마지막에 올림('다 올라갔다' 표시)
여기서는 tracks.json 마다
  1. 합친 파일(<접두사><merged_name>)이 이미 있으면 끝 — 건너뜀
  2. 적힌 파일이 모두, 적힌 크기로 올라와 있지 않으면 기다림(다음 실행에 다시)
  3. 내려받아 SHA-256 확인 → PC 와 같은 mux() 로 합침 → 원래 이름으로 같은 릴리스에 올림
실패하면 <접두사><세그먼트>.merge-failed.json 에 횟수를 남기고, MAX_ATTEMPTS 번이 넘으면
멈춥니다(그 파일을 지우면 다시 시도). 원본은 지우지 않습니다.

접두사(PC 이름·수업 여부)는 코드에 없습니다 — tracks.json 에셋 이름에서 로컬 파일 이름을
떼어 내 얻습니다. PC 가 올릴 때 쓴 release.asset_name 과 같은 규칙이라 그대로 맞습니다.

실행: python -m syncnote.remote_merge [--dry-run]   (GITHUB_TOKEN. 저장소는 config 의 [github] —
      repo_target.py. 워크플로가 도는 저장소와 다르면 그 저장소에 권한 있는 토큰이 필요)
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .recorder.separate import SUFFIX, read_tracks

MAX_ATTEMPTS = 3
FAILED_SUFFIX = ".merge-failed.json"
TAG_PREFIXES = ("recordings-", "lecture-recordings-")
RELEASE_PAGES = 3          # 최근 300개 릴리스만 — 오래된 것은 이미 처리됐거나 사람이 볼 일


@dataclass
class Job:
    tag: str
    prefix: str
    note_asset: dict
    data: dict
    target: str
    needs: dict[str, dict] = field(default_factory=dict)   # 로컬 파일 이름 -> 정보(size, sha256)


def files_needed(data: dict) -> dict[str, dict]:
    out = {}
    if data.get("video"):
        out[data["video"]["file"]] = data["video"]
    for t in data.get("tracks", []):
        out[t["file"]] = t
    return out


def local_note_name(data: dict) -> str:
    return Path(data["merged_name"]).stem + SUFFIX


def split_prefix(asset_name: str, local_name: str) -> str | None:
    """에셋 이름 = 접두사 + 로컬 이름. 맞지 않으면 None."""
    return asset_name[: -len(local_name)] if asset_name.endswith(local_name) else None


def state_of(job: Job, names: dict[str, dict]) -> str:
    """done | failed-out | waiting | ready."""
    if job.target in names or f"{job.target}.parts.json" in names:
        return "done"
    failed = names.get(f"{job.prefix}{Path(job.data['merged_name']).stem}{FAILED_SUFFIX}")
    if failed is not None and int(failed.get("_attempts", 0)) >= MAX_ATTEMPTS:
        return "failed-out"
    for local, info in job.needs.items():
        asset = names.get(job.prefix + local)
        if asset is not None:
            if int(asset.get("size", -1)) != int(info["size"]):
                return "waiting"
        elif f"{job.prefix}{local}.parts.json" not in names:
            return "waiting"
    return "ready"


# ---------------------------------------------------------------------------
#  GitHub 쪽 — ReleaseUploader 를 그대로 씁니다
# ---------------------------------------------------------------------------

def _releases(up) -> list[dict]:
    from .release import API

    out: list[dict] = []
    for page in range(1, RELEASE_PAGES + 1):
        batch = up._request("GET", f"{API}/repos/{up.owner}/{up.repo}/releases",
                            params={"per_page": 100, "page": page}) or []
        out.extend(r for r in batch if isinstance(r, dict))
        if len(batch) < 100:
            break
    return [r for r in out if str(r.get("tag_name", "")).startswith(TAG_PREFIXES)]


def find_jobs(up) -> list[tuple[Job, dict[str, dict], dict]]:
    jobs = []
    for rel in _releases(up):
        assets = up.list_assets(rel, refresh=True)
        names = {a["name"]: a for a in assets if isinstance(a, dict) and a.get("name")}
        for name, asset in names.items():
            if not name.endswith(SUFFIX):
                continue
            try:
                data = read_tracks(up.download_asset(asset))
            except Exception as exc:  # noqa: BLE001
                print(f"  [건너뜀] {name}: tracks.json 을 읽지 못함 — {exc}")
                continue
            prefix = split_prefix(name, local_note_name(data))
            if prefix is None:
                print(f"  [건너뜀] {name}: 이름이 merged_name 과 맞지 않음")
                continue
            failed_name = f"{prefix}{Path(data['merged_name']).stem}{FAILED_SUFFIX}"
            if failed_name in names:
                try:
                    names[failed_name]["_attempts"] = int(
                        json.loads(up.download_asset(names[failed_name])).get("attempts", 0))
                except Exception:  # noqa: BLE001
                    names[failed_name]["_attempts"] = 0
            job = Job(rel["tag_name"], prefix, asset, data, prefix + data["merged_name"],
                      files_needed(data))
            jobs.append((job, names, rel))
    return jobs


def _fetch(up, names: dict[str, dict], asset_name: str, dest: Path) -> None:
    """에셋 하나를 dest 로. 분할돼 올라갔으면(.parts.json) 조각을 받아 잇습니다."""
    if asset_name in names:
        dest.write_bytes(up.download_asset(names[asset_name]))
        return
    manifest = json.loads(up.download_asset(names[f"{asset_name}.parts.json"]))
    with dest.open("wb") as out:
        for part in manifest["parts"]:
            blob = up.download_asset(names[part["name"]])
            if hashlib.sha256(blob).hexdigest() != part["sha256"]:
                raise ValueError(f"조각 해시가 다릅니다: {part['name']}")
            out.write(blob)


def merge_job(up, job: Job, names: dict[str, dict], work: Path, *, mux=None) -> Path:
    from .recorder.meta import RecordingMeta
    from .recorder.mux import MuxInput
    from .recorder.mux import mux as real_mux
    from .state import sha256_file

    mux = mux or real_mux
    for local, info in job.needs.items():
        dest = work / local
        _fetch(up, names, job.prefix + local, dest)
        if sha256_file(dest) != info["sha256"]:
            raise ValueError(f"내려받은 파일의 해시가 PC 가 적은 것과 다릅니다: {local}")
    d = job.data
    video = (work / d["video"]["file"], float(d["video"]["started_at"] or 0)) if d.get("video") else (None, 0.0)
    inputs = [MuxInput(work / t["file"], t["name"], float(t.get("started_at") or 0)) for t in d["tracks"]]
    out = work / "out" / d["merged_name"]
    out.parent.mkdir(exist_ok=True)
    meta = RecordingMeta.from_state(d["meta"]) if d.get("meta") else None
    mux(out, video[0], video[1], inputs, layout=d.get("layout", "separate"),
        delete_video=False, delete_audio=False, meta=meta,
        segment_index=int(d.get("segment_index", 1)), ended_at=d.get("ended_at"),
        mic_gain_filter=d.get("mic_gain_filter", ""), extra_tags=d.get("extra_tags") or None)
    return out


def record_failure(up, job: Job, names: dict[str, dict], rel: dict, error: str) -> int:
    name = f"{job.prefix}{Path(job.data['merged_name']).stem}{FAILED_SUFFIX}"
    attempts = int((names.get(name) or {}).get("_attempts", 0)) + 1
    body = json.dumps({"attempts": attempts, "max_attempts": MAX_ATTEMPTS, "error": error[-2000:],
                       "hint": f"이 파일을 지우면 다시 시도합니다(최대 {MAX_ATTEMPTS}번)."},
                      ensure_ascii=False, indent=1).encode("utf-8")
    up.upload_bytes(rel, body, name=name, label="합치기 실패 기록")
    return attempts


def run(up, *, dry_run: bool = False, mux=None) -> dict[str, int]:
    tally = {"done": 0, "waiting": 0, "failed-out": 0, "merged": 0, "failed": 0, "ready": 0}
    for job, names, rel in find_jobs(up):
        st = state_of(job, names)
        tally[st] += 1
        print(f"[{st}] {job.tag} {job.target}")
        if st != "ready" or dry_run:
            continue
        with tempfile.TemporaryDirectory(prefix="merge-") as tmp:
            try:
                out = merge_job(up, job, names, Path(tmp), mux=mux)
                # 원래 합쳐졌어야 할 이름으로 — PC 가 쓴 접두사 그대로(asset_name 규칙).
                up.upload(out, job.tag, prefix=job.prefix)
                tally["merged"] += 1
                print(f"  -> 합쳐 올림: {job.target}")
            except Exception as exc:  # noqa: BLE001 — 하나가 실패해도 나머지는 계속
                tally["failed"] += 1
                try:
                    n = record_failure(up, job, names, rel, f"{type(exc).__name__}: {exc}")
                    print(f"  -> 실패 {n}/{MAX_ATTEMPTS}: {exc}", file=sys.stderr)
                except Exception as rec_exc:  # noqa: BLE001
                    print(f"  -> 실패(기록도 실패: {rec_exc}): {exc}", file=sys.stderr)
    return tally


def main() -> int:
    from . import repo_target
    from .release import ReleaseUploader

    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("GITHUB_TOKEN 이 필요합니다.", file=sys.stderr)
        return 2
    try:
        slug = repo_target.slug()                 # config 의 [github] — 사용자 결정
    except (OSError, ValueError) as exc:
        print(f"저장소를 정하지 못했습니다: {exc}", file=sys.stderr)
        return 2
    owner, repo = slug.split("/", 1)
    dry = "--dry-run" in sys.argv[1:] or (os.environ.get("MERGE_DRY_RUN") or "").lower() in {"1", "true"}
    up = ReleaseUploader(owner, repo, token=token)
    tally = run(up, dry_run=dry)
    print("결과: " + ", ".join(f"{k} {v}" for k, v in tally.items()))
    if "GITHUB_OUTPUT" in os.environ:
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as fh:
            fh.write(f"ready={tally['ready']}\n")
    return 1 if tally["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
