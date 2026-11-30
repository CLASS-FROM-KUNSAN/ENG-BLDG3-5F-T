"""Alfred 독립 채널 CLI.  python -m syncnote.alfred <명령>

강의 녹화(cli record *)와 전혀 다른 진입점·전용 락(alfred.lock)이라 동시에 돕니다.

  record  [--minutes N] [--print-cmd]   뷰어+VB-CABLE -> 조각 mkv (중계 없이 녹화만)
  relay   [--print-cmd]                 VB-CABLE -> icecast /alfred (녹화 없이 중계만)
  run     [--minutes N]                 녹화 + 중계 + 주기적 업로드 (둘 다)
  upload  [--dry-run]                   쌓인 조각을 alfred 릴리스로 올림
  doctor                                설정·전제조건 점검
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

from .. import config as _config
from ..logging_setup import get as get_logger
from ..paths import Layout
from ..recorder.ffmpeg_util import find_ffmpeg
from . import relay as _relay
from . import upload as _upload
from .config import AlfredConfig, alfred_dir
from .pipeline import build_record_cmd

log = get_logger("alfred")
OUT_PATTERN = "alfred_%Y%m%d_%H%M%S.mkv"


def _load(args):
    cfg = _config.load(args.config, lenient=True)
    return cfg, Layout(cfg.data_dir), AlfredConfig.from_cfg(cfg)


def _lock(layout):
    from ..recorder import lock as rec_lock
    return rec_lock.hold(layout.state / "alfred.lock", "alfred", "alfred")


def _start_record(ac, folder: Path) -> subprocess.Popen:
    import os
    cmd = build_record_cmd(find_ffmpeg(), ac.spec, str(folder / OUT_PATTERN),
                           segment_sec=int(ac.segment_minutes * 60))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    log.info("Alfred 녹화 시작 -> %s", folder)
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=flags)


def _icecast_secret() -> str:
    from .. import secrets
    return secrets.get("icecast", required=False) or ""


def cmd_record(args) -> int:
    cfg, layout, ac = _load(args)
    if args.print_cmd:
        print(subprocess.list2cmdline(
            build_record_cmd(find_ffmpeg(), ac.spec, str(alfred_dir(layout) / OUT_PATTERN),
                             segment_sec=int(ac.segment_minutes * 60))))
        return 0
    with _lock(layout):
        proc = _start_record(ac, alfred_dir(layout))
        _wait(proc, args.minutes)
        _stop(proc)
    return 0


def cmd_relay(args) -> int:
    cfg, layout, ac = _load(args)
    if args.print_cmd:
        print(subprocess.list2cmdline(_relay.build_relay_cmd(ac, cfg, secret=_icecast_secret())))
        return 0
    with _lock(layout):
        enc = _relay.start_relay(ac, cfg, secret=_icecast_secret())
        try:
            _wait(enc.proc, args.minutes, alive=lambda: enc.alive)
        finally:
            enc.stop()
    return 0


def cmd_run(args) -> int:
    cfg, layout, ac = _load(args)
    folder = alfred_dir(layout)
    with _lock(layout):
        proc = _start_record(ac, folder)
        enc = _relay.start_relay(ac, cfg, secret=_icecast_secret()) if ac.relay_enabled else None
        deadline = time.time() + args.minutes * 60 if args.minutes else None
        try:
            while proc.poll() is None:
                time.sleep(5)
                # 다 써진 조각만(가장 최근 1개 제외) 틈틈이 올립니다.
                _upload_old(ac, layout, folder, cfg, dry_run=args.dry_run)
                if deadline and time.time() >= deadline:
                    break
                if enc is not None and not enc.alive:
                    log.warning("중계가 멈췄습니다: %s", enc.error)
                    enc = None
        finally:
            _stop(proc)
            if enc is not None:
                enc.stop()
        # 마지막으로 남은 조각 전부 업로드
        ok, failed = _upload.upload_pending(ac, layout, folder,
                                            machine_label=cfg.machine_label, dry_run=args.dry_run)
        log.info("Alfred 업로드: %d개 올림, %d개 실패", ok, failed)
    return 0


def cmd_upload(args) -> int:
    cfg, layout, ac = _load(args)
    ok, failed = _upload.upload_pending(ac, layout, alfred_dir(layout),
                                        machine_label=cfg.machine_label, dry_run=args.dry_run)
    print(f"Alfred 업로드: {ok}개 올림, {failed}개 실패")
    return 1 if failed else 0


def cmd_doctor(args) -> int:
    cfg, layout, ac = _load(args)
    print("Alfred 독립 채널 점검")
    print(f"  enabled        : {ac.enabled}")
    print(f"  오디오 장치     : {ac.spec.audio_device or '(비어 있음 — VB-CABLE Output 필요)'}")
    src = (f"창 '{ac.spec.window_title}'" if ac.spec.window_title
           else f"영역 {ac.spec.region}" if ac.spec.region else "전체 바탕화면")
    print(f"  영상 소스       : {src}")
    print(f"  조각 폴더       : {alfred_dir(layout)}")
    print(f"  업로드 태그     : {ac.tag_prefix}-YYYY-MM-DD -> {ac.owner}/{ac.repo}")
    print(f"  중계           : {'켜짐' if ac.relay_enabled else '꺼짐'} mount={ac.relay_mount} "
          f"({'icecast 비번 있음' if _icecast_secret() else 'icecast 비번 없음(secrets set icecast)'})")
    problems = []
    if not ac.spec.audio_device:
        problems.append("alfred.audio_device 가 비어 있음")
    if not ac.owner or not ac.repo:
        problems.append("업로드 레포(alfred.owner/repo 또는 github.owner/repo) 미설정")
    if ac.relay_enabled and not _icecast_secret():
        problems.append("중계가 켜졌는데 icecast 비번 없음")
    print("  결과           : " + ("모두 정상" if not problems else "확인 필요 -> " + "; ".join(problems)))
    return 0 if not problems else 1


# -- 공통 실행 보조 ----------------------------------------------------------
def _wait(proc, minutes, *, alive=None) -> None:
    deadline = time.time() + minutes * 60 if minutes else None
    while (proc is None or proc.poll() is None) and (alive is None or alive()):
        time.sleep(1)
        if deadline and time.time() >= deadline:
            return


def _stop(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def _upload_old(ac, layout, folder: Path, cfg, *, dry_run: bool) -> None:
    """가장 최근(아직 써지는 중일 수 있는) 1개를 빼고 업로드."""
    files = sorted(Path(folder).glob("*.mkv"))
    if len(files) <= 1:
        return
    _upload.upload_pending(ac, layout, folder, machine_label=cfg.machine_label,
                           dry_run=dry_run, exclude={files[-1]})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m syncnote.alfred", description="Alfred 독립 채널")
    p.add_argument("--config", default=None)
    sub = p.add_subparsers(dest="command", required=True)
    for name, fn, extra in (
        ("record", cmd_record, "record"),
        ("relay", cmd_relay, "relay"),
        ("run", cmd_run, "run"),
        ("upload", cmd_upload, "upload"),
        ("doctor", cmd_doctor, "doctor"),
    ):
        sp = sub.add_parser(name)
        sp.set_defaults(func=fn)
        if extra in ("record", "run"):
            sp.add_argument("--minutes", type=float, default=0.0)
        if extra in ("record", "relay"):
            sp.add_argument("--print-cmd", action="store_true")
        if extra in ("run", "upload"):
            sp.add_argument("--dry-run", action="store_true")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if not getattr(args, "minutes", None):
        args.minutes = 0.0
    if not hasattr(args, "dry_run"):
        args.dry_run = False
    if not hasattr(args, "print_cmd"):
        args.print_cmd = False
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
