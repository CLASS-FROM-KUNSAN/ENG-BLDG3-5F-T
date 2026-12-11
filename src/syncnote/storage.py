"""C: 가 모자랄 때: 비상 공간과 다른 드라이브로 넘기기.

왜: 실기 GYM-2F 는 2026-12-01~12-09 디스크가 가득 차, 합치기가 수십 번 실패하고 세그먼트가
몇 초~몇 분에 끊기고 소리 트랙이 빠진 채 올라갔습니다. 녹화는 남은 공간을 한 번도 보지
않았습니다(검색으로 확인 — ffmpeg 받기만 봄).

두 겹(사용자 결정: 비상 5GB · USB 포함 · 10GB 아래면 넘김):
  1. 비상 공간 — <data>/state/reserve.bin 을 미리 잡아 둡니다. C: 가 위험 수위(1GB)
     아래로 떨어지면 지워서 지금 녹화의 합치기·업로드가 끝나게 하고 GitHub 이슈
     (SYS.DISK.RESERVE_USED)로 알립니다. 공간이 돌아오면 다시 잡습니다. 비상 공간 자체가
     넘기기를 부르지 않게 '비상 크기 + 넘기기 기준' 만큼 비어 있을 때만 잡습니다.
  2. 다른 드라이브 — 녹화 폴더 드라이브가 기준(10GB) 아래면 **다음 세그먼트부터** 다른
     드라이브의 <드라이브>\\sync-note-overflow\\recordings\\ 에 같은 날짜·과목 구조로 씁니다.
     PC 에 붙박인 드라이브를 먼저, 없으면 USB 같은 이동식도(사용자 결정). 드라이브 글자는
     코드에 없습니다 — 그때그때 찾습니다. 쓴 적 있는 곳은 state 에 적어 두어 지킴이·복구가
     같이 봅니다(USB 를 뺐다 꽂아도 다시 찾음).
업로드·녹화는 어떤 경우에도 막지 않습니다. 남은 공간을 못 읽으면 예전처럼 C: 에 씁니다.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .logging_setup import get as get_logger

log = get_logger("storage")

GB = 1024 ** 3
RESERVE_FILE = "reserve.bin"
ROOTS_FILE = "overflow_roots.json"
DANGER_BYTES = 1 * GB           # 이 아래면 비상 공간을 풉니다
DRIVE_FIXED, DRIVE_REMOVABLE = 3, 2


@dataclass
class Settings:
    reserve_bytes: int = 5 * GB
    overflow_below: int = 10 * GB
    removable: bool = True
    dir_name: str = "sync-note-overflow"

    @classmethod
    def from_config(cls, cfg) -> Settings:
        g = cfg.get
        return cls(
            reserve_bytes=max(0, int(float(g("recording.storage.reserve_gb", 5)) * GB)),
            overflow_below=max(0, int(float(g("recording.storage.overflow_below_gb", 10)) * GB)),
            removable=bool(g("recording.storage.overflow_removable", True)),
            dir_name=str(g("recording.storage.overflow_dir_name", "sync-note-overflow") or "sync-note-overflow"),
        )


def free_bytes(path: Path) -> int | None:
    """path 가 있는(없으면 가장 가까운 상위) 드라이브의 남은 공간. 못 읽으면 None."""
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        return int(shutil.disk_usage(p).free)
    except OSError:
        return None


def _anchor(path: Path) -> str:
    """같은 드라이브인지 가리는 열쇠. 드라이브 글자가 있으면 그것으로(어느 OS 에서 돌려도 같게)."""
    from pathlib import PureWindowsPath

    drive = PureWindowsPath(str(path)).drive
    if drive:
        return drive.upper()
    return (Path(path).resolve().anchor or str(path)).upper()


def list_drives() -> list[tuple[Path, int]]:
    """(드라이브 뿌리, 종류) — Windows 에서만. 붙박이(3)·이동식(2)만."""
    if os.name != "nt":
        return []
    import ctypes

    k = ctypes.windll.kernel32
    mask = k.GetLogicalDrives()
    out = []
    for i in range(26):
        if mask & (1 << i):
            root = f"{chr(65 + i)}:\\"
            kind = k.GetDriveTypeW(ctypes.c_wchar_p(root))
            if kind in (DRIVE_FIXED, DRIVE_REMOVABLE):
                out.append((Path(root), int(kind)))
    return out


# ---------------------------------------------------------------------------
#  다른 드라이브로 넘기기
# ---------------------------------------------------------------------------

def overflow_root(drive: Path, s: Settings) -> Path:
    return Path(drive) / s.dir_name / "recordings"


def pick_root(primary: Path, s: Settings, *, drives=None, free=free_bytes) -> Path:
    """이번 세그먼트를 쓸 녹화 뿌리. primary 가 넉넉하면 그대로."""
    have = free(primary)
    if have is None or s.overflow_below <= 0 or have >= s.overflow_below:
        return Path(primary)
    here = _anchor(primary)
    drives = list_drives() if drives is None else drives
    order = [d for d, k in drives if k == DRIVE_FIXED] + \
            ([d for d, k in drives if k == DRIVE_REMOVABLE] if s.removable else [])
    best: tuple[int, Path] | None = None
    for d in order:
        if _anchor(d) == here:
            continue
        f = free(d)
        if f is None:
            continue
        if f >= s.overflow_below:
            log.warning("녹화 드라이브 남은 공간 %.1fGB < %.0fGB — 다음 세그먼트를 %s 에 씁니다",
                        have / GB, s.overflow_below / GB, d)
            return overflow_root(d, s)
        if f > have and (best is None or f > best[0]):
            best = (f, d)
    if best is not None and best[0] > have + DANGER_BYTES:
        log.warning("기준을 넘는 드라이브가 없어 가장 넉넉한 %s(%.1fGB)에 씁니다", best[1], best[0] / GB)
        return overflow_root(best[1], s)
    return Path(primary)


def segment_dir(session_dir: Path, recordings: Path, state_dir: Path, s: Settings, **kw) -> Path:
    """세션 폴더(녹화 뿌리 아래)를 이번 세그먼트가 쓸 곳으로 — 다른 드라이브면 같은 구조로."""
    root = pick_root(recordings, s, **kw)
    if Path(root) == Path(recordings):
        return Path(session_dir)
    try:
        rel = Path(session_dir).relative_to(recordings)
    except ValueError:
        return Path(session_dir)
    target = Path(root) / rel
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log.error("다른 드라이브에 폴더를 만들지 못해 원래 자리에 씁니다(%s): %s", target, exc)
        return Path(session_dir)
    remember_root(state_dir, Path(root))
    return target


def remember_root(state_dir: Path, root: Path) -> None:
    roots = known_roots(state_dir, existing_only=False)
    if str(root) not in [str(r) for r in roots]:
        roots.append(Path(root))
        Path(state_dir).mkdir(parents=True, exist_ok=True)
        (Path(state_dir) / ROOTS_FILE).write_text(
            json.dumps([str(r) for r in roots], ensure_ascii=False, indent=1), encoding="utf-8")


def known_roots(state_dir: Path, *, existing_only: bool = True) -> list[Path]:
    try:
        raw = json.loads((Path(state_dir) / ROOTS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    roots = [Path(r) for r in raw if isinstance(r, str)]
    return [r for r in roots if r.is_dir()] if existing_only else roots


def all_recording_roots(layout) -> list[Path]:
    """녹화 뿌리 전부 — 기본 + 넘겨 쓴 적 있는 다른 드라이브(지금 꽂혀 있는 것)."""
    out = [Path(layout.recordings)]
    for r in known_roots(layout.state):
        if r not in out:
            out.append(r)
    return out


# ---------------------------------------------------------------------------
#  비상 공간
# ---------------------------------------------------------------------------

def reserve_path(state_dir: Path) -> Path:
    return Path(state_dir) / RESERVE_FILE


def ensure_reserve(state_dir: Path, s: Settings, *, free=free_bytes) -> bool:
    """비상 공간을 잡아 둡니다(없으면). 넉넉할 때만 — 비상 공간이 넘기기를 부르지 않게."""
    p = reserve_path(state_dir)
    if s.reserve_bytes <= 0:
        p.unlink(missing_ok=True)
        return False
    if p.exists() and p.stat().st_size == s.reserve_bytes:
        return True
    have = free(state_dir)
    if have is None or have + (p.stat().st_size if p.exists() else 0) < s.reserve_bytes + s.overflow_below:
        return p.exists()
    try:
        Path(state_dir).mkdir(parents=True, exist_ok=True)
        with p.open("wb") as fh:
            fh.truncate(s.reserve_bytes)          # NTFS 는 실제로 공간을 잡음(내용은 0)
        log.info("비상 공간 %.0fGB 를 잡아 두었습니다: %s", s.reserve_bytes / GB, p)
        return True
    except OSError as exc:
        p.unlink(missing_ok=True)
        log.warning("비상 공간을 잡지 못했습니다: %s", exc)
        return False


def release_reserve_if_low(state_dir: Path, near: Path | None = None, *, need: int = 0,
                           free=free_bytes) -> bool:
    """비상 공간과 같은 드라이브가 위험 수위면 풉니다. 풀었으면 True(→ GitHub 이슈)."""
    p = reserve_path(state_dir)
    if not p.exists():
        return False
    if near is not None and _anchor(near) != _anchor(p):
        return False                               # 다른 드라이브 일 — 풀어 봐야 소용없음
    have = free(p.parent)
    if have is None or have >= max(DANGER_BYTES, need):
        return False
    size = p.stat().st_size
    try:
        p.unlink()
    except OSError as exc:
        log.error("비상 공간을 풀지 못했습니다: %s", exc)
        return False
    log.error("디스크가 위험 수위(남은 %.2fGB)라 비상 공간 %.0fGB 를 풀었습니다 — 디스크를 정리하세요. "
              "공간이 돌아오면 다시 잡습니다.", have / GB, size / GB,
              extra={"incident": "SYS.DISK.RESERVE_USED"})
    return True
