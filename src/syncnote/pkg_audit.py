"""dist-info/RECORD 를 대조해 '파일이 사라진' 패키지를 찾아 핀 버전 그대로 되살린다.

[왜 pkg_verify 로는 부족한가 — 2026-12-10 실제 사고에서 드러남]
  pkg_verify 는 CRITICAL 목록을 **top-level import** 해 본다. 그런데 관측된 손상은
  패키지 **안쪽 파일만** 사라지는 형태였다.
    - `import pygments` 는 되는데 `pygments.lexers._mapping` 이 없어 pytest 가 죽음
    - `import PySide6` 는 되는데 `PySide6.QtCore` 가 없어 시간표 편집기가 죽음
    - `import pip` 은 되는데 `pip._vendor.rich._emoji_codes` 가 없어 **pip 자체가 죽음**
  top-level import 는 이 셋을 모두 통과시킨다. 게다가 손상은 CRITICAL 7개 밖(의존성)으로
  퍼져 53개 배포에 걸쳐 있었고, typing_extensions 하나가 사라진 탓에 torch·pydantic·
  fastapi 등 20여 개가 **연쇄로** 죽어 원인이 가려졌다.

[이 모듈의 방법]
  pip 로 설치된 모든 배포는 `<이름>-<버전>.dist-info/RECORD` 에 자기가 설치한 파일 목록을
  남긴다. 그 목록을 파일 시스템과 대조하면 **패키지 목록을 하드코딩하지 않고도, 안쪽 파일
  까지** 손상을 찾아낸다. 버전은 dist-info 폴더 이름에서 그대로 나오므로 **핀 버전으로**
  되살린다 — pkg_verify 의 `--force-reinstall <이름>` 은 최신 버전을 끌어와
  `playwright>=1.44,<1.65` 같은 의도된 핀을 조용히 깨뜨릴 수 있다.

  둘은 상호 보완이다. RECORD 대조는 '사라진 파일' 을 잡고, import 검증은 '파일은 있는데
  못 불러오는' 것(ABI·DLL 불일치 등)을 잡는다. 그래서 repair_env.ps1 은 둘을 이어 돌린다.

[안전 장치 — 무인 교실 PC 에서 이게 더 중요하다]
  - 라이브 녹화/중계 중에는 **아무것도 바꾸지 않고** 미룬다. 재설치는 (a) 녹화가 쓰는
    numpy·soundcard 를 갈아치워 녹음을 깨고, (b) Windows 파일 잠금 때문에 어차피 실패한다
    (WinError 5/32 — deferred_install 이 문서화한 그 문제).
  - 기본 범위는 requirements.txt 의 전이 폐쇄(project)다. 무인 PC 가 종량제 회선에서
    torch·CUDA 휠 수 GB 를 받는 일은 없어야 한다. 전체는 `--scope all` 로 명시해야 한다.
  - pip 실패·오프라인은 보고만 하고 넘어간다. 복구가 녹화나 doctor 를 깨뜨리면 안 된다.

CLI:
  python -m syncnote.pkg_audit                      # 상태만 (rc 0 깨끗 / 1 손상)
  python -m syncnote.pkg_audit --heal               # 핀 버전으로 복구, 연쇄만큼 반복
  python -m syncnote.pkg_audit --heal --scope all   # 전체 배포 대상
  python -m syncnote.pkg_audit --json               # 기계 판독용

ASCII 콘솔 안전(cp949).
"""

from __future__ import annotations

import argparse
import csv
import io
import json as _json
import re
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

# RECORD 에 적혀 있어도 없는 것이 정상인 항목.
#   .pyc/__pycache__ : PYTHONDONTWRITEBYTECODE=1 이면 아예 안 생긴다(이 프로젝트가 켠다).
#   '../' 로 시작    : Scripts\*.exe 처럼 site-packages 밖에 깔리는 것 — 여기서 판정하지 않음.
_SKIP_SUFFIX = (".pyc", ".pyo")

# 범위를 project 로 좁혀도 항상 포함하는 부트스트랩 배포. 이게 깨지면 복구 자체가 불가능.
_ALWAYS = ("pip", "setuptools", "wheel")

# 라이브 오디오 캡처 잠금. recording.lock = 강의 녹화·중계, alfred.lock = Alfred.
# (vbcable_fetch._active_capture 와 같은 판정. 여기서는 손상된 환경에서도 돌아야 하므로
#  config/paths 를 끌어오지 않고 recorder.lock 만 직접 쓴다.)
_CAPTURE_LOCKS = ("recording.lock", "alfred.lock")


