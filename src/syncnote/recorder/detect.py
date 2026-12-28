"""프로그램 감지 녹화의 차단 스위치 = config.toml 의 [recording.triggers] detect_block 한 줄.

관리 화면(웹·창)의 스위치는 그 줄을 고치고, 감시(watcher)는 볼 때마다 다시 읽습니다. 그래서 손으로 고쳐 저장해도 재시작
없이 몇 초 안에 먹습니다. 상태를 다른 파일에 또 두지 않음(둘이 어긋나면 어느 쪽이 맞는지 알 수 없음).
시간표·수동 녹화는 막지 않습니다.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from .. import settings_schema as S

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

KEY = "recording.triggers.detect_block"
OLD_FILE = "detect_off.json"                  # 2026-12-28 하루 동안 쓰던 상태 파일. 있으면 config.toml 로 옮김
_last: dict[Path, Status] = {}


@dataclass(frozen=True)
class Status:
    watch: bool = True                        # [recording.triggers] watch
    block: bool = False                       # [recording.triggers] detect_block

    @property
    def off(self) -> bool:
        """지금 감지로 녹화하지 않는가."""
        return self.block or not self.watch

    @property
    def line(self) -> str:
        """doctor·관리 창에 보일 한 줄."""
        if not self.watch:
            return "꺼짐 (config.toml [recording.triggers] watch = false)"
        return "차단 중 (config.toml [recording.triggers] detect_block = true). 풀 때까지 감지로는 녹화하지 않음" if self.block else "켜짐"


def status(path: str | Path | None) -> Status:
    """지금 상태. 파일을 쓰는 중이거나 문법이 깨져 못 읽으면 마지막으로 읽은 값(처음이면 기본값). path 가 없으면 기본 config.toml."""
    if path is None:
        from ..config import default_config_path
        path = default_config_path()
    p = Path(path)
    try:
        raw = p.read_bytes()
        try:
            t = tomllib.loads(raw.decode("utf-8-sig"))["recording"]["triggers"]
            get = t.get
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            vals = S.current_values_lenient(S.decode(raw)[0])[0]
            get = lambda k, d: vals.get(f"recording.triggers.{k}", d)      # noqa: E731
    except (KeyError, TypeError):
        now = Status()
    except (OSError, S.SchemaError):
        return _last.get(p, Status())
    else:
        now = Status(get("watch", True) is not False, get("detect_block", False) is True)
    _last[p] = now
    return now


def set_block(path: str | Path, block: bool) -> None:
    """그 한 줄만 고침(없으면 넣음). 이미 그 값이면 파일을 건드리지 않음. 못 쓰면 OSError, 문법이 깨졌으면 SchemaError.
    설정을 고치기 전의 .bak 을 스위치가 덮어쓰지 않게 여기서는 .bak 을 남기지 않음."""
    from ..timetable import model as M
    p = Path(path)
    for _ in range(5):
        raw = p.read_bytes()
        text = S.decode(raw)[0]
        if S.current_values(text).get(KEY, False) is block:
            return
        new = S.apply(text, {KEY: block}, known={KEY})
        if p.read_bytes() == raw:                                         # 그사이 다른 곳에서 고쳤으면 새로 읽고 다시
            M.write_text(p, new, original=raw, backup=False)
            return
    raise OSError("다른 프로그램이 config.toml 을 계속 고치고 있습니다")


def migrate(path: str | Path, state: Path) -> None:
    """예전 상태 파일로 차단해 둔 것을 config.toml 로 옮김. 못 옮기면 남겨 두고 다음에 다시."""
    old = Path(state) / OLD_FILE
    if old.exists():
        try:
            set_block(path, True)
            old.unlink(missing_ok=True)
        except (OSError, S.SchemaError):
            pass
