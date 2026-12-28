"""Alfred 독립 채널 CLI.  python -m syncnote.alfred <명령>

강의 녹화(cli record *)와 전혀 다른 진입점·전용 락(alfred.lock)이라 동시에 돕니다.

  record  [--minutes N] [--print-cmd]   뷰어+VB-CABLE -> 조각 mkv (중계 없이 녹화만)
  capture [--minutes N]                 (클라우드) 웹뷰어를 열고 영상이 실제로 보일 때만 녹화
  auto    [--minutes N]                 (서버 PC) 시간표대로 창 없이 녹화. --minutes 는 지금 바로 시험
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
    with _errlog(folder).open("wb") as err:              # 예전에는 버려서, 녹화가 왜 안 됐는지 알 수 없었음
        return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=err, creationflags=flags)


def _errlog(folder: Path) -> Path:
    return folder / "ffmpeg.log"


def _ended_early(proc, folder: Path) -> bool:
    """우리가 멈추기 전에 ffmpeg 가 스스로 끝났으면 까닭을 알리고 True."""
    if proc.poll() is None:
        return False
    from .capture import tail
    print(f"[alfred] [X] 녹화 프로그램(ffmpeg)이 먼저 끝났습니다(코드 {proc.returncode}). {tail(_errlog(folder))}", flush=True)
    return True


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
        early = _ended_early(proc, alfred_dir(layout))
        _stop(proc)
    return 1 if early else 0


def cmd_capture(args) -> int:
    """(클라우드) 신원 확인 → 웹뷰어 열기 → 영상이 들어오면 녹화 → 결과 검사. 한 프로세스가 다 맡음(capture.py)."""
    import os

    from . import capture
    cfg, layout, ac = _load(args)
    only_look = args.watch and os.environ.get("ALFRED_CLOUD_RECORD", "").strip().lower() == "off"       # 녹화를 안 하므로 세션이 필요 없음
    if not only_look and _gate(args, layout, ac, require=args.require) is not None:
        print("[alfred] 신원을 확인하지 못해 녹화하지 않습니다.", flush=True)
        return 1
    from . import auto, gate
    folder, read = alfred_dir(layout), gate.reader(f"{ac.owner}/{ac.repo}")
    if not read.fresh:
        print("[alfred] [!] 변수를 읽을 토큰이 없어, PC 의 상태는 시작할 때의 값만 봅니다.", flush=True)

    def record(minutes: float, p) -> int:
        return capture.run(url=_viewer_url(args, cfg), state_path=_session_path(args, layout), minutes=minutes,
                           folder=folder, start=lambda _page: _start_record(ac, folder), stop=_stop, exe=find_ffmpeg(),
                           errlog=_errlog(folder), halt=_pc_took_over(p, lambda: read()[1:]) if read.fresh else None)

    def guarded(minutes: float, _begin, halt) -> int:
        return capture.run(url=_viewer_url(args, cfg), state_path=_session_path(args, layout), minutes=minutes, folder=folder,
                           start=lambda _page: _start_record(ac, folder), stop=_stop, exe=find_ffmpeg(), errlog=_errlog(folder), halt=halt)
    with _lock(layout):
        if args.watch:
            return _guard(ac, read, guarded, args.minutes)
        return auto.cloud(read, record, args.minutes or 1.0)


def _guard(ac, read, record, minutes: float) -> int:
    """(GitHub) 수업이 끝날 때까지 PC 를 지켜보다가, 녹화하지 않으면 대신(watch.py)."""
    import os

    from ..watchdog import GitHub
    from . import auto, watch
    if not read.fresh:
        print("::error::PC 의 상태를 읽을 수 없어 감시하지 못합니다. 저장소 시크릿 SYNCNOTE_GITHUB_TOKEN 에 Variables 읽기 권한이 있는 "
              "토큰을 넣으세요.", flush=True)
        return 1
    issue = watch.Issue(GitHub(f"{ac.owner}/{ac.repo}", os.environ.get("GITHUB_TOKEN", "")))
    return watch.guard(read, record, issue.tell, allow=os.environ.get("ALFRED_CLOUD_RECORD", "").strip().lower() != "off",
                       minutes=min(watch.MAX_MIN, minutes or watch.MAX_MIN), say=lambda t: print(t, flush=True),
                       relay=lambda: auto.dispatch(f"{ac.owner}/{ac.repo}"))


def _pc_took_over(p, report):
    """Alfred 가 수업을 대신 녹화하는 중에 PC 의 강의 녹화가 시작되면 멈추게."""
    from datetime import datetime

    from . import gate

    def halt() -> str:
        if p.kind != "class":
            return ""
        return "PC 가 이 수업을 녹화하기 시작함" if gate.decide(datetime.fromisoformat(p.key), datetime.now(), *report()) == "pc" else ""
    return halt


_LAST_GOOD: list[tuple] = []


def _auto_settings(args) -> tuple:
    """auto.loop 가 매번 다시 읽는 설정. 저장하다 깨진 파일이면 전에 읽은 것(빈 시간표가 GitHub 로 올라가지 않게)."""
    from ..repo_target import _read
    try:
        _read(_config.load(args.config, lenient=True).path)
    except Exception as exc:  # noqa: BLE001
        if _LAST_GOOD:
            log.debug("설정 파일을 읽지 못해 전의 값을 씁니다: %s", exc)
            return _LAST_GOOD[0]
    _LAST_GOOD[:] = [_fresh_settings(args)]
    return _LAST_GOOD[0]


def _fresh_settings(args) -> tuple:
    from ..recorder import schedule as sched
    from . import auto, gate
    cfg, _layout, ac = _load(args)
    try:
        span = auto.hours(cfg.get("alfred.auto_hours", ""))
    except ValueError as exc:                               # 잘못 적어도 수업 녹화는 계속
        log.error("%s", exc)
        span = None
    return (ac.enabled and bool(cfg.get("alfred.auto_pc", True)), sched.parse(cfg.get("recording.timetable", [])),
            sched.holidays(cfg.get("recording.holidays", [])), span, gate.minutes(cfg.get("recording.pre_roll_minutes", gate.PRE_DEFAULT)),
            float(cfg.get("recording.post_roll_minutes", 0)), str(cfg.get("recording.overlap", sched.DEFAULT_POLICY)),
            bool(cfg.get("alfred.auto_github", True)))


def _tap_once(args, minutes: float, halt=None, status=lambda _s: None) -> int:
    """이 PC 에서 창 없이 한 번 녹화. capture.run 의 값 + 4(세션 문제) · 5(다른 Alfred 녹화가 도는 중)."""
    from ..recorder import lock as rec_lock
    from . import capture, tap
    cfg, layout, ac = _load(args)
    state, folder, exe = _session_path(args, layout), alfred_dir(layout), find_ffmpeg()
    if not state.exists():
        log.error("Alfred 세션이 없습니다. 관리 화면에서 1·2단계를 하세요.")
        return 4
    if _gate(args, layout, ac, require=True) is not None:
        return 4
    try:
        with _lock(layout):
            if n := tap.salvage(folder, exe):
                log.info("지난번에 끊긴 조각 %d개를 되살렸습니다.", n)
            return capture.run(url=_viewer_url(args, cfg), state_path=state, minutes=minutes, folder=folder, exe=exe, headless=True, halt=halt,
                               start=lambda page: (status("on"), tap.Tap(page, folder, exe, segment_sec=ac.segment_minutes * 60,
                                                                         abps=ac.spec.audio_bitrate_kbps * 1000))[1],
                               stop=lambda t: t.stop() if t is not None and t.poll() is None else None)
    except rec_lock.RecordingBusy:
        log.warning("다른 Alfred 녹화가 돌고 있습니다.")
        return 5
    finally:
        status("")


def cmd_auto(args) -> int:
    """(서버 PC) 시간표·상시 시간에 맞춰 창 없이 녹화. 안 되면 GitHub 로 넘김(auto.py)."""
    from ..recorder import lock as rec_lock
    from . import auto
    cfg, layout, ac = _load(args)
    if args.minutes:
        return _tap_once(args, args.minutes)                # 지금 바로 시험
    try:
        with rec_lock.hold(layout.state / "alfred_auto.lock", "alfred_auto", "alfred"):
            from .. import secrets
            from . import gate
            tok, tracker = secrets.get("github", required=False), gate.Tracker(layout.state / "alfred_class.json")
            if not tok:
                log.warning("GitHub 토큰이 없어 시간표와 수업 상태를 GitHub 변수로 알리지 못합니다.")
            rep = auto.Reporter(lambda: (lambda s: (s[1], s[2], s[4], s[5], s[6]))(_auto_settings(args)), layout.state / "recording.lock",
                                tracker, gate.Variables(f"{ac.owner}/{ac.repo}", tok) if tok and ac.owner and ac.repo else None,
                                wake=(lambda: auto.dispatch(f"{ac.owner}/{ac.repo}")) if tok and ac.owner and ac.repo else None)
            rep.once()
            rep.start()
            now = lambda: (tracker.start, tracker.end)  # noqa: E731
            return auto.loop(lambda: (*_auto_settings(args), *now()), lambda m, p: _tap_once(args, m, _pc_took_over(p, now), rep.status),
                             lambda: auto.dispatch(f"{ac.owner}/{ac.repo}"), once=args.once, status=rep.status)
    except rec_lock.RecordingBusy:
        print("[alfred] 자동 녹화가 이미 돌고 있습니다.")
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
        early = False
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
            early = _ended_early(proc, folder)
        finally:
            _stop(proc)
            if enc is not None:
                enc.stop()
        # 마지막으로 남은 조각 전부 업로드
        ok, failed = _upload.upload_pending(ac, layout, folder,
                                            machine_label=cfg.machine_label, dry_run=args.dry_run)
        log.info("Alfred 업로드: %d개 올림, %d개 실패", ok, failed)
    return 1 if early else 0


def cmd_upload(args) -> int:
    cfg, layout, ac = _load(args)
    # 수동 실행은 '지금 시도' 의도 — 백오프를 무시한다.
    ok, failed = _upload.upload_pending(ac, layout, alfred_dir(layout),
                                        machine_label=cfg.machine_label, dry_run=args.dry_run,
                                        force=True)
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
    gacc, gdev = _resolve_expect(args, ac)
    gate = ("계정" if gacc else "") + ("+기기" if gacc and gdev else ("기기" if gdev else ""))
    print(f"  신원 게이트     : {('정확일치 — ' + gate) if (gacc or gdev) else '꺼짐(expect_account/device 미설정)'}")
    on, slots, _off, span, *_rest, github = _auto_settings(args)
    print("  자동 녹화       : " + (f"켜짐 — 수업 {len(slots)}개" + (f", 상시 {cfg.get('alfred.auto_hours')}" if span else "")
                                    + (", 안 되면 GitHub" if github else "") if on else "꺼짐"))
    problems = []
    if not ac.spec.audio_device and not on:                 # 창 없는 녹화는 소리 장치가 필요 없음
        problems.append("alfred.audio_device 가 비어 있음")
    if not ac.owner or not ac.repo:
        problems.append("업로드 레포(alfred.owner/repo 또는 github.owner/repo) 미설정")
    if ac.relay_enabled and not _icecast_secret():
        problems.append("중계가 켜졌는데 icecast 비번 없음")
    if ac.enabled:
        miss = [n for n, v in (("expect_account", ac.expect_account),
                               ("expect_device", ac.expect_device)) if not v]
        if miss:
            problems.append("필수: 신원 기대값 미설정(alfred." + ", alfred.".join(miss)
                            + ") — 엉뚱한 카메라 수집 방지 게이트, 설정 편집기에서 채우세요")
    print("  결과           : " + ("모두 정상" if not problems else "확인 필요 -> " + "; ".join(problems)))
    return 0 if not problems else 1


def _session_path(args, layout) -> Path:
    return Path(args.state) if args.state else (Path(layout.state) / "alfred_session.json")


def _viewer_url(args, cfg) -> str:
    from . import viewer
    return args.url or str(cfg.get("alfred.viewer_url", "") or viewer.DEFAULT_URL)


def cmd_login(args) -> int:
    """평소 브라우저에서 Alfred 로그인을 가져와 세션을 저장. 안 되면 전용 창에서 사람이 로그인(login.py)."""
    from . import login
    cfg, layout, ac = _load(args)
    state = _session_path(args, layout)
    if args.forget:
        return login.forget(state)
    acc, dev = _resolve_expect(args, ac)
    source = args.source or ("auto" if args.real_chrome else "own")
    try:
        rc = login.run(login.Want(_viewer_url(args, cfg), acc), state, wait=(args.wait or None),
                       profile=args.chrome_profile, copy=args.copy_profile, browser=args.browser, source=source)
        if rc == 0:
            from . import cameras
            cameras.after_login(state, url=_viewer_url(args, cfg), device=dev, say=lambda t: print(t, flush=True))
        return rc
    except RuntimeError as exc:                       # 브라우저가 없음 등 — 무엇을 할지 적혀 있음
        print(f"[alfred] [X] {exc}", flush=True)
        return 1


def cmd_cameras(args) -> int:
    """저장된 세션으로 카메라 목록을 다시 읽음. 고르는 것은 관리 창·관리 화면."""
    from . import cameras
    cfg, layout, _ac = _load(args)
    try:
        rows = cameras.scan(_session_path(args, layout), url=_viewer_url(args, cfg))
    except cameras.Failed as exc:
        print(f"[alfred] [X] {exc}", flush=True)
        return 1
    print(f"[alfred] [OK] 카메라 {len(rows)}대: " + (", ".join(c["name"] for c in rows) or "없음"), flush=True)
    return 0


def _resolve_expect(args, ac) -> tuple[str, str]:
    """기대 신원값 — 인자 > 환경변수(시크릿) > config 순."""
    import os

    from .identity import ENV_ACCOUNT, ENV_DEVICE
    acc = (getattr(args, "expect_account", "") or os.environ.get(ENV_ACCOUNT, "")
           or ac.expect_account).strip()
    dev = (getattr(args, "expect_device", "") or os.environ.get(ENV_DEVICE, "")
           or ac.expect_device).strip()
    return acc, dev


def _gate(args, layout, ac, *, require: bool) -> list[str] | None:
    """신원 게이트. 통과면 None, 막아야 하면 문제 목록(비어도 게이트-오프 거부 시 반환)."""
    from . import identity as idn
    acc, dev = _resolve_expect(args, ac)
    ident = idn.session_identity(_session_path(args, layout))
    print(f"[alfred] 세션 신원: {ident.masked()}")
    if not (acc or dev):
        print("[alfred] [!] 기대값(expect_account/expect_device 또는 "
              "ALFRED_EXPECT_ACCOUNT/DEVICE)이 없어 신원 게이트가 꺼져 있습니다.")
        return [] if require else None
    problems = idn.verify(ident, expect_account=acc, expect_device=dev)
    if problems:
        for p in problems:
            print(f"[alfred] [X] {p}")
        return problems
    if idn.is_viewer_id(dev):
        print("[alfred] [!] 기기 설정이 카메라가 아니라 브라우저의 ID 입니다. 어느 카메라인지는 확인하지 못했습니다. "
              "관리 화면 2단계에서 카메라를 고르고 적용하세요.")
    print("[alfred] [OK] 신원 일치 - 지정한 Alfred 계정/카메라입니다.")
    return None


def cmd_verify_session(args) -> int:
    """저장된 세션이 지정한 Alfred 계정/기기인지 정확 일치로 검증(엉뚱한 카메라 수집 방지)."""
    cfg, layout, ac = _load(args)
    problems = _gate(args, layout, ac, require=args.require)
    if problems is None:
        return 0
    if not problems:   # 게이트-오프 + --require
        print("[alfred] 계정·카메라가 정해지지 않아 거부합니다. 관리 화면 2단계에서 카메라를 고르고 적용하세요.")
        return 2
    print("[alfred] 엉뚱한 세션/카메라일 수 있어 수집을 중단합니다.")
    return 1


def cmd_view(args) -> int:
    """(CI) 저장된 세션으로 라이브뷰를 열고 N 분 유지 — 그동안 alfred record 가 x11grab."""
    from . import viewer
    cfg, layout, ac = _load(args)
    # 신원 게이트: 기대값이 설정돼 있으면 불일치 시 라이브뷰를 열지 않음(엉뚱한 카메라 방지).
    problems = _gate(args, layout, ac, require=False)
    if problems:
        print("[alfred] 신원 불일치 — 라이브뷰를 열지 않습니다.")
        return 1
    viewer.open_live_view(url=_viewer_url(args, cfg), state_path=_session_path(args, layout),
                          keep_sec=(args.minutes or 1.0) * 60, headless=not args.headful)
    return 0


def cmd_session_secret(args) -> int:
    """저장된 세션을 base64 로 GitHub 시크릿에 올림(값은 stdin — argv/로그에 안 남음)."""
    from . import login, viewer
    cfg, layout, ac = _load(args)
    repo = args.repo or (f"{ac.owner}/{ac.repo}" if ac.owner and ac.repo else "")
    state = _session_path(args, layout)
    if args.set and args.name == viewer.SECRET_NAME:        # 클라우드의 점검 기준도 같이. 세션만 바뀌면 옛 기준과 어긋나 녹화가 막힘
        viewer.expect_to_secrets(ac.expect_account, ac.expect_device, repo=repo)
    viewer.session_to_secret(state_path=state, name=args.name, repo=repo, do_set=args.set)      # 실패하면 여기서 예외
    if not args.set and args.name == viewer.SECRET_NAME:      # 손으로 올릴 때도 점검 기준을 같이 — 세션만 바꾸면 클라우드가 막음
        where = f" --repo {repo}" if repo else ""
        print("[alfred] 계정·카메라 기준도 함께 올리세요(값은 config.toml [alfred] expect_account · expect_device):\n"
              f"[alfred]   gh secret set ALFRED_EXPECT_ACCOUNT{where}\n[alfred]   gh secret set ALFRED_EXPECT_DEVICE{where}\n"
              "[alfred] 또는 --set 으로 셋을 한 번에 올리세요.", flush=True)
    if args.set and not args.keep_browser and login.leftovers(state):
        ok, text = login.clear(state)                 # 올린 뒤에는 이 PC 에 로그인을 남겨 둘 까닭이 없음
        print(f"[alfred] {'[OK]' if ok else '[!] 시크릿은 올렸지만 전용 폴더가 남았습니다.'} {text}", flush=True)
    return 0


def cmd_gui(args) -> int:
    """Alfred 관리 창(PySide6): 로그인/세션점검/시크릿/업로드/클라우드 실행을 버튼으로."""
    from ..timetable.text_editor import qt_usable
    usable, why = qt_usable()
    if not usable:
        # Qt 6 화면이 못 뜨는 오래된 Windows 10 — 창을 띄우다 프로세스가 끝나지 않게 같은 일을 명령으로 안내
        print(why.replace("시간표 화면", "Alfred 관리 창").replace(" 글자 편집기로 엽니다.", ""))
        print("  같은 일은 명령으로 할 수 있습니다:  python -m syncnote.alfred --help")
        return 2
    try:
        from . import admin_gui
    except ImportError as exc:
        from ..cli import missing_pyside_message
        print(missing_pyside_message(exc))
        return 1
    return admin_gui.run(config_path=args.config)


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

    # 웹뷰어(Google 로그인 세션) 명령 — Alfred 클라우드 녹화용(docs/ALFRED_CLOUD.md)
    sp = sub.add_parser("login", help="alfred.camera 로그인을 가져와 세션 저장(안 되면 전용 창에서 직접 로그인)")
    sp.set_defaults(func=cmd_login)
    sp.add_argument("--url", default="")
    sp.add_argument("--state", default="")
    sp.add_argument("--wait", type=float, default=0.0, help="평소 브라우저에서 가져올 때 라이브뷰를 기다릴 시간(초). 없으면 Enter 대기")
    sp.add_argument("--real-chrome", action="store_true",
                    help="평소 쓰는 브라우저에서 먼저 가져와 보고, 안 되면 전용 창. 없으면 처음부터 전용 창.")
    sp.add_argument("--source", choices=("auto", "usual", "own"), default="",
                    help="auto: 위와 같음 · usual: 평소 브라우저만 · own: 전용 창만(다시 로그인할 때)")
    sp.add_argument("--forget", action="store_true", help="전용 폴더(그 안의 로그인)를 지우고 끝냄")
    sp.add_argument("--copy-profile", action="store_true",
                    help="(--real-chrome 와 함께) Chrome 을 안 닫아도 되게 프로필을 임시 복사해 사용"
                         "(실행 중 잠금이면 세션이 빠질 수 있음).")
    sp.add_argument("--chrome-profile", default="Default", help="브라우저 서브프로필(기본 Default)")
    sp.add_argument("--browser", choices=("auto", "chrome", "edge"), default="auto",
                    help="평소 프로필을 열 브라우저(auto: alfred.camera 를 쓴 흔적이 있는 쪽 → "
                         "Windows 기본 브라우저 → Chrome).")

    sp = sub.add_parser("view", help="(CI) 저장된 세션으로 라이브뷰 유지")
    sp.set_defaults(func=cmd_view)
    sp.add_argument("--url", default="")
    sp.add_argument("--state", default="")
    sp.add_argument("--minutes", type=float, default=1.0)
    sp.add_argument("--headful", action="store_true", help="Xvfb 에 창을 그려 x11grab 로 잡히게")
    sp.add_argument("--expect-account", default="", help="기대 Alfred 계정(email 또는 appUserId) — 정확 일치")
    sp.add_argument("--expect-device", default="", help="기대 카메라 ID — 정확 일치")

    sp = sub.add_parser("capture", help="(클라우드) 웹뷰어를 열고 영상이 실제로 보일 때만 녹화")
    sp.set_defaults(func=cmd_capture)
    sp.add_argument("--url", default="")
    sp.add_argument("--state", default="")
    sp.add_argument("--minutes", type=float, default=1.0)
    sp.add_argument("--watch", action="store_true", help="수업이 끝날 때까지 PC 를 지켜보다가, 녹화하지 않을 때만 녹화")
    sp.add_argument("--require", action="store_true", help="계정·카메라가 정해지지 않았으면 녹화하지 않음(클라우드 용)")

    sp = sub.add_parser("auto", help="(서버 PC) 시간표·상시 시간에 맞춰 창 없이 녹화")
    sp.set_defaults(func=cmd_auto)
    sp.add_argument("--state", default="")
    sp.add_argument("--url", default="")
    sp.add_argument("--minutes", type=float, default=0.0, help="기다리지 않고 지금 이만큼 녹화(시험)")
    sp.add_argument("--once", action="store_true", help="지금 녹화할 시간이면 한 번만 하고 끝냄")

    sp = sub.add_parser("gui", help="Alfred 관리 창(PySide6) — scripts/alfred_admin.bat 로 실행")
    sp.set_defaults(func=cmd_gui)

    sp = sub.add_parser("cameras", help="저장된 세션으로 카메라 목록을 다시 읽음(고르기는 관리 창·관리 화면)")
    sp.set_defaults(func=cmd_cameras)
    sp.add_argument("--state", default="")
    sp.add_argument("--url", default="", help="웹뷰어 주소(기본: alfred.viewer_url)")

    sp = sub.add_parser("verify-session", help="저장된 세션이 지정한 계정/기기인지 정확 일치 검증")
    sp.set_defaults(func=cmd_verify_session)
    sp.add_argument("--state", default="")
    sp.add_argument("--expect-account", default="", help="기대 Alfred 계정(email 또는 appUserId)")
    sp.add_argument("--expect-device", default="", help="기대 카메라 ID")
    sp.add_argument("--require", action="store_true",
                    help="기대값이 하나도 없으면(게이트 꺼짐) 통과시키지 말고 거부(CI 용)")

    sp = sub.add_parser("session-secret", help="저장된 세션을 GitHub 시크릿으로 올림")
    sp.set_defaults(func=cmd_session_secret)
    sp.add_argument("--keep-browser", action="store_true", help="올린 뒤에도 Alfred 전용 브라우저 폴더를 지우지 않음")
    sp.add_argument("--state", default="")
    sp.add_argument("--name", default="ALFRED_SESSION_B64")
    sp.add_argument("--repo", default="", help="owner/repo (비우면 alfred/github 설정에서)")
    sp.add_argument("--set", action="store_true", help="실제로 gh 로 시크릿 설정(아니면 명령만 안내)")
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