def norm(name: str) -> str:
    """PEP 503 정규화. dist-info 는 python_multipart, 요구사항은 python-multipart 로 적힌다."""
    return re.sub(r"[-_.]+", "-", name).strip().lower()


@dataclass
class Damage:
    """손상 하나. kind 로 '되살릴 수 있는 것' 과 '사람이 봐야 하는 것' 을 가른다.

    - 'damaged'      RECORD 에 적힌 파일이 사라짐 -> 핀 버전으로 재설치하면 복구됨.
    - 'residue'      pip 언인스톨이 중단돼 '~이름-버전.dist-info' 가 남음(반쪽 상태).
    - 'unverifiable' RECORD 가 없거나 못 읽음 -> editable/특수 설치일 수 있어 자동 재설치 안 함.
    """
    name: str
    version: str = ""
    missing: int = 0
    total: int = 0
    kind: str = "damaged"
    detail: str = ""
    path: str = ""                                 # residue: 치워야 할 '~...dist-info' 폴더

    @property
    def spec(self) -> str:
        """pip 에 넘길 지정자. 버전을 알면 핀으로 고정한다."""
        return f"{self.name}=={self.version}" if self.version else self.name

    @property
    def repairable(self) -> bool:
        return self.kind in ("damaged", "residue") and bool(self.name)


# ---------------------------------------------------------------------------
#  탐지
# ---------------------------------------------------------------------------
def site_dirs() -> list[Path]:
    """돌고 있는 인터프리터의 site-packages(purelib/platlib). 중복 제거."""
    out: list[Path] = []
    for key in ("purelib", "platlib"):
        p = sysconfig.get_paths().get(key)
        if not p:
            continue
        q = Path(p)
        if q.is_dir() and q not in out:
            out.append(q)
    return out


def _split_dist(stem: str) -> tuple[str, str]:
    """'numpy-2.2.6' -> ('numpy', '2.2.6'). 버전이 없으면 ('numpy', '')."""
    if "-" in stem:
        name, ver = stem.rsplit("-", 1)
        if ver and (ver[0].isdigit() or ver[0] == "v"):
            return name, ver
    return stem, ""


def _record_missing(di: Path, base: Path) -> tuple[int, int] | None:
    """RECORD 를 파일 시스템과 대조. (없는 파일 수, 검사한 파일 수). RECORD 가 없으면 None."""
    rec = di / "RECORD"
    if not rec.is_file():
        return None
    try:
        text = rec.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    missing = total = 0
    for row in csv.reader(io.StringIO(text)):
        if not row or not row[0].strip():
            continue
        rel = row[0].strip().replace("\\", "/")
        if rel.startswith("../") or rel.startswith("/") or rel.startswith(".."):
            continue                              # site-packages 밖 — 여기서 판정하지 않음
        if "__pycache__/" in rel or rel.endswith(_SKIP_SUFFIX):
            continue                              # 바이트코드는 없어도 정상
        total += 1
        if not (base / rel).exists():
            missing += 1
    return missing, total


def _residue_name(stem: str, known: set[str], extra: set[str]) -> str:
    """'~laywright-1.61.0' 의 원래 이름을 되찾는다.

    pip 는 언인스톨 중 dist-info 의 **첫 글자를 '~' 로 바꿔** 치워 둔다. 그래서 잘린
    이름(laywright)만 남는다. 아는 이름들 중 그 꼬리로 끝나는 것을 찾아 복원한다.
    """
    # 버전을 먼저 떼고 정규화한다. norm() 은 '.' 도 '-' 로 바꾸므로 순서를 뒤집으면
    # '1.61.0' 이 '1-61-0' 이 되어 버전 분리가 어긋난다.
    tail = norm(_split_dist(stem.lstrip("~"))[0])
    for cand in sorted(known | extra):
        if cand != tail and cand.endswith(tail):
            return cand
    return ""


