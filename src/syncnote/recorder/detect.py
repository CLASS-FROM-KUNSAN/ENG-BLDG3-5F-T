"""프로그램 감지 녹화의 차단 스위치. 상태 파일 하나를 관리 화면(웹·창)이 쓰고, 감시(watcher)가 볼 때마다 읽습니다.

config.toml 의 [recording.triggers] watch 와 다른 점: watch = false 는 감시 프로그램을 끝내 버려 다시 켜려면 재시작이
필요합니다. 이 스위치는 감시를 살려 둔 채 막으므로 켜고 끄는 것이 몇 초 안에 먹습니다. 시간표·수동 녹화는 막지 않습니다.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

FILE = "detect_off.json"


def _path(state: Path) -> Path:
    return Path(state) / FILE


def is_off(state: Path) -> bool:
    """차단 중인가. 파일이 있으면 차단(내용이 깨졌어도)."""
    return _path(state).exists()


def since(state: Path) -> float | None:
    """차단한 시각. 차단 중이 아니거나 읽을 수 없으면 None."""
    try:
        v = json.loads(_path(state).read_text(encoding="utf-8"))["at"]
        return float(v)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def set_off(state: Path, off: bool) -> None:
    """차단을 켜거나 풂. 이미 그 상태면 그대로(처음 차단한 시각을 지킴). 못 쓰면 OSError."""
    p = _path(state)
    if not off:
        p.unlink(missing_ok=True)
    elif not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{FILE}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"at": time.time()}), encoding="utf-8")
        tmp.replace(p)


def line(state: Path, config_on: bool = True) -> str:
    """doctor·관리 창에 보일 한 줄."""
    if not config_on:
        return "꺼짐 (config.toml [recording.triggers] watch = false)"
    if not is_off(state):
        return "켜짐"
    at = since(state)
    return "차단 중" + (f" ({time.strftime('%m-%d %H:%M', time.localtime(at))} 부터)" if at else "") + ". 풀 때까지 감지로는 녹화하지 않음"
