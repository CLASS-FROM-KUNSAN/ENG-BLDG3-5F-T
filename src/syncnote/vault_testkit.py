"""암호 컨테이너(VeraCrypt) 테스트 도구 — 만들기와 정리를 따로 (사용자 요청 2026-12-14).

    python -m syncnote.vault_testkit make  [--drive D:] [--dialog [D:]]
    python -m syncnote.vault_testkit clean [--yes]

make: 실제 운영에서 남을 수 있는 '잠금 저장소' 상황을 일부러 만듭니다. 운영과 완전히 분리:
  컨테이너는 <드라이브>\\sync-note-vtest\\.v\\vtest_*.hc (운영은 sync-note-overflow),
  암호는 <state>\\vault_test\\vault_keys (운영은 <state>\\vault_keys). 그래서 clean 이 운영
  컨테이너를 건드릴 일이 없습니다. 만든 것은 <state>\\vault_test\\manifest.json 에 적습니다.
    normal     내용이 든 정상 컨테이너(해제됨)
    stale      마운트한 채 주인 프로세스가 죽은 것(죽은 PID 로 기록) — release_stale 대상
    lonec      내 것인데 암호 파일·키링 백업이 모두 없는 컨테이너(1시간 전으로) — 격리 대상(지우지 않음)
    other      다른 PC 의 컨테이너(주인 기록만 다름, 이 PC 에 암호 없음) — 절대 건드리면 안 됨
    krlost     암호 파일만 없고 키링 백업은 있는 컨테이너 — 키링으로 되살릴 대상
    hdrbad     주 헤더가 깨진 컨테이너(암호는 그대로) — 보통 마운트가 백업 헤더로 열어야 함
    lonek      컨테이너가 없는 암호(1시간 전으로) — 지우지 않음(빠진 드라이브에 있을 수 있음)
    dialog     (--dialog, 드라이브가 2GB 보다 덜 비어 있을 때만) 오류 대화상자에 멈춘 고아
               VeraCrypt — 같은 사용자는 못 죽임, SYSTEM 작업(VaultReaper) 대상

clean: 운영 코드와 같은 함수(reap_orphans·release_stale·prune_orphans)로 먼저 정리해 보고
  (그 자체가 테스트), 남은 테스트 흔적을 지웁니다. 교차검증 때 남긴 흔적도 정해진 이름만:
  드라이브 루트의 vrec_*·vtiming, 임시 폴더의 vrec_*·vstate-*·vcinspect·vcpack·vstep·vrec,
  데이터 폴더의 gatetest·vaulttest_* 녹화와 그 전사 대기 항목. 기본은 목록만 보여 주고
  (--yes 일 때만 지움). 운영 컨테이너(sync-note-overflow)·운영 암호는 절대 건드리지 않습니다.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import string
import subprocess
import tempfile
import time
from pathlib import Path

from . import vault as V

TEST_BASE = "sync-note-vtest"
TEST_STATE = "vault_test"
PREFIX = "vtest_"
# 교차검증(2026-12-13~14)에서 남긴 흔적 — 정해진 이름만
LEFTOVER_DRIVE_DIRS = ("vrec_new", "vrec_dfail", "vrec_dfail2", "vtiming")
LEFTOVER_TEMP_GLOBS = ("vrec_*", "vstate-*", "vcinspect", "vcpack", "vstep", "vrec")
LEFTOVER_LABELS = ("gatetest", "vaulttest_")


def _layout():
    from .config import load
    from .paths import Layout

    return Layout(load(lenient=True).data_dir)


def _test_state(layout) -> Path:
    return Path(layout.state) / TEST_STATE


def _manifest(layout) -> Path:
    return _test_state(layout) / "manifest.json"


def _dead_pid() -> int:
    """지금 없는 PID(마운트 주인이 죽은 상황 흉내)."""
    pid = 4_000_000
    try:
        import psutil
        while psutil.pid_exists(pid):
            pid += 4
    except ImportError:
        pass
    return pid


def make(drive: str | None, dialog: str | None) -> int:
    layout = _layout()
    st = _test_state(layout)
    root = Path(drive + "\\") if drive else Path(tempfile.gettempdir())
    base = root / TEST_BASE
    made: dict = {"base": str(base), "state": str(st), "items": {}}
    old = time.time() - 7200

    v = V.create(base, st, PREFIX + "normal")
    V.mount(v)
    (v.mounted_root / "recordings").mkdir(exist_ok=True)
    (v.mounted_root / "recordings" / "dummy.txt").write_text("vault test", encoding="utf-8")
    V.dismount(v)
    made["items"]["normal"] = v.name

    s = V.create(base, st, PREFIX + "stale")
    V.mount(s)
    kd = st / V.KEY_DIR
    m = V._read_mounts(kd)
    m[s.name] = {"letter": s.letter, "pid": _dead_pid(), "pid_started": 0.0}
    V._mounts_path(kd).write_text(json.dumps(m), encoding="utf-8")
    made["items"]["stale"] = f"{s.name} (mounted at {s.letter}:, owner pid dead)"

    c = V.create(base, st, PREFIX + "lonec")
    c.key_file.unlink()
    V.keyring_forget(c.name)
    os.utime(c.container, (old, old))
    made["items"]["lonec"] = c.name

    o = V.create(base, st, PREFIX + "other")
    o.key_file.unlink()
    V.keyring_forget(o.name)
    ow = json.loads(V.owner_path(o.container).read_text(encoding="utf-8"))
    ow["machine"] = "OTHER-PC-" + ow.get("machine", "")[:8]
    V.write_hidden_text(V.owner_path(o.container), json.dumps(ow))
    os.utime(o.container, (old, old))
    made["items"]["other"] = f"{o.name} (주인=다른 PC)"

    r = V.create(base, st, PREFIX + "krlost")
    r.key_file.unlink()
    os.utime(r.container, (old, old))
    made["items"]["krlost"] = f"{r.name} (암호 파일 없음, 키링 있음)"

    h = V.create(base, st, PREFIX + "hdrbad")
    with h.container.open("r+b") as f:             # salt(앞 64바이트) 뒤 암호화된 주 헤더 일부를 망가뜨림
        f.seek(100)
        f.write(bytes(200))
    made["items"]["hdrbad"] = f"{h.name} (주 헤더 손상 — 백업 헤더로 열려야 함)"

    k = V.key_path(st, PREFIX + "lonek")
    k.parent.mkdir(parents=True, exist_ok=True)
    k.write_bytes(V.protect(b"orphan"))
    os.utime(k, (old, old))
    made["items"]["lonek"] = k.name

    if dialog is not None:
        droot = Path(dialog + "\\") if dialog else root
        dbase = droot / TEST_BASE
        (dbase / V.VAULT_DIR).mkdir(parents=True, exist_ok=True)
        made["dialog_base"] = str(dbase)
        free = shutil.disk_usage(droot).free
        if free >= V._size_bytes(V.FIXED_SIZE):
            print(f"dialog: 건너뜀 — {droot} 가 {free >> 20}MB 비어 있어 VeraCrypt 가 대화상자를 안 띄움")
        else:
            t = V.find_tools()
            cmd = V.create_cmd(t, dbase / V.VAULT_DIR / f"{PREFIX}dialog.hc", "x" * 40,
                               dynamic=False, filesystem="exFAT")
            p = subprocess.Popen(cmd, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            made["items"]["dialog"] = f"VeraCrypt Format pid {p.pid} (부모가 곧 끝남 → 고아)"

    _manifest(layout).parent.mkdir(parents=True, exist_ok=True)
    _manifest(layout).write_text(json.dumps(made, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"테스트 잠금 저장소를 만들었습니다: {base}")
    for k_, v_ in made["items"].items():
        print(f"  {k_:7s} {v_}")
    return 0


def _drive_roots() -> list[Path]:
    if os.name != "nt":
        return []
    return [Path(f"{d}:\\") for d in string.ascii_uppercase if Path(f"{d}:\\").exists()]


def _targets(layout) -> tuple[list[Path], list[str]]:
    """지울 것(경로)과 지울 전사 대기 항목 라벨."""
    paths: list[Path] = []
    man = {}
    try:
        man = json.loads(_manifest(layout).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    for p in (man.get("base"), man.get("dialog_base")):
        if p and Path(p).exists():
            paths.append(Path(p))
    for r in _drive_roots() + [Path(tempfile.gettempdir())]:
        if (r / TEST_BASE).exists():
            paths.append(r / TEST_BASE)
    for r in _drive_roots():
        paths += [r / n for n in LEFTOVER_DRIVE_DIRS if (r / n).exists()]
    tmp = Path(tempfile.gettempdir())
    tmps = {tmp, Path(os.environ.get("TEMP", tmp)), Path(os.environ.get("TMP", tmp))}
    for t in tmps:
        for g in LEFTOVER_TEMP_GLOBS:
            paths += [p for p in t.glob(g) if p.is_dir()]
    rec = Path(layout.recordings)
    if rec.exists():
        for day in rec.iterdir():
            if day.is_dir():
                paths += [d for d in day.iterdir() if d.is_dir()
                          and any(d.name == lb or d.name.startswith(lb) for lb in LEFTOVER_LABELS)]
    if _test_state(layout).exists():
        paths.append(_test_state(layout))
    seen, out = set(), []
    for p in paths:
        k = str(p).lower()
        if k not in seen and p.name != "sync-note-overflow":
            seen.add(k)
            out.append(p)
    return out, list(LEFTOVER_LABELS)


def _dismount_inside(state_dirs: list[Path]) -> None:
    """지울 폴더 안의 컨테이너가 마운트돼 있으면 먼저 내림(기록된 글자 기준)."""
    t = V.find_tools()
    if t is None:
        return
    for sd in state_dirs:
        for rec in V._read_mounts(Path(sd) / V.KEY_DIR).values():
            letter = str(rec.get("letter") or "")
            if letter and V._is_veracrypt_letter(letter):
                V._run(V.dismount_cmd(t, letter))


def clean(yes: bool) -> int:
    layout = _layout()
    st = _test_state(layout)
    base = None
    try:
        base = Path(json.loads(_manifest(layout).read_text(encoding="utf-8"))["base"])
    except (OSError, ValueError, KeyError):
        pass

    # 1) 운영과 같은 함수로 먼저 — 이것이 테스트입니다.
    print("1) 운영 정리 함수로 먼저 정리(테스트):")
    woke = V.reap_orphans()
    print(f"   고아 VeraCrypt → SYSTEM 작업(VaultReaper) 깨움: {woke}")
    if woke:
        time.sleep(8)
    print(f"   주인 없는 마운트 내림: {V.release_stale(st)}")
    if base is not None:
        print(f"   짝 잃은 것 처리(되살림·격리, 지우지 않음): {V.prune_orphans([base], st)}")
        vdir = base / V.VAULT_DIR
        print(f"   격리된 것: {[q.name for q in (vdir / V.QUARANTINE_DIR).glob('*.hc')] if (vdir / V.QUARANTINE_DIR).exists() else []}")
        print(f"   제자리: {sorted(c.name for c in vdir.glob('*.hc'))}")

    # 2) 남은 테스트 흔적
    paths, labels = _targets(layout)
    from .transcribe.batch import QUEUE_FILE, Queue
    q = Queue(Path(layout.state) / QUEUE_FILE)
    qdrop = [i for i in q.items if any(str(i.get("label", "")) == lb or str(i.get("label", "")).startswith(lb)
                                       for lb in labels)]
    kr_left = [n for n in V.keyring_names() if n.startswith(PREFIX)]
    print("2) 지울 테스트 흔적:" if paths or qdrop or kr_left else "2) 남은 테스트 흔적 없음")
    for p in paths:
        print(f"   {p}")
    for i in qdrop:
        print(f"   전사 대기 항목: {i.get('label')}")
    for n in V.keyring_names():
        if n.startswith(PREFIX):
            print(f"   키링 백업: {V._svc(n)}")
    if not yes:
        print("   (목록만 — 지우려면 --yes)")
        return 0
    _dismount_inside([st])
    failed = 0
    for p in paths:
        shutil.rmtree(p, ignore_errors=True)
        if p.exists():
            failed += 1
            print(f"   못 지움(쓰는 중?): {p}")
    if qdrop:
        q.items = [i for i in q.items if i not in qdrop]
        q.save()
    for n in V.keyring_names():                    # 테스트 컨테이너의 키링 백업
        if n.startswith(PREFIX):
            V.keyring_forget(n)
    left = [Path(r) for r in _drive_roots() for n in LEFTOVER_DRIVE_DIRS if (Path(r) / n).exists()]
    print(f"   지웠습니다. 못 지운 것 {failed}개{', 남은 드라이브 흔적: ' + str(left) if left else ''}")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m syncnote.vault_testkit")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make", help="테스트 잠금 저장소(컨테이너) 상황 만들기")
    mk.add_argument("--drive", help="예: D:  (기본: 임시 폴더)")
    mk.add_argument("--dialog", nargs="?", const="", default=None, metavar="DRIVE",
                    help="오류 대화상자 고아도(그 드라이브가 2GB 덜 비었을 때). 예: --dialog D:")
    cl = sub.add_parser("clean", help="테스트 흔적 정리(기본은 목록만)")
    cl.add_argument("--yes", action="store_true", help="실제로 지움")
    a = ap.parse_args(argv)
    if a.cmd == "make":
        return make(a.drive, a.dialog)
    return clean(a.yes)


if __name__ == "__main__":
    raise SystemExit(main())
