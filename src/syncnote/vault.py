"""다른 드라이브로 넘긴 녹화를 VeraCrypt 암호 컨테이너에 — 녹화한 PC 사용자만 읽고 씀.

사용자 결정(2026-12-12):
  - C: 가 모자라 다른 드라이브(storage.py)에 쓸 때 VeraCrypt 가상 볼륨 안에 씁니다.
    Windows Home 에는 EFS·BitLocker 가 없어서입니다. 다른 PC 에 꽂으면 읽을 수도 없습니다.
  - 컨테이너는 세그먼트마다 하나, 암호도 하나씩(무작위). 업로드가 끝나면 모두 지웁니다.
  - 암호는 올리는 파일의 메타데이터에도 남깁니다 — 세그먼트마다 따로라서, 공개 저장소에
    남아도 이미 올라간 그 녹화만 열 수 있습니다(더 드러나는 것 없음).
  - 만든 파일은 모두 숨김(hidden).
  - VeraCrypt 가 없으면 winget 으로 조용히 설치를 시도하고, 안 되면 다른 드라이브에 쓰지 않고
    C: 에 계속 씁니다(암호 없이 다른 드라이브에 두지 않음).

'그 PC 의 그 사용자만':
  - 암호는 PC 에 Windows DPAPI(사용자 범위)로 봉인해 둡니다. 같은 PC 의 같은 Windows
    계정만 풀 수 있고, 다른 PC·다른 계정은 풀지 못합니다.
  - 컨테이너 파일이 NTFS 위에 있으면 접근 목록(ACL)도 그 사용자만으로 좁힙니다(FAT/exFAT USB
    에는 ACL 이 없어 암호화가 유일한 보호입니다).
  - 마운트돼 있는 동안 그 드라이브 글자는 그 PC 의 다른 로그온 사용자에게도 보입니다. 그래서
    녹화·업로드에 필요한 동안만 마운트하고 끝나면 바로 해제합니다.

드라이브 글자는 26개뿐이라 세그먼트마다 하나씩 마운트해 두지 않습니다. 쓰는 동안·올리는
동안만 마운트하고 해제합니다.
"""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .logging_setup import get as get_logger

log = get_logger("vault")

SUFFIX = ".hc"
VAULT_DIR = ".v"                          # 다른 드라이브의 sync-note-overflow 아래(숨김)
KEY_DIR = "vault_keys"                    # <data>/state 아래 — DPAPI 로 봉인한 암호
DEFAULT_SIZE = "8G"                       # 동적(필요한 만큼 커짐) — NTFS 에서
FIXED_SIZE = "2G"                         # exFAT/FAT 는 동적이 안 됨 — 세그먼트 하나면 충분
FILE_ATTRIBUTE_HIDDEN = 0x2
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class VaultUnavailable(RuntimeError):
    """VeraCrypt 를 쓸 수 없음 — 다른 드라이브에 쓰지 않고 원래 자리에."""


# ---------------------------------------------------------------------------
#  DPAPI — 이 PC 의 이 Windows 사용자만 풀 수 있게 봉인
# ---------------------------------------------------------------------------

class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def protect(data: bytes) -> bytes:
    if os.name != "nt":
        raise VaultUnavailable("DPAPI 는 Windows 에서만")
    out = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(_blob(data)), None, None, None, None,
                                                  0x1, ctypes.byref(out)):     # UI_FORBIDDEN
        raise OSError(ctypes.GetLastError(), "CryptProtectData 실패")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def unprotect(data: bytes) -> bytes:
    if os.name != "nt":
        raise VaultUnavailable("DPAPI 는 Windows 에서만")
    out = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(_blob(data)), None, None, None, None,
                                                    0x1, ctypes.byref(out)):
        raise OSError(ctypes.GetLastError(), "CryptUnprotectData 실패(다른 PC·다른 계정)")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


# ---------------------------------------------------------------------------
#  숨김 · 접근 목록
# ---------------------------------------------------------------------------

def hide(path: Path) -> None:
    """숨김 속성(사용자 결정: 전부 숨김). 실패해도 넘어갑니다."""
    if os.name != "nt":
        return
    try:
        k = ctypes.windll.kernel32
        attrs = k.GetFileAttributesW(str(path))
        if attrs != 0xFFFFFFFF:
            k.SetFileAttributesW(str(path), attrs | FILE_ATTRIBUTE_HIDDEN)
    except Exception as exc:  # noqa: BLE001
        log.debug("숨기지 못함(%s): %s", path, exc)


def is_hidden(path: Path) -> bool:
    if os.name != "nt":
        return False
    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
    return attrs != 0xFFFFFFFF and bool(attrs & FILE_ATTRIBUTE_HIDDEN)


