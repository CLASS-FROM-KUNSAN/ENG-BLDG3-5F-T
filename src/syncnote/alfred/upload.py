"""Alfred 조각 파일을 전용 릴리스(alfred-YYYY-MM-DD)로 올립니다.

강의 업로드(_upload_recording_file)와 **다른 store·다른 태그**를 씁니다 — 기록장이
분리돼 있어 서로의 '이미 올림' 판정을 섞지 않습니다. 업로더/분할/중복 방지 키(내용
sha256)는 공용 release·state 를 재사용합니다.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ..logging_setup import get as get_logger
from ..release import ReleaseUploader, tag_for
from ..state import Store

log = get_logger("alfred.upload")


def _store(layout) -> Store:
    # 강의와 분리된 전용 기록장
    return Store.open(Path(layout.state) / "alfred_uploaded.json")


def uploader(ac, *, dry_run: bool = False) -> ReleaseUploader:
    return ReleaseUploader(owner=ac.owner, repo=ac.repo, dry_run=dry_run)


def upload_pending(ac, layout, folder: Path, *, machine_label: str, dry_run: bool = False,
                   exclude=()) -> tuple[int, int]:
    """folder 의 mkv 조각을 올립니다. (올림, 실패) 반환. 예외는 삼키고 다음으로.

    exclude 에 든 경로(예: 아직 써지는 중인 가장 최근 조각)는 건너뜁니다.
    """
    from ..state import sha256_file

    store = _store(layout)
    up = uploader(ac, dry_run=dry_run)
    skip = {Path(p) for p in exclude}
    files = sorted(Path(folder).glob("*.mkv"))
    ok = failed = 0
    for path in files:
        if path in skip or not path.exists() or path.stat().st_size == 0:
            continue
        try:
            digest = sha256_file(path)
            if store.is_uploaded(digest):
                continue
            # 파일 mtime 날짜의 릴리스로(올린 날이 아니라 찍힌 날)
            day = datetime.fromtimestamp(path.stat().st_mtime).date()
            tag = tag_for(ac.tag_prefix, day)
            result = up.upload(path, tag, prefix=f"{machine_label}_alfred_")
            store.mark_uploaded(
                digest, tag=tag,
                asset_name=result["assets"][0].get("name", "") if result["assets"] else "",
                size=path.stat().st_size,
            )
            store.save()
            ok += 1
        except Exception:               # noqa: BLE001 — 한 파일 실패가 전체를 막지 않게
            log.exception("Alfred 조각 업로드 실패(로컬 파일은 남습니다): %s", path.name)
            failed += 1
    return ok, failed