def audit(dirs: list[Path] | None = None, *,
          known: set[str] | None = None) -> list[Damage]:
    """site-packages 전체를 RECORD 로 대조해 손상 목록을 돌려준다(없으면 빈 목록)."""
    bases = dirs if dirs is not None else site_dirs()
    out: list[Damage] = []
    seen_names: set[str] = set()
    residues: list[tuple[Path, str, str]] = []

    for base in bases:
        for di in sorted(base.glob("*.dist-info")):
            stem = di.name[: -len(".dist-info")]
            if stem.startswith("~"):
                name, ver = _split_dist(stem.lstrip("~"))
                residues.append((base, stem, ver))
                continue
            name, ver = _split_dist(stem)
            seen_names.add(norm(name))
            res = _record_missing(di, base)
            if res is None:
                out.append(Damage(norm(name), ver, kind="unverifiable",
                                  detail="RECORD 없음/못 읽음"))
                continue
            missing, total = res
            if missing:
                out.append(Damage(norm(name), ver, missing, total, "damaged"))

    # 잔류(반쪽 언인스톨)는 이름 복원이 필요하므로 전체를 본 뒤에 처리한다.
    for base, stem, ver in residues:
        real = _residue_name(stem, seen_names, known or set())
        out.append(Damage(real, ver, kind="residue",
                          detail=f"중단된 언인스톨 잔류: {stem}.dist-info"
                                 + ("" if real else " (원래 이름 복원 실패)"),
                          path=str(base / f"{stem}.dist-info")))

    out.sort(key=lambda d: (-d.missing, d.name))
    return out


def installed_names(dirs: list[Path] | None = None) -> set[str]:
    """제대로 깔려 있는(잔류가 아닌) 배포 이름 집합."""
    names: set[str] = set()
    for base in (dirs if dirs is not None else site_dirs()):
        for di in base.glob("*.dist-info"):
            stem = di.name[: -len(".dist-info")]
            if not stem.startswith("~"):
                names.add(norm(_split_dist(stem)[0]))
    return names


def clear_residues(damages: list[Damage], dirs: list[Path] | None = None) -> list[str]:
    """반쪽 언인스톨 잔류 폴더('~이름-버전.dist-info')를 치운다. 치운 경로 목록.

    pip 이 언인스톨 도중 끊기면 dist-info 의 첫 글자를 '~' 로 바꿔 치워 둔 폴더가 남는다.
    이것은 유효한 메타데이터가 아니고 — pip 자신도 매번
    'Ignoring invalid distribution -laywright' 로 무시한다 — 남아 있으면 탐지가 끝나지
    않아 **복구가 수렴하지 않는다**(실제로 playwright 를 두 바퀴 연속 다시 깔았다).

    그 배포가 **제대로 다시 깔린 것을 확인한 뒤에만** 치운다. 아직 안 깔렸는데 지우면
    복구 단서(이름·버전)를 잃는다.
    """
    healthy = installed_names(dirs)
    removed: list[str] = []
    for d in damages:
        if d.kind != "residue" or not d.path:
            continue
        if d.name and d.name not in healthy:
            continue                               # 아직 제대로 안 깔림 — 단서를 남겨 둔다
        import shutil
        p = Path(d.path)
        if not p.exists():
            continue
        try:
            shutil.rmtree(p)
            removed.append(str(p))
        except OSError as exc:
            print(f"[pkg-audit] 잔류 폴더를 치우지 못했습니다({p}): {exc}", flush=True)
    return removed