def owner_only(path: Path) -> bool:
    """NTFS 면 이 사용자만 읽고 쓰게(상속 끊고 현재 사용자 전체 권한만). FAT/exFAT 면 False."""
    if os.name != "nt":
        return False
    user = os.environ.get("USERNAME", "")
    if not user:
        return False
    r = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(F)"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=_NO_WINDOW)
    return r.returncode == 0


def filesystem_of(path: Path) -> str:
    """드라이브의 파일 시스템 이름(NTFS/exFAT/FAT32). 모르면 ''."""
    if os.name != "nt":
        return ""
    root = Path(path).resolve().anchor or str(path)[:3]
    name = ctypes.create_unicode_buffer(64)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, None, None,
                                                      None, name, 64)
    return name.value if ok else ""


# ---------------------------------------------------------------------------
#  VeraCrypt
# ---------------------------------------------------------------------------

@dataclass
class Tools:
    veracrypt: Path
    formatter: Path


def find_tools() -> Tools | None:
    for base in (os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                 os.environ.get("PROGRAMW6432", r"C:\Program Files"),
                 os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")):
        d = Path(base) / "VeraCrypt"
        if (d / "VeraCrypt.exe").is_file() and (d / "VeraCrypt Format.exe").is_file():
            return Tools(d / "VeraCrypt.exe", d / "VeraCrypt Format.exe")
    exe = shutil.which("VeraCrypt.exe")
    if exe and (Path(exe).with_name("VeraCrypt Format.exe")).is_file():
        return Tools(Path(exe), Path(exe).with_name("VeraCrypt Format.exe"))
    return None


def install_with_winget(timeout: int = 600) -> bool:
    """사용자 결정: 없으면 winget 으로 조용히 설치 시도. 관리자 권한이 필요할 수 있음."""
    if os.name != "nt" or not shutil.which("winget"):
        return False
    log.warning("VeraCrypt 가 없어 winget 으로 설치를 시도합니다(관리자 권한이 필요할 수 있음)")
    try:
        r = subprocess.run(["winget", "install", "--id", "IDRIX.VeraCrypt", "-e", "--silent",
                            "--accept-package-agreements", "--accept-source-agreements"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.error("VeraCrypt 설치 실패: %s", exc)
        return False
    if r.returncode != 0:
        log.error("VeraCrypt 설치 실패(코드 %s): %s", r.returncode, (r.stdout + r.stderr).strip()[-300:])
    return find_tools() is not None


def ensure_tools(*, install=install_with_winget) -> Tools:
    t = find_tools()
    if t is None and install():
        t = find_tools()
    if t is None:
        raise VaultUnavailable("VeraCrypt 를 쓸 수 없습니다(설치되지 않음)")
    return t


def create_cmd(t: Tools, container: Path, password: str, *, dynamic: bool, filesystem: str) -> list[str]:
    cmd = [str(t.formatter), "/create", str(container), "/password", password,
           "/size", DEFAULT_SIZE if dynamic else FIXED_SIZE,
           "/encryption", "AES", "/hash", "sha512", "/filesystem", filesystem,
           "/quick", "/force", "/silent"]
    if dynamic:
        cmd.insert(cmd.index("/quick"), "/dynamic")
    return cmd


def mount_cmd(t: Tools, container: Path, password: str, letter: str) -> list[str]:
    return [str(t.veracrypt), "/volume", str(container), "/letter", letter, "/password", password,
            "/hash", "sha512", "/quit", "/silent", "/nowaitdlg"]


def dismount_cmd(t: Tools, letter: str) -> list[str]:
    return [str(t.veracrypt), "/dismount", letter, "/quit", "/silent", "/force"]


def free_letter() -> str:
    """비어 있는 드라이브 글자(Z 부터 거꾸로). 없으면 VaultUnavailable."""
    used = 0
    if os.name == "nt":
        used = ctypes.windll.kernel32.GetLogicalDrives()
    for i in range(25, 3, -1):                    # Z..E
        if not used & (1 << i):
            return chr(65 + i)
    raise VaultUnavailable("빈 드라이브 글자가 없습니다")


def _run(cmd: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess:
    # 암호가 명령줄에 들어갑니다 — 로그에는 남기지 않습니다.
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, creationflags=_NO_WINDOW)


# ---------------------------------------------------------------------------
#  컨테이너 하나 = 세그먼트 하나
# ---------------------------------------------------------------------------

@dataclass
class Vault:
    container: Path
    key_file: Path
    letter: str = ""

    @property
    def name(self) -> str:
        return self.container.stem

    @property
    def mounted_root(self) -> Path:
        return Path(f"{self.letter}:\\")

    def password(self) -> str:
        return unprotect(self.key_file.read_bytes()).decode("utf-8")


def key_path(state_dir: Path, name: str) -> Path:
    return Path(state_dir) / KEY_DIR / f"{name}.key"


def create(overflow_base: Path, state_dir: Path, name: str, *, tools: Tools | None = None,
           run=_run) -> Vault:
    """<다른 드라이브>\\sync-note-overflow\\.v\\<name>.hc 를 만들고 암호를 봉인해 둡니다."""
    t = tools or ensure_tools()
    vdir = Path(overflow_base) / VAULT_DIR
    vdir.mkdir(parents=True, exist_ok=True)
    hide(Path(overflow_base))
    hide(vdir)
    container = vdir / f"{name}{SUFFIX}"
    password = secrets.token_urlsafe(32)
    kp = key_path(state_dir, name)
    kp.parent.mkdir(parents=True, exist_ok=True)
    kp.write_bytes(protect(password.encode("utf-8")))
    fs = filesystem_of(container)
    dynamic = fs.upper() == "NTFS"
    r = run(create_cmd(t, container, password, dynamic=dynamic, filesystem="NTFS" if dynamic else "exFAT"),
            timeout=900)
    if r.returncode != 0 or not container.exists():
        kp.unlink(missing_ok=True)
        raise VaultUnavailable(f"암호 컨테이너를 만들지 못했습니다(코드 {r.returncode})")
    hide(container)
    if dynamic and not owner_only(container):
        log.warning("컨테이너 접근 목록을 좁히지 못했습니다(암호화는 그대로): %s", container.name)
    return Vault(container, kp)


def mount(v: Vault, *, tools: Tools | None = None, run=_run, wait_s: float = 15.0) -> Vault:
    t = tools or ensure_tools()
    letter = free_letter()
    r = run(mount_cmd(t, v.container, v.password(), letter))
    root = Path(f"{letter}:\\")
    deadline = time.time() + wait_s
    while r.returncode == 0 and not root.exists() and time.time() < deadline:
        time.sleep(0.5)
    if r.returncode != 0 or not root.exists():
        raise VaultUnavailable(f"암호 컨테이너를 마운트하지 못했습니다(코드 {r.returncode}): {v.name}")
    v.letter = letter
    return v


def dismount(v: Vault, *, tools: Tools | None = None, run=_run) -> bool:
    if not v.letter:
        return True
    t = tools or ensure_tools()
    r = run(dismount_cmd(t, v.letter))
    if r.returncode == 0:
        v.letter = ""
        return True
    log.error("암호 컨테이너 해제 실패(코드 %s): %s", r.returncode, v.name)
    return False


def destroy(v: Vault, **kw) -> bool:
    """업로드가 끝난 뒤: 해제하고 컨테이너와 봉인한 암호를 지웁니다(사용자 결정)."""
    if v.letter and not dismount(v, **kw):
        return False
    try:
        v.container.unlink(missing_ok=True)
        v.key_file.unlink(missing_ok=True)
    except OSError as exc:
        log.error("암호 컨테이너를 지우지 못했습니다(%s): %s", v.name, exc)
        return False
    return True


def pending(overflow_bases: list[Path], state_dir: Path) -> list[Vault]:
    """아직 지워지지 않은 컨테이너(올릴 것이 남았을 수 있음)."""
    out = []
    for base in overflow_bases:
        for c in sorted((Path(base) / VAULT_DIR).glob(f"*{SUFFIX}")):
            kp = key_path(state_dir, c.stem)
            if kp.exists():
                out.append(Vault(c, kp))
    return out


def metadata(v: Vault) -> dict:
    """올리는 파일의 메타데이터에 남길 것(사용자 결정). 세그먼트마다 다른 암호라 이미 올라간
    그 녹화만 열 수 있습니다."""
    return {"syncnote_vault": v.container.name, "syncnote_vault_password": v.password()}


def manifest(v: Vault, files: list[Path]) -> str:
    return json.dumps({"vault": v.container.name, "files": [str(f) for f in files]}, ensure_ascii=False)


def bases(layout) -> list[Path]:
    """컨테이너가 있을 수 있는 곳 — 넘겨 쓴 적 있는 드라이브의 sync-note-overflow."""
    from .storage import known_roots

    return [Path(r).parent for r in known_roots(layout.state, existing_only=False)]


def find(layout, name: str) -> Vault | None:
    for base in bases(layout):
        c = Path(base) / VAULT_DIR / f"{name}{SUFFIX}"
        kp = key_path(layout.state, name)
        if c.exists() and kp.exists():
            return Vault(c, kp)
    return None


def open_by_name(layout, name: str, **kw) -> Vault | None:
    """이름으로 찾아 마운트. 못 찾거나(드라이브 빠짐) 못 열면 None — 호출자가 다음에 다시."""
    v = find(layout, name)
    if v is None:
        return None
    try:
        return mount(v, **kw)
    except Exception as exc:  # noqa: BLE001
        log.warning("암호 컨테이너를 열지 못했습니다(%s): %s", name, exc)
        return None
