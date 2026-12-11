"""올릴 녹화 파일 목록(보낼 편지함).

세그먼트 파일이 만들어지면 먼저 여기에 적고, 릴리스에 올라가면 지웁니다. 올리는 도중
컴퓨터가 꺼지거나 네트워크가 끊겨도 목록에 남아 있으므로 다음에 시작할 때
(`record schedule`/`record watch`/`record recover`) 다시 올립니다.

    <data_dir>/state/recording_outbox.json
    [{"path": "...mkv", "course_id": "", "label": "자료구조", "day": "2026-11-23", "added": ...}]
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from ..logging_setup import get as get_logger
from ..state import _atomic_write

log = get_logger("recorder.outbox")

FILE = "recording_outbox.json"
TRANSCRIPTS = "transcript_outbox.json"      # 전사 결과(올리기 실패·올릴 곳 없음 → 다시)
_LOCK = threading.Lock()          # 같은 프로세스 안(녹화 콜백 ↔ 복구 스레드)


def _path(state_dir: Path, box: str = FILE) -> Path:
    return Path(state_dir) / box


def items(state_dir: Path, *, box: str = FILE) -> list[dict]:
    p = _path(state_dir, box)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("올릴 목록 %s 을 읽지 못해 빈 목록으로 봅니다: %s", p.name, exc)
        return []
    return [d for d in data if isinstance(d, dict) and d.get("path")] if isinstance(data, list) else []


def _save(state_dir: Path, data: list[dict], box: str = FILE) -> None:
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    _atomic_write(_path(state_dir, box), json.dumps(data, ensure_ascii=False, indent=1))


def add(state_dir: Path, path: Path, *, course_id: str = "", label: str = "", day: str = "",
        in_class: bool = False, box: str = FILE, tag: str = "") -> None:
    with _LOCK:
        data = items(state_dir, box=box)
        key = str(Path(path))
        if any(d["path"] == key for d in data):
            return
        item = {"path": key, "course_id": course_id, "label": label, "day": day,
                "in_class": bool(in_class), "added": time.time()}
        if tag:
            item["tag"] = tag
        data.append(item)
        _save(state_dir, data, box)


def remove(state_dir: Path, path: Path, *, box: str = FILE) -> None:
    with _LOCK:
        data = items(state_dir, box=box)
        key = str(Path(path))
        left = [d for d in data if d["path"] != key]
        if len(left) != len(data):
            _save(state_dir, left, box)