# ---------------------------------------------------------------------------
#  범위 (project | all)
# ---------------------------------------------------------------------------
def requirement_names(path: Path) -> set[str]:
    """requirements.txt 에서 배포 이름만 뽑는다(버전·마커·주석 제거)."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    names: set[str] = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        line = line.split(";", 1)[0].strip()      # 환경 마커 제거
        m = re.match(r"^([A-Za-z0-9._-]+)", line)
        if m:
            names.add(norm(m.group(1)))
    return names


def closure(names: set[str], *, requires: Callable[[str], list[str] | None] | None = None,
            depth: int = 12) -> set[str]:
    """설치 메타데이터를 따라 의존성 전이 폐쇄를 구한다(extra 전용 의존성은 제외)."""
    if requires is None:
        import importlib.metadata as md

        def requires(n: str) -> list[str] | None:           # noqa: F811
            try:
                return md.requires(n)
            except Exception:                               # noqa: BLE001 — 메타데이터 손상
                return None

    seen: set[str] = set()
    stack = [(n, 0) for n in names]
    while stack:
        cur, d = stack.pop()
        if cur in seen or d > depth:
            continue
        seen.add(cur)
        for req in (requires(cur) or []):
            if ";" in req and "extra" in req.split(";", 1)[1]:
                continue                          # 선택 기능(extras)은 따라가지 않음
            m = re.match(r"^\s*([A-Za-z0-9._-]+)", req)
            if m:
                stack.append((norm(m.group(1)), d + 1))
    return seen


def in_scope(damages: list[Damage], allowed: set[str] | None) -> list[Damage]:
    """allowed 가 None 이면 전부(scope=all). 아니면 그 집합에 든 것만."""
    if allowed is None:
        return list(damages)
    return [d for d in damages if d.name in allowed]


# ---------------------------------------------------------------------------
#  pip 자체 되살리기 (네트워크 불필요)
# ---------------------------------------------------------------------------
def ensure_pip(*, py: str = sys.executable, run: Callable = subprocess.run,
               purelib: Path | None = None, timeout: float = 120) -> str:
    """pip CLI 가 죽어 있으면 stdlib 번들 wheel 로 되살린다. 'ok'|'restored'|'failed'|'no-bundle'

    왜 이게 맨 앞인가: pip 의 vendored 코드가 사라지면 `python -m pip` 이 **임포트 단계에서**
    죽는다(관측: pip._vendor.rich._emoji_codes 누락 -> CLI 파서 임포트 실패). 그러면 pip 으로
    pip 을 고치는 것조차 불가능해 복구 사다리 전체가 멈춘다. ensurepip 가 stdlib 안에 pip
    wheel 을 들고 있으므로, 그것을 site-packages 에 풀어 덮는다 — 다운로드가 없으니
    오프라인 교실 PC 에서도 된다.
    """
    try:
        cp = run([py, "-m", "pip", "--version"], capture_output=True, timeout=timeout)
        if getattr(cp, "returncode", 1) == 0:
            return "ok"
    except (OSError, subprocess.SubprocessError):
        pass                                       # 아래에서 되살리기 시도

    try:
        import ensurepip
        import zipfile
        bundled = Path(ensurepip.__file__).parent / "_bundled"
        wheels = sorted(bundled.glob("pip-*.whl"))
    except Exception:                              # noqa: BLE001
        return "no-bundle"
    if not wheels:
        return "no-bundle"

    target = purelib or (site_dirs()[0] if site_dirs() else None)
    if target is None:
        return "failed"
    try:
        import shutil
        # 깨진 pip 를 먼저 치운다. 남겨 두면 섞여서 더 헷갈린다.
        shutil.rmtree(target / "pip", ignore_errors=True)
        for di in target.glob("pip-*.dist-info"):
            shutil.rmtree(di, ignore_errors=True)
        with zipfile.ZipFile(wheels[-1]) as z:
            z.extractall(target)
    except Exception as exc:                       # noqa: BLE001
        print(f"[pkg-audit] pip 되살리기 실패: {exc}", flush=True)
        return "failed"

    try:
        cp = run([py, "-m", "pip", "--version"], capture_output=True, timeout=timeout)
        return "restored" if getattr(cp, "returncode", 1) == 0 else "failed"
    except (OSError, subprocess.SubprocessError):
        return "failed"


# ---------------------------------------------------------------------------
#  라이브 녹화 게이트
# ---------------------------------------------------------------------------
def _state_dir() -> Path | None:
    try:
        from .config import load as _cfg_load
        from .paths import Layout
        return Layout(_cfg_load(lenient=True).data_dir).state
    except Exception:                              # noqa: BLE001 — 설정 못 읽으면 게이트 없이
        return None


def live_capture(state_dir: Path | None) -> str:
    """검증된 라이브 캡처가 있으면 그 라벨, 없으면 ''.

    PID 생존 + 신선도(_stale)를 보므로, 죽은 녹화가 남긴 잠금이 복구를 영원히 막지 않는다.
    """
    if state_dir is None:
        return ""
    try:
        from .recorder import lock as rec_lock
        sd = Path(state_dir)
        for name in _CAPTURE_LOCKS:
            info = rec_lock.read(sd / name)
            if info is not None and not rec_lock._stale(info):
                return info.label or name
    except Exception:                              # noqa: BLE001 — 확인 실패가 복구를 막지 않게
        return ""
    return ""


# ---------------------------------------------------------------------------
#  복구
# ---------------------------------------------------------------------------
@dataclass
class HealReport:
    pip_state: str = "ok"
    rounds: int = 0
    attempted: list[str] = field(default_factory=list)
    failed_specs: list[str] = field(default_factory=list)
    cleared: list[str] = field(default_factory=list)      # 치운 잔류 폴더
    remaining: list[Damage] = field(default_factory=list)
    deferred: str = ""                             # 라이브 캡처 라벨(미뤘을 때)


def repair(damages: list[Damage], *, run: Callable = subprocess.run,
           py: str = sys.executable, timeout: float = 1800) -> tuple[list[str], list[str]]:
    """핀 버전 그대로 --force-reinstall --no-deps. (시도한 지정자, 실패한 지정자).

    --no-deps 가 핵심이다. 의존성을 함께 풀면 pip 가 핀을 재해석해 멀쩡한 배포(torch 등)를
    갈아치울 수 있다. 우리가 고치려는 것은 '그 배포의 사라진 파일' 뿐이다.

    배치로 한 번 돌리고, 실패하면 하나씩 다시 돌린다 — 받을 수 없는 버전 하나가 나머지
    전부를 막지 않게.
    """
    specs = sorted({d.spec for d in damages if d.repairable})
    if not specs:
        return [], []
    base = [py, "-m", "pip", "install", "--disable-pip-version-check",
            "--force-reinstall", "--no-deps"]
    try:
        cp = run([*base, *specs], timeout=timeout)
        if getattr(cp, "returncode", 1) == 0:
            return specs, []
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[pkg-audit] pip 실행 실패: {exc}", flush=True)
        return specs, list(specs)

    failed: list[str] = []
    for s in specs:
        try:
            cp = run([*base, s], timeout=timeout)
            if getattr(cp, "returncode", 1) != 0:
                failed.append(s)
        except (OSError, subprocess.SubprocessError):
            failed.append(s)
    return specs, failed


def heal(*, allowed: set[str] | None, rounds: int = 3,
         run: Callable = subprocess.run, py: str = sys.executable,
         audit_fn: Callable[[], list[Damage]] | None = None,
         repair_fn: Callable | None = None,
         state_dir: Path | None = None,
         check_live: bool = True) -> HealReport:
    """탐지 -> 복구 -> 재탐지를 연쇄가 풀릴 때까지 반복한다.

    왜 반복인가: 사라진 모듈 하나가 그 뒤의 손상을 가린다. 실제 사고에서 한 바퀴마다
    57 -> 12 -> 5 -> 2 로 줄며 **새 손상이 계속 드러났다**. 진전이 없으면 바로 멈춘다.
    """
    rep = HealReport()
    _audit = audit_fn or (lambda: audit())
    _repair = repair_fn or (lambda d: repair(d, run=run, py=py))

    if check_live:
        busy = live_capture(state_dir if state_dir is not None else _state_dir())
        if busy:
            rep.deferred = busy
            rep.remaining = in_scope(_audit(), allowed)
            return rep

    rep.pip_state = ensure_pip(py=py, run=run)
    if rep.pip_state == "failed":
        rep.remaining = in_scope(_audit(), allowed)
        return rep

    prev_missing = None
    for i in range(max(1, rounds)):
        found = in_scope(_audit(), allowed)
        todo = [d for d in found if d.repairable]
        if not todo:
            rep.remaining = found
            rep.rounds = i
            return rep
        total_missing = sum(d.missing for d in todo) + len(todo)
        if prev_missing is not None and total_missing >= prev_missing:
            rep.remaining = found                  # 진전 없음 — 더 돌려도 같다
            rep.rounds = i
            return rep
        prev_missing = total_missing

        tried, failed = _repair(todo)
        rep.attempted.extend(tried)
        rep.failed_specs = failed
        rep.rounds = i + 1
        # 재설치가 끝난 뒤 잔류 폴더를 치운다. 안 치우면 다음 바퀴가 같은 잔류를 또 보고
        # 같은 배포를 다시 깔아, 복구가 수렴하지 않는다.
        rep.cleared.extend(clear_residues([d for d in todo if d.kind == "residue"]))

    rep.remaining = in_scope(_audit(), allowed)
    return rep


# ---------------------------------------------------------------------------
#  CLI
# ---------------------------------------------------------------------------
def _resolve_scope(scope: str, reqs: Path | None) -> set[str] | None:
    if scope == "all":
        return None
    names = requirement_names(reqs) if reqs else set()
    if not names:
        return None                                # 요구사항을 못 읽으면 좁히지 않는다
    return closure(names | set(_ALWAYS)) | set(_ALWAYS)


def _repo_requirements() -> Path | None:
    try:
        from .tasks import repo_root
        p = Path(repo_root()) / "requirements.txt"
        return p if p.is_file() else None
    except Exception:                              # noqa: BLE001
        return None


def _print(damages: list[Damage]) -> None:
    for d in damages:
        if d.kind == "damaged":
            print(f"  [X] {d.name:<24} {d.version:<14} 파일 {d.missing}/{d.total} 사라짐",
                  flush=True)
        else:
            print(f"  [?] {d.name or '(이름 불명)':<24} {d.version:<14} {d.kind}: {d.detail}",
                  flush=True)
    # RECORD 가 없으면 pip 가 언인스톨을 못 해 --force-reinstall 이 그대로 실패한다
    # ("Cannot uninstall X, RECORD file not found"). --ignore-installed 로 덮어써야 한다.
    unver = [d for d in damages if d.kind == "unverifiable" and d.name]
    if unver:
        print("  RECORD 가 없는 것은 자동 복구하지 않습니다(editable 설치일 수 있음). "
              "직접 되살리려면:", flush=True)
        for d in unver:
            print(f"    pip install --ignore-installed --no-deps {d.spec}", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="dist-info/RECORD 대조로 손상 패키지 탐지, 선택적으로 핀 버전 복구")
    ap.add_argument("--heal", action="store_true", help="핀 버전으로 재설치하고 다시 검사")
    ap.add_argument("--scope", choices=("project", "all"), default="project",
                    help="project(기본): requirements.txt 전이 폐쇄만 / all: 설치된 전부")
    ap.add_argument("--rounds", type=int, default=3, help="연쇄 손상 반복 횟수 상한")
    ap.add_argument("--json", action="store_true", help="기계 판독용 출력")
    ap.add_argument("--no-live-gate", action="store_true",
                    help="라이브 녹화 중에도 복구(권장하지 않음)")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    allowed = _resolve_scope(args.scope, _repo_requirements())

    if not args.heal:
        found = in_scope(audit(known=allowed or set()), allowed)
        if args.json:
            print(_json.dumps([d.__dict__ for d in found], ensure_ascii=False))
        elif not found:
            print("[pkg-audit] 손상 없음 (RECORD 대조)", flush=True)
        else:
            print(f"[pkg-audit] 손상 {len(found)}건:", flush=True)
            _print(found)
        return 1 if any(d.repairable for d in found) else 0

    rep = heal(allowed=allowed, rounds=args.rounds, check_live=not args.no_live_gate)
    if args.json:
        print(_json.dumps({
            "pip": rep.pip_state, "rounds": rep.rounds, "deferred": rep.deferred,
            "attempted": rep.attempted, "failed": rep.failed_specs,
            "cleared": rep.cleared,
            "remaining": [d.__dict__ for d in rep.remaining]}, ensure_ascii=False))
        return 0 if not rep.deferred and not any(d.repairable for d in rep.remaining) else 1

    if rep.deferred:
        print(f"[pkg-audit] 라이브 녹화/중계 중({rep.deferred})이라 복구를 미룹니다. "
              "아무것도 바꾸지 않았습니다.", flush=True)
        return 1
    if rep.pip_state == "restored":
        print("[pkg-audit] 깨진 pip 를 stdlib 번들 wheel 로 되살렸습니다.", flush=True)
    elif rep.pip_state in ("failed", "no-bundle"):
        print(f"[pkg-audit] pip 를 되살리지 못했습니다({rep.pip_state}). 복구를 건너뜁니다.",
              flush=True)
        return 1
    if rep.cleared:
        print(f"[pkg-audit] 중단된 언인스톨 잔류 {len(rep.cleared)}개 정리", flush=True)
    if rep.attempted:
        print(f"[pkg-audit] {rep.rounds}바퀴, {len(rep.attempted)}개 재설치: "
              + ", ".join(rep.attempted[:12])
              + (" ..." if len(rep.attempted) > 12 else ""), flush=True)
    still = [d for d in rep.remaining if d.repairable]
    if not still:
        print("[pkg-audit] 복구 후 손상 없음", flush=True)
        return 0
    print(f"[pkg-audit] 복구 후에도 {len(still)}건 남음:", flush=True)
    _print(still)
    if rep.failed_specs:
        print("  (pip 가 거부/실패한 지정자: " + ", ".join(rep.failed_specs[:8]) + ")",
              flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
