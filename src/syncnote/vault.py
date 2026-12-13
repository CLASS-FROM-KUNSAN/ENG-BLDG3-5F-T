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


def _is_windows() -> bool:
    """Windows 인가. 테스트가 os.name 을 직접 바꾸면 pathlib 까지 흔들려(실측 CI 깨짐) 이걸 씁니다."""
    return os.name == "nt"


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


def is_admin() -> bool:
    """이 프로세스가 이미 관리자 권한으로 돌고 있는가."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def ensure_tools() -> Tools:
    """설치돼 있으면 그 경로를, 없으면 VaultUnavailable. **설치는 하지 않습니다.**

    녹화 핫패스(_segment_dir → create → ensure_tools)에서 불립니다. 사용자 결정(2026-12-12):
    설치는 녹화와 완전히 분리해 doctor·setup 에서만(install_veracrypt). 녹화 중에는 없으면
    그냥 C: 로 물러섭니다 — winget·UAC·다운로드가 녹화 시작을 지연시키지 않게.
    """
    t = find_tools()
    if t is None:
        raise VaultUnavailable("VeraCrypt 를 쓸 수 없습니다(설치되지 않음 — doctor·setup 에서 설치)")
    return t


# ---------------------------------------------------------------------------
#  설치 — 녹화와 분리된 경로(doctor·setup)에서만 부릅니다
# ---------------------------------------------------------------------------
# 공식 MSI(Launchpad). winget 은 이 환경에서 UAC·마법사 창을 기다리며 멈추는 일이 잦아(실측),
# 서명을 확인한 MSI 의 실제 설치 마법사 창을 띄워 UI Automation 으로 눌러 설치합니다(/qn 안 씀). 버전·주소는 환경변수로 덮을 수 있습니다.
MSI_VERSION = "1.26.31"
MSI_URL = (f"https://github.com/veracrypt/VeraCrypt/releases/download/"
           f"VeraCrypt_{MSI_VERSION}/VeraCrypt_Setup_x64_{MSI_VERSION}.msi")
MSI_SIGNER = "IDRIX"            # Authenticode 서명자(인증서 주체)에 이 문자열이 있어야 실행
# 핀한 SHA-256(VeraCrypt_Setup_x64_1.26.31.msi). 실측으로 공식 GitHub 다운로드·사용자 업로드가
# 동일함을 확인. 버전(MSI_VERSION)을 올리면 이 값도 함께 바꿉니다. 빈 문자열이면 해시 검사 생략.
MSI_SHA256 = "6b0dbcc1d6910ec9f045689dd29172b4ae825b5fdcdae1a2d5f1e5b692782265"
_install_tried = False


def _download(url: str, dest: Path, timeout: int) -> bool:
    import urllib.request

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "syncnote"})
        with urllib.request.urlopen(req, timeout=timeout) as r, dest.open("wb") as f:  # noqa: S310
            shutil.copyfileobj(r, f)
    except Exception as exc:  # noqa: BLE001 — 네트워크 차단·지연 등: 설치 안 함
        log.error("VeraCrypt MSI 를 내려받지 못했습니다(%s): %s", url, exc)
        dest.unlink(missing_ok=True)
        return False
    return dest.exists() and dest.stat().st_size > 0


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_msi(path: Path, signer: str) -> bool:
    """핀한 SHA-256(버전 고정이라 알 때)과 Authenticode 서명(서명자)을 둘 다 확인."""
    if MSI_SHA256 and _sha256(path).lower() != MSI_SHA256.lower():
        log.error("MSI 해시가 핀한 값과 다릅니다 — 설치하지 않습니다: %s", path.name)
        return False
    return _signed_by(path, signer)


def _signed_by(path: Path, signer: str) -> bool:
    """Authenticode 서명이 유효하고 서명자가 signer 인지(powershell). 아니면 실행하지 않습니다."""
    ps = (f"$s = Get-AuthenticodeSignature -LiteralPath '{path}'; "
          f"if ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -like '*{signer}*') "
          f"{{ exit 0 }} else {{ Write-Output $s.Status; Write-Output $s.SignerCertificate.Subject; exit 1 }}")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.error("MSI 서명을 확인하지 못했습니다: %s", exc)
        return False
    if r.returncode != 0:
        log.error("MSI 서명이 유효하지 않거나 서명자가 %s 가 아닙니다 — 설치하지 않습니다: %s",
                  signer, (r.stdout or "").strip())
    return r.returncode == 0


def wizard_script() -> Path:
    return Path(__file__).resolve().parents[2] / "scripts" / "vault_wizard_install.ps1"


def _run_wizard(msi: Path, timeout: int) -> None:
    """실제 MSI 설치 마법사 창을 띄우고 UI Automation 으로 버튼을 눌러 설치(사용자 결정 2026-12-13,
    /qn 무음 설치 안 씀). scripts/vault_wizard_install.ps1 이 관리자 아니면 스스로 UAC 승격합니다
    (UIPI 때문에 승격된 마법사는 승격된 프로세스만 누를 수 있음). 성공은 find_tools() 로 판정."""
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(wizard_script()),
           "-Msi", str(msi), "-TimeoutSec", str(max(60, int(timeout)))]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout + 120, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.error("VeraCrypt 설치 마법사 자동화가 끝나지 않았습니다: %s", exc)
        return
    if r.returncode != 0:
        log.error("VeraCrypt 설치 마법사 자동화 실패(code %s): %s", r.returncode,
                  (r.stdout or r.stderr or "").strip()[-800:])


def local_msi() -> Path | None:
    """PC 에 미리 둔 MSI(오프라인·망 차단 PC 용). env SYNCNOTE_VERACRYPT_MSI_PATH 먼저,
    없으면 저장소 옆 tools/veracrypt/*.msi. tools/ 는 .gitignore 라 저장소에 올라가지 않습니다."""
    env = os.environ.get("SYNCNOTE_VERACRYPT_MSI_PATH")
    cands = [Path(env)] if env else []
    root = Path(__file__).resolve().parents[2]
    cands += sorted((root / "tools" / "veracrypt").glob("*.msi"))
    for c in cands:
        if c.is_file():
            return c
    return None


def part_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "vendor" / "veracrypt"


def reassemble_parts(dest_dir: Path) -> Path | None:
    """저장소에 넣어 둔 조각(vendor/veracrypt/<이름>.001..)을 하나의 MSI 로 합칩니다.

    클론만 하면 외부 다운로드 없이 설치할 수 있게 조각을 저장소에 둡니다(README 참고). 조각은
    그대로 두고 dest_dir 에 복원본을 만듭니다. 조각이 없으면 None(그때는 다운로드로).
    """
    parts = sorted(p for p in part_dir().glob("*.msi.[0-9][0-9][0-9]") if p.is_file())
    if not parts:
        return None
    name = parts[0].name.rsplit(".", 1)[0]          # <...>.msi.001 -> <...>.msi
    dest = Path(dest_dir) / name
    with dest.open("wb") as out:
        for p in parts:
            out.write(p.read_bytes())
    return dest


def install_veracrypt(*, timeout: int = 180, url: str | None = None, download=_download,
                      verify=_verify_msi, run=_run_wizard) -> bool:
    """VeraCrypt 를 설치합니다(doctor·setup 전용 — 녹화 경로에서는 부르지 않습니다).

    순서(사용자 결정 2026-12-12):
      0) 이미 설치돼 있으면 아무것도 하지 않음(find_tools 최상단).
      1) 이 프로세스에서 한 번만 시도(캐싱 가드).
      2) PC 에 미리 둔 MSI(tools/veracrypt/ 또는 SYNCNOTE_VERACRYPT_MSI_PATH)가 있으면 그것으로,
         없으면 공식 MSI 를 내려받아 — 둘 다 **SHA-256 핀 + Authenticode 서명(IDRIX) 확인** 후
         실제 설치 마법사 창을 띄워 UI Automation 으로 Next·동의·Install·Finish 를 누릅니다(/qn 무음
         설치 안 씀 — 2026-12-13). 관리자가 아니면 UAC(RunAs)로 승격. UAC 를 띄울 수 없는 세션이면
         실패하고 넘어갑니다.
    """
    global _install_tried
    if find_tools() is not None:          # 0) 최상단: 이미 있으면 설치 로직을 타지 않음
        return True
    if not _is_windows():
        return False
    if _install_tried:                    # 1) 프로세스당 1회
        return False
    _install_tried = True

    local = local_msi()
    if local is not None:
        log.warning("VeraCrypt 가 없어 미리 둔 MSI 로 설치합니다(서명 확인 후 설치 마법사 자동 진행): %s", local)
        if verify(local, MSI_SIGNER):
            run(local, timeout)
        return find_tools() is not None

    import tempfile

    work = Path(tempfile.mkdtemp(prefix="vc-"))
    try:
        parts_msi = reassemble_parts(work)
        if parts_msi is not None:
            log.warning("VeraCrypt 가 없어 저장소 조각을 합쳐 설치합니다(서명 확인 후 설치 마법사 자동 진행): %s", parts_msi.name)
            if verify(parts_msi, MSI_SIGNER):
                run(parts_msi, timeout)
            return find_tools() is not None
        msi_url = url or os.environ.get("SYNCNOTE_VERACRYPT_MSI_URL") or MSI_URL
        tmp = work / Path(msi_url).name.split("?")[0]
        log.warning("VeraCrypt 가 없어 공식 MSI 로 설치합니다(서명 확인 후 설치 마법사 자동 진행): %s", msi_url)
        if not download(msi_url, tmp, timeout):
            return False
        if not verify(tmp, MSI_SIGNER):
            return False
        run(tmp, timeout)
    finally:
        try:
            shutil.rmtree(work, ignore_errors=True)
        except OSError:
            pass
    return find_tools() is not None


def reset_install_attempt() -> None:
    """설치를 다시 시도할 수 있게(관리자가 설치한 뒤 등). 주로 테스트·긴 실행용."""
    global _install_tried
    _install_tried = False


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


def status_line(layout) -> str:
    """doctor 용 한 줄: 설치 여부와 쓰고 있는 암호 컨테이너 수."""
    tools = find_tools()
    where = "설치됨" if tools else "없음(다른 드라이브로 넘길 때만 필요)"
    try:
        n = len(pending(bases(layout), layout.state))
    except Exception:  # noqa: BLE001
        n = 0
    extra = f" · 열려 있는 암호 컨테이너 {n}개" if n else ""
    return f"VeraCrypt {where}{extra}"


def main(argv: list[str] | None = None) -> int:
    """녹화와 분리된 설치·점검 경로(doctor·setup 에서 부름). 녹화 중에는 쓰지 않습니다.

        python -m syncnote.vault            설치 여부만
        python -m syncnote.vault --install  없으면 설치(관리자가 아니면 UAC 승격)
    """
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    t = find_tools()
    if "--install" in args and t is None:
        print("VeraCrypt 가 없어 설치합니다(공식 MSI, 서명 확인 후 설치 마법사를 띄워 자동 진행)…")
        reset_install_attempt()
        install_veracrypt(timeout=int(os.environ.get("SYNCNOTE_VERACRYPT_TIMEOUT") or 300))
        t = find_tools()
    print(f"VeraCrypt: {'설치됨 — ' + str(t.veracrypt) if t else '설치되지 않음'}")
    if t is None and "--install" in args:
        print("설치하지 못했습니다. 관리자 PowerShell 에서 직접: "
              "winget install --id IDRIX.VeraCrypt -e  (또는 공식 MSI)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
