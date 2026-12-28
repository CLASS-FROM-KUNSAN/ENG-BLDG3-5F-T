"""프로그램 감지 녹화의 차단 스위치. 상태 파일 하나를 관리 화면(웹·창)이 쓰고, 감시(watcher)가 볼 때마다 읽습니다.

config.toml 의 [recording.triggers] watch 와 다른 점: watch = false 는 감시 프로그램을 끝내 버려 다시 켜려면 재시작이
필요합니다. 이 스위치는 감시를 살려 둔 채 막으므로 켜고 끄는 것이 몇 초 안에 먹습니다. 시간표·수동 녹화는 막지 않습니다.

config.toml 의 [recording.triggers] watch_blocked = true 로도 막을 수 있습니다(둘 중 하나라도 켜지면 차단). 그 파일도
볼 때마다(바뀐 때만 다시) 읽으므로 재시작이 필요 없습니다. 거기서 켠 차단은 관리 화면에서 풀 수 없습니다.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore

FILE = "detect_off.json"
KEY = "watch_blocked"                   # [recording.triggers]
_cache: dict[str, tuple[int, bool]] = {}


def config_blocked(cfg_path: Path | None = None) -> bool:
    """config.toml 의 [recording.triggers] watch_blocked. 바뀐 때만 다시 읽음. 문법이 깨졌으면 마지막으로 읽은 값
    (처음부터 못 읽으면 False — 설정 하나가 깨졌다고 녹화를 막지 않음. 관리 화면 스위치는 그대로 먹음)."""
    from ..config import default_config_path
    p = Path(cfg_path) if cfg_path else default_config_path()
    key = str(p)
    try:
        stamp = p.stat().st_mtime_ns
    except OSError:
        return False
    hit = _cache.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        with p.open("rb") as f:
            v = tomllib.load(f).get("recording", {}).get("triggers", {}).get(KEY, False) is True
    except (OSError, ValueError):
        return hit[1] if hit else False
    _cache[key] = (stamp, v)
    return v


def blocked(state: Path, cfg_path: Path | None = None) -> bool:
    """감시가 볼 값: 관리 화면 스위치 또는 config.toml."""
    return is_off(state) or config_blocked(cfg_path)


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


def line(state: Path, config_on: bool = True, cfg_path: Path | None = None) -> str:
    """doctor·관리 창에 보일 한 줄."""
    if not config_on:
        return "꺼짐 (config.toml [recording.triggers] watch = false)"
    if config_blocked(cfg_path):
        return "차단 중 (config.toml [recording.triggers] watch_blocked = true). 풀려면 그 줄을 false 로"
    if not is_off(state):
        return "켜짐"
    at = since(state)
    return "차단 중" + (f" ({time.strftime('%m-%d %H:%M', time.localtime(at))} 부터)" if at else "") + ". 풀 때까지 감지로는 녹화하지 않음"
