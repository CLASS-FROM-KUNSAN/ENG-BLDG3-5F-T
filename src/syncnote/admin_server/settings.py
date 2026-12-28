"""설정 편집(웹). scripts/timetable_edit.bat 의 설정 창과 같은 함수(settings_schema)로 읽고 씁니다.

- 항목·설명·예시 값은 config.example.toml, 지금 값은 config.toml 에서 읽음. 목록을 코드에 적어 두지 않음.
- 기존 값은 사람이 고친 것만 바뀜. 예시와 달라도 알리기만 함.
- '새 설정 모두 추가' 는 넣어도 동작이 그대로인 것(예시 값 = 코드 기본값)만 넣음.
- 문지기 노릇을 하는 설정(PC_ONLY)은 강한 승인(strong.py: 메일 토큰 + 이 PC 의 인증서 + 인증 앱)으로만 바꿈.
  보통 승인으로는 안 됨. 웹이 뚫려도 접속 조건·보내는 곳·실행할 파일을 못 바꾸게.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import config as C
from .. import settings_knowledge as K
from .. import settings_schema as S
from ..config_write import trouble
from ..logging_setup import get as get_logger
from .apps import AppError, TimetableStore

log = get_logger("admin_server.settings")
EXAMPLE = "config.example.toml"
SEEN = "settings_seen.json"                       # 마지막으로 확인한 예시 값. 예시가 바뀐 것을 가려내는 기준
MAX_CHANGES, MAX_STR, MAX_ITEMS = 200, 4000, 200

# 서버 PC 에서, 또는 웹에서 강한 승인으로만 바꾸는 설정: (이름 규칙, 이유). 새 설정도 이름이 맞으면 저절로 잠김
PC_ONLY: tuple[tuple[re.Pattern, str], ...] = tuple((re.compile(p), why) for p, why in (
    (r"admin_server\.", "이 관리 서버의 접속 조건입니다."),
    (r"(remote_ops|update)\.", "이 PC에서 실행할 코드를 정합니다."),
    (r"activity\.", "입력 기록의 보호 장치입니다."),
    (r"eclass\.risky\.", "시험·설문 화면을 건드립니다."),
    (r"backup\.home\.", "이 PC의 어느 파일을 밖으로 보낼지 정합니다."),
    (r"stream\.(tailscale|icecast)\.|stream\.(server|bind|port|path|auth|allowed_devices)$|.*token", "중계를 누가 들을 수 있는지 정합니다."),
    (r"alfred\.expect_", "카메라 계정을 확인하는 기준입니다."),
    (r".*(^|[._])(url|host|username|owner|owner_login|repo|repos|repo_private|require_private_repo|block_public)$",
     "로그인할 곳이나 자료를 보낼 곳을 정합니다."),
    (r".*(^|[._])(dir|path|exe|file|root|dir_name|filename)$", "이 PC의 파일과 폴더를 가리킵니다."),
))
HIDDEN = re.compile(r".*token$|alfred\.expect_|.*username$")     # 값도 보내지 않음


_MODEL = re.compile(r"transcribe\.(batch|realtime)\.model")       # openai 의 모델은 이름만 보내고 내려받지 않아 빠짐


def choices(dotted: str, values: dict[str, Any]) -> list | None:
    """웹에서 고를 수 있는 값. None 이면 자유. 화면과 저장이 같이 씀.
    전사 모델은 config.toml 의 [admin_server] web_models: faster-whisper 는 Hugging Face 저장소 이름도 받아 내려받으므로,
    웹이 뚫려도 아무 모델이나 받게 하지 않음(그 목록은 PC_ONLY). 나머지는 코드가 다룰 수 있는 값이라 설정으로 못 늘림."""
    allowed = K.knowledge(dotted).allowed
    if not _MODEL.fullmatch(dotted):
        return allowed or None
    mine = values.get("admin_server.web_models", S._get(C.DEFAULTS, "admin_server.web_models"))
    mine = [m for m in mine if isinstance(m, str) and m.strip()] if isinstance(mine, list) else []
    return [m for m in mine if not allowed or m in allowed]


def pc_only(dotted: str) -> str:
    """보통 승인으로는 못 바꾸는 이유. 바꿀 수 있으면 빈 글자."""
    return next((why for p, why in PC_ONLY if p.match(dotted)), "")


@dataclass
class Snapshot:
    """한 번 읽은 두 파일."""
    base: str
    raw: bytes
    text: str                                     # 깨진 줄을 주석으로 바꾼 config.toml
    values: dict[str, Any]
    sections: list[S.Section]
    broken: list[S.Broken]
    example_broken: int
    note: str
    fields: dict[str, S.Field] = field(default_factory=dict)

    def missing(self) -> list[str]:
        return [d for d in self.fields if d not in self.values]

    def fillable(self) -> list[str]:
        """넣어도 지금 동작이 그대로인 새 설정. 읽지 못한 줄이 있으면 그 값일 수 있어 아무것도 넣지 않음."""
        return [] if self.broken else [d for d in self.missing() if K.knowledge(d).default == self.fields[d].value]


def _kind(value: Any) -> str:
    return S.Field("", "", value).kind


class SettingsStore:
    def __init__(self, timetable: TimetableStore, state: Callable[[], Path] | None = None) -> None:
        self._path, self._lock = timetable._path, timetable._lock      # 같은 파일을 쓰므로 잠금도 같이
        self._state = state or _state_dir
        self._cache: tuple[Any, Snapshot] | None = None

    # -- 읽기 ----------------------------------------------------------------
    def _snapshot(self) -> Snapshot:
        path = Path(self._path())
        example = next((p for p in (path.with_name(EXAMPLE), Path(S.__file__).resolve().parents[2] / EXAMPLE) if p.is_file()), None)
        if example is None or not path.is_file():
            raise AppError("no_config")
        try:
            raw, ex_raw = path.read_bytes(), example.read_bytes()
            key = (hashlib.sha256(raw).hexdigest(), hashlib.sha256(ex_raw).hexdigest())
            if self._cache and self._cache[0] == key:
                return self._cache[1]
            text, note = S.decode(raw)
            values, broken, fixed = S.current_values_lenient(text)
            sections, ex_broken = S.parse_lenient(S.decode(ex_raw)[0])
        except (OSError, S.SchemaError) as exc:
            raise AppError("settings_broken") from exc
        snap = Snapshot(key[0], raw, fixed, values, sections, broken, len(ex_broken), note,
                        {f.dotted: f for s in sections for f in s.fields})
        self._cache = (key, snap)
        return snap

    def _seen(self, snap: Snapshot, *, write: bool = False) -> dict[str, Any]:
        """마지막으로 확인한 예시 값. 처음이거나 write 면 지금 예시를 기준으로 삼음."""
        p = Path(self._state()) / SEEN
        now = {d: f.value for d, f in snap.fields.items()}
        if not write:
            try:
                old = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(old, dict):
                    return old
            except (OSError, ValueError):
                pass
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(now, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
        except OSError as exc:
            log.warning("예시 값 기준을 저장하지 못했습니다: %s", exc)
        return now

    @staticmethod
    def _changed(snap: Snapshot, seen: dict[str, Any]) -> set[str]:
        """확인한 뒤 예시 값이 바뀌었고, 내 값과도 다른 설정."""
        return {d for d, f in snap.fields.items()
                if d in seen and d in snap.values and seen[d] != f.value and snap.values[d] != f.value}

    def counts(self) -> dict:
        """홈 카드용. 못 읽으면 error 만."""
        try:
            snap = self._snapshot()
        except AppError as exc:
            return {"error": exc.message}
        return {"new": len(snap.missing()), "changed": len(self._changed(snap, self._seen(snap)))}

    def read(self) -> dict:
        snap = self._snapshot()
        seen = self._seen(snap)
        changed, fill = self._changed(snap, seen), set(snap.fillable())
        probs = S.problems(snap.text)
        fields, bad = list(snap.fields.values()), trouble(self._path())

        def one(f: S.Field) -> dict:
            d, has = f.dotted, f.dotted in snap.values
            value = snap.values.get(d, f.value)
            lock, table = pc_only(d), f.kind == "other" or _kind(value) == "other"
            strong = bool(lock) and not table                       # 강한 승인으로는 바꿀 수 있음
            if table and not lock:
                lock = "표로 적은 값이라 웹에서 고칠 수 없습니다."
            can = choices(d, snap.values)
            if not lock and can == []:
                lock = "서버 PC의 config.toml 에서 [admin_server] web_models 에 적은 모델이 없습니다."
            tg = S.toggle(f) if f.kind == "bool" else None
            hide = bool(HIDDEN.match(d))
            return {"key": d, "title": f.title, "help": S.help_without_toggle(f), "kind": f.kind, "group": f.group,
                    "value": None if hide or _kind(value) == "other" else value, "example": None if hide else f.value,
                    "on": tg.on if tg else "", "off": tg.off if tg else "", "choices": can or [],
                    "new": not has, "fill": d in fill, "differs": has and value != f.value,
                    "was": seen[d] if d in changed and not hide else None, "changed": d in changed, "lock": lock, "strong": strong, "hidden": hide}
        return {"base": snap.base, "file": Path(self._path()).name, "example": EXAMPLE,
                "note": " ".join(x for x in (f"지금은 저장할 수 없습니다. {bad.why}" if bad else "", snap.note) if x),
                "broken": [b.describe() for b in snap.broken], "example_broken": snap.example_broken,
                "problems": [{"text": p, "keys": [f.dotted for f in S.fields_in(p, fields)]} for p in probs],
                "cats": [{"top": c.top, "title": c.title,
                          "sections": [{"path": s.path, "title": s.title, "doc": s.doc, "fields": [one(f) for f in s.fields]}
                                       for s in c.sections]} for c in S.categories(snap.sections)]}

    # -- 쓰기 ----------------------------------------------------------------
    @staticmethod
    def _value(f: S.Field, now: Any, v: Any) -> Any:
        """웹에서 온 값의 종류 확인. 소수 칸의 정수만 소수로 바꿔 줌."""
        bad = AppError("bad_value", f"{f.dotted} 에 맞지 않는 값입니다.")

        def text(x: Any) -> str:
            if not isinstance(x, str) or len(x) > MAX_STR or any(ord(c) < 32 and c not in "\n\t" or ord(c) == 127 for c in x):
                raise bad
            return x
        if f.kind == "bool":
            if not isinstance(v, bool):
                raise bad
            return v
        if f.kind in ("int", "float"):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) > 1e12:
                raise bad
            if f.kind == "float":
                return float(v)
            if v != int(v):
                raise bad
            return int(v)
        if f.kind == "str":
            return text(v)
        if f.kind != "list" or not isinstance(v, list) or len(v) > MAX_ITEMS:
            raise bad
        like = now if isinstance(now, list) and now else f.value
        if like and all(isinstance(x, (int, float)) for x in like):
            if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) <= 1e12 for x in v):
                raise bad
            floats = any(isinstance(x, float) for x in like)
            return [float(x) if floats else x for x in v]
        return [text(x) for x in v]

    def plan(self, data: dict) -> tuple[Snapshot, dict[str, Any], list[str], str]:
        """(읽은 것, 넣을 값, 새로 추가하는 이름, 만들 본문). 틀리면 AppError. 승인을 묻기 전에도 부름."""
        snap = self._snapshot()
        if data.get("base") != snap.base:
            raise AppError("settings_conflict")
        want, fill = data.get("changes"), data.get("fill")
        if not isinstance(want, dict) or len(want) > MAX_CHANGES or not isinstance(fill, bool):
            raise AppError("bad_value", "요청 형식이 올바르지 않습니다. 화면을 새로 고친 뒤 다시 하세요.")
        out: dict[str, Any] = {d: snap.fields[d].value for d in snap.fillable()} if fill else {}
        for d, v in want.items():
            f = snap.fields.get(d)
            if f is None:
                raise AppError("bad_value", "없는 설정입니다. 화면을 새로 고친 뒤 다시 하세요.")
            if f.kind == "other" or _kind(snap.values.get(d, f.value)) == "other":
                raise AppError("pc_only", f"{d} 는 서버 PC의 scripts\\timetable_edit.bat 에서 바꾸세요.")
            v = self._value(f, snap.values.get(d), v)
            can = choices(d, snap.values)
            if can is not None and v not in can:
                more = " 다른 모델은 config.toml 의 [admin_server] web_models 에 더하세요." if _MODEL.fullmatch(d) else ""
                raise AppError("settings_invalid", f"{d} 는 {', '.join(map(str, can)) or '웹에서 고를 수 있는 값이 없습니다'}"
                               + (" 가운데서 고르세요." if can else ".") + more)
            if d not in snap.values or v != snap.values[d] or HIDDEN.match(d):      # 가린 값은 '같다' 고 알려 주지 않음
                out[d] = v
            else:
                out.pop(d, None)
        if not out:
            raise AppError("bad_value", "바뀐 설정이 없습니다.")
        try:
            text = S.apply(snap.text, out, known=set(snap.fields))
        except S.SchemaError as exc:
            raise AppError("bad_value", f"{exc}") from exc
        before = set(S.problems(snap.text))
        fresh = [p for p in S.problems(text) if p not in before]          # 원래 있던 문제는 막지 않음
        if fresh:
            raise AppError("settings_invalid", " / ".join(fresh[:3]))
        return snap, out, [d for d in out if d not in snap.values], text

    @staticmethod
    def locked(data: dict) -> list[str]:
        """강한 승인이 필요한 설정의 이름."""
        want = data.get("changes")
        return [d for d in want if pc_only(str(d))] if isinstance(want, dict) else []

    def detail(self, data: dict) -> list[str]:
        """확인 메일에 적을 '무엇이 무엇으로'. 가린 값은 적지 않음."""
        snap, out, new, _text = self.plan(data)

        def show(d: str, v: Any) -> str:
            t = S.render(v)
            return "(값은 적지 않음)" if HIDDEN.match(d) else t if len(t) <= 300 else t[:300] + "…"
        named = [d for d in out if d in data["changes"]]
        rows = [f"{d}: {show(d, snap.values[d]) if d in snap.values else '(없음)'} → {show(d, out[d])}" for d in named]
        more = len(new) - sum(d in new for d in named)
        return rows + ([f"새 설정 {more}개를 기본값으로 추가"] if more else [])

    def describe(self, data: dict) -> str:
        """승인 화면과 활동 기록에 남길 요약. 글자 값은 개인정보일 수 있어 이름만."""
        _snap, out, new, _text = self.plan(data)
        named = [d for d in out if d in data["changes"]]
        shown = [f"{d}={S.render(out[d])}" if isinstance(out[d], (bool, int, float)) else d for d in named]
        more = len(new) - sum(d in new for d in named)
        return "설정 저장: " + ", ".join(
            [*shown[:20], *([f"그 밖에 {len(shown) - 20}개"] if len(shown) > 20 else []), *([f"새 설정 {more}개를 기본값으로 추가"] if more else [])])

    def write(self, data: dict, *, strong: bool = False) -> dict:
        from ..timetable import model as M
        locked = self.locked(data)
        if locked and not strong:
            raise AppError("pc_only", f"{locked[0]} 는 추가 인증이 있어야 바꿀 수 있습니다.")
        with self._lock:
            snap, _out, _new, text = self.plan(data)
            try:
                if Path(self._path()).read_bytes() != snap.raw:
                    raise AppError("settings_conflict")
                M.write_text(self._path(), text, original=snap.raw)
            except OSError as exc:
                raise AppError("save", getattr(exc, "why", "")) from exc
        return self.read()

    def seen(self) -> dict:
        """바뀐 예시를 확인함(내 값 유지). config.toml 은 건드리지 않음."""
        self._seen(self._snapshot(), write=True)
        return self.read()


def _state_dir() -> Path:
    from ..paths import Layout
    return Path(Layout(C.load(None, lenient=True).data_dir).state)
