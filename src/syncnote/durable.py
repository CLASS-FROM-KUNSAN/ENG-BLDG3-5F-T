"""정전·예기치 않은 종료에도 반쪽 파일이 남지 않게 쓰기(사용자 결정 2026-12-14, 정규화 C).

그냥 write_bytes/write_text 는 운영체제 캐시에만 쓰고 돌아옵니다. 그때 전원이 나가면 Windows 는
'길이 0' 이나 반쯤 쓴 파일을 남길 수 있습니다 — 암호 파일이 그러면 컨테이너를 못 엽니다.
그래서: 같은 폴더의 임시 파일에 쓰고 → flush + fsync(디스크까지) → os.replace(원자적 바꿔치기).
바꿔치기 전에 죽으면 옛 파일이 그대로, 뒤에 죽으면 새 파일이 온전히 남습니다.
os.replace 는 숨김 파일 위에도 되지만 결과는 숨김이 풀려서(실측) 필요하면 다시 숨깁니다.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path


def durable_write(path: Path, data: bytes, *, hidden: bool = False) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if hidden:
        _hide(path)
    _fsync_dir(path.parent)


def durable_write_text(path: Path, text: str, *, hidden: bool = False) -> None:
    durable_write(path, text.encode("utf-8"), hidden=hidden)


def _hide(path: Path) -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        k = ctypes.windll.kernel32
        attrs = k.GetFileAttributesW(str(path))
        if attrs != 0xFFFFFFFF:
            k.SetFileAttributesW(str(path), attrs | 0x2)
    except Exception:  # noqa: BLE001 — 숨김은 꾸밈, 실패해도 내용은 온전
        pass


def _fsync_dir(d: Path) -> None:
    """POSIX: 폴더 항목(바꿔치기)도 디스크까지. Windows(NTFS)는 메타데이터를 저널링하고
    폴더 핸들 fsync 를 지원하지 않아 건너뜀."""
    if os.name == "nt":
        return
    try:
        fd = os.open(str(d), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass
