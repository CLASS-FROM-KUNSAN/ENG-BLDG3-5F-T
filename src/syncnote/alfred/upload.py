"""Alfred 조각 파일을 전용 릴리스(alfred-YYYY-MM-DD)로 올립니다.

강의 업로드(_upload_recording_file)와 **다른 store·다른 태그**를 씁니다 — 기록장이
분리돼 있어 서로의 '이미 올림' 판정을 섞지 않습니다. 업로더/분할/중복 방지 키(내용
sha256)는 공용 release·state 를 재사용합니다.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from ..logging_setup import get as get_logger
from ..release import ReleaseUploader, tag_for
from ..state import Store

log = get_logger("alfred.upload")

# 체계적 실패(토큰 만료·네트워크)에도 매 호출마다 전 폴더를 다시 시도하지 않도록 백오프.
BACKOFF_MIN = (5, 15, 60)


def _is_auth_failure(msg: str) -> bool:
    m = str(msg).lower()
    return any(k in m for k in ("(401)", "(403)", "bad credentials", "unauthorized",
                                "forbidden", "토큰", "자격 증명"))


def _store(layout) -> Store:
    # 강의와 분리된 전용 기록장
    return Store.open(Path(layout.state) / "alfred_uploaded.json")


def uploader(ac, *, dry_run: bool = False) -> ReleaseUploader:
    return ReleaseUploader(owner=ac.owner, repo=ac.repo, dry_run=dry_run)


def upload_pending(ac, layout, folder: Path, *, machine_label: str, dry_run: bool = False,
                   exclude=(), force: bool = False) -> tuple[int, int]:
    """folder 의 mkv 조각을 올립니다. (올림, 실패) 반환. 예외는 삼키고 다음으로.

    exclude 에 든 경로(예: 아직 써지는 중인 가장 최근 조각)는 건너뜁니다.
    체계적 실패(토큰 만료·네트워크)면 백오프해 매 호출마다 다시 하지 않습니다 — force=True
    (수동 `alfred upload`)면 백오프를 무시하고 지금 시도합니다. 로컬 파일은 유실되지 않습니다.
    """
    from ..state import sha256_file

    store = _store(layout)
    now = time.time()
    if not force and not dry_run:
        until = float(store.get_meta("backoff_until", 0) or 0)
        if now < until:
            log.info("Alfred 업로드 백오프 중(%.0f분 뒤 재시도) — 직전 업로드가 계속 실패",
                     (until - now) / 60)
            return 0, 0

    up = uploader(ac, dry_run=dry_run)
    skip = {Path(p) for p in exclude}
    files = sorted(Path(folder).glob("*.mkv"))
    ok = failed = 0
    last_err = ""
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
        except Exception as exc:        # noqa: BLE001 — 한 파일 실패가 전체를 막지 않게
            log.exception("Alfred 조각 업로드 실패(로컬 파일은 남습니다): %s", path.name)
            last_err = str(exc)
            failed += 1

    if dry_run:
        return ok, failed
    # 백오프 갱신: 성공이 하나라도 있으면 해제, 전부 실패(체계적)면 단계적으로 늘림.
    if ok:
        store.set_meta("backoff_until", 0)
        store.set_meta("backoff_attempts", 0)
        store.save()
    elif failed:
        attempts = int(store.get_meta("backoff_attempts", 0) or 0) + 1
        wait = BACKOFF_MIN[min(attempts - 1, len(BACKOFF_MIN) - 1)]
        store.set_meta("backoff_attempts", attempts)
        store.set_meta("backoff_until", now + wait * 60)
        store.save()
        if _is_auth_failure(last_err):
            log.error("Alfred 업로드 인증 실패 — GitHub 토큰이 만료/거부된 듯합니다. "
                      "토큰을 갱신하세요(python -m syncnote secrets set github): %s", last_err)
    return ok, failed
