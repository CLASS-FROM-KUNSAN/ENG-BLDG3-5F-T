"""클라우드에서 라이브 화면을 열고 **실제로 보일 때만** 녹화합니다(`alfred capture`).

전에는 화면 열기(view)와 녹화(record)를 따로 돌려, 화면이 안 열려도 녹화는 빈 화면을 찍고 '성공'으로 끝났음
(2026-12-03 실측). 여기서는 한 프로세스가 둘 다 맡음:

  열기   → 전체 화면(주소창이 안 찍히게) → 팝업 닫기 → 카메라 영상이 실제로 들어올 때까지 대기
  녹화   → 그때 ffmpeg 시작. 돌리는 동안 팝업·영상 멈춤·다른 카메라를 계속 살핌
  끝     → ffmpeg 를 먼저 멈추고 화면을 닫음(끝에 빈 화면이 안 남게) → 녹화 파일을 검사해 결과를 남김

끝난 값: 0 녹화함 · 1 녹화 못 함 · 3 고른 것과 다른 카메라(파일은 wrong_camera 폴더로 옮겨 올리지 않음).
이 저장소는 공개라 실행 기록도 공개됨. 그래서 카메라 이름·계정은 적지 않음.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..logging_setup import get as get_logger

log = get_logger("alfred.capture")

READY_SEC = 120.0           # 영상이 들어오기를 기다리는 시간. 절반이 지나면 한 번 새로 엶
STALL_SEC = 45.0            # 영상이 이만큼 멈추면 새로 엶(뷰어가 스스로 다시 잇는 시간은 줌)
RETRY_SEC = (0, 120, 300, 600)      # 새로 열기 사이의 최소 간격. 무료 계정은 한 번에 한 명만 볼 수 있어 계속 밀어내지 않게
EVERY = 1.5
HALT_EVERY = 20.0           # 녹화를 그만둬야 하는지(PC 가 수업을 녹화하기 시작) 묻는 간격
QUIET_DB = -65.0            # 가장 큰 소리가 이보다 작으면 '소리 없음'

# 뷰어 화면의 지금 상태. 영상은 숨은 <video> 로 들어와 canvas 에 그려짐(2026-12-28 실측)
# 켜진 카메라의 칸은 data-tour="camera-tile", aria-label=이름. 꺼진 카메라의 칸에는 data-tour 가 없고 aria-label 이
# "이름 – Offline" 꼴(2026-12-28 실측) → 그 칸도 찾아 상태(status)를 돌려줌. 그래야 '칸이 없음' 대신 '꺼져 있음' 이라고 알림
PROBE = r"""
() => {
  let tiles = [...document.querySelectorAll('[data-tour="camera-tile"]')];
  if (!tiles.length) tiles = [...document.querySelectorAll('div[role=button][aria-label]')].filter(e => e.querySelector('video,canvas'));
  const t = tiles[0];
  if (!t) return {tiles: 0};
  const label = t.getAttribute('aria-label') || '', m = label.match(/^(.*?)\s+[–-]\s+([^–-]+)$/);
  const v = [...t.querySelectorAll('video')].sort((a, b) => b.videoWidth - a.videoWidth)[0], s = v && v.srcObject;
  const q = v && v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality().totalVideoFrames : 0;
  return {tiles: tiles.length, name: t.dataset.tour === 'camera-tile' || !m ? label : m[1], status: t.dataset.tour === 'camera-tile' || !m ? '' : m[2].trim(),
          w: v ? v.videoWidth : 0, h: v ? v.videoHeight : 0,
          frames: q, muted: v ? v.muted : true, audio: s ? s.getAudioTracks().length : 0,
          text: (t.innerText || '').replace(/\s+/g, ' ').trim()};
}
"""


class WrongCamera(RuntimeError):
    """고른 카메라가 아닌 화면."""


@dataclass
class Report:
    minutes: float = 0.0
    recorded: float = 0.0               # 녹화한 시간(초)
    live: float = 0.0                   # 그중 영상이 들어온 시간
    reopened: int = 0
    size: str = ""
    audio_track: bool = False
    muted: bool = False
    peak_db: float | None = None
    files: int = 0
    seconds: float | None = None        # 파일 길이의 합
    checked_name: bool = False
    full: bool = True                   # 창이 화면을 다 채웠는가
    token_changed: bool = False
    halted: str = ""                    # 중간에 그만둔 까닭(잘못된 것이 아님)
    problems: list[str] = field(default_factory=list)

    @property
    def live_pct(self) -> int:
        return round(100 * min(1.0, self.live / self.recorded)) if self.recorded else 0

    def warnings(self) -> list[str]:
        out = []
        if self.recorded and self.live_pct < 95:
            out.append(f"녹화 중 {100 - self.live_pct}% 는 영상이 멈춰 있었습니다. 같은 시간에 다른 기기에서 이 카메라를 봤는지 확인하세요.")
        if self.recorded and not self.audio_track:
            out.append("카메라가 소리를 보내지 않습니다. 카메라 폰의 마이크 설정을 확인하세요.")
        elif self.muted:
            out.append("뷰어가 음소거 상태였습니다.")
        elif self.peak_db is not None and self.peak_db < QUIET_DB:
            out.append("소리가 녹음되지 않았거나 매우 작습니다.")
        if self.recorded and not self.checked_name:
            out.append("화면의 카메라가 고른 카메라인지 이름으로 확인하지 못했습니다.")
        if not self.full:
            out.append("창이 화면을 다 채우지 못해 주소창이 찍히거나 가장자리가 잘렸을 수 있습니다.")
        if self.token_changed:
            out.append("로그인 토큰이 바뀌었습니다. 다음 실행에서 로그인이 풀리면 1단계와 3단계를 다시 하세요.")
        return out

    def lines(self) -> list[str]:
        mmss = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}"  # noqa: E731
        out = [f"녹화 시간: {mmss(self.recorded)} (요청 {self.minutes:g}분)",
               f"영상이 들어온 비율: {self.live_pct}%" + (f" · 새로 연 횟수 {self.reopened}" if self.reopened else "")]
        if self.halted:
            out.append(f"일찍 멈춤: {self.halted}")
        if self.size:
            out.append(f"카메라 영상 크기: {self.size}")
        if self.files:
            out.append(f"파일: {self.files}개" + (f", 길이 합계 {mmss(self.seconds)}" if self.seconds is not None else ""))
        if self.peak_db is not None:
            out.append(f"가장 큰 소리: {self.peak_db:.0f} dB")
        return out


def tell(rep: Report, code: int) -> None:
    """결과를 화면과(깃허브에서는) 실행 요약에. 이름·계정은 넣지 않음."""
    head = {0: "녹화했습니다", 3: "다른 카메라라 멈췄습니다"}.get(code, "녹화하지 못했습니다")
    print(f"[alfred] {'[OK]' if code == 0 else '[X]'} {head}", flush=True)
    for ln in rep.lines() if rep.recorded else []:
        print(f"[alfred]   {ln}", flush=True)
    ci = os.environ.get("GITHUB_ACTIONS") == "true"
    for kind, items in (("error", rep.problems), ("warning", rep.warnings())):
        for t in items:
            print(f"::{kind}::{t}" if ci else f"[alfred] [{'X' if kind == 'error' else '!'}] {t}", flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        body = [f"### Alfred 녹화: {head}", "", *(f"- {x}" for x in (rep.lines() if rep.recorded else [])),
                *(f"- 문제: {x}" for x in rep.problems), *(f"- 확인 필요: {x}" for x in rep.warnings()), ""]
        with Path(path).open("a", encoding="utf-8") as f:
            f.write("\n".join(body))


def fullscreen(page) -> bool:
    """창을 전체 화면으로. 주소창·탭이 녹화에 들어가거나 오른쪽·아래가 잘리지 않게. 화면을 다 채웠으면 True.
    가상 화면에는 창 관리자가 없어 전체 화면만 시키면 창 크기가 그대로임(실측) → 크기를 먼저 맞춤."""
    try:
        s = page.context.new_cdp_session(page)
        w = s.send("Browser.getWindowForTarget")["windowId"]
        sw, sh = page.evaluate("[screen.width, screen.height]")
        s.send("Browser.setWindowBounds", {"windowId": w, "bounds": {"left": 0, "top": 0, "width": sw, "height": sh}})
        s.send("Browser.setWindowBounds", {"windowId": w, "bounds": {"windowState": "fullscreen"}})
        for _ in range(20):
            page.wait_for_timeout(250)
            iw, ih = page.evaluate("[innerWidth, innerHeight]")
            if abs(iw - sw) <= 4 and abs(ih - sh) <= 4:
                return True
        log.warning("창이 화면을 다 채우지 못함: 창 %dx%d, 화면 %dx%d", iw, ih, sw, sh)
    except Exception as exc:  # noqa: BLE001
        log.warning("전체 화면으로 바꾸지 못함: %s", str(exc).splitlines()[0][:160])
    return False


class Live:
    """열린 뷰어 하나: 영상이 들어오는지, 고른 카메라인지 봄."""

    def __init__(self, page, closer, ear, *, url: str, chosen: str, now: Callable[[], float] = time.monotonic):
        self.page, self.closer, self.ear, self.url, self.chosen, self.now = page, closer, ear, url, chosen, now
        self.want = ""                  # 고른 카메라의 이름(계정 목록에서). 로그에 적지 않음
        self.others: set[str] = set()   # 같은 계정의 다른 카메라 이름
        self.last: dict = {}
        self._frames, self._moved, self._wrong = -1, now(), 0

    def look(self) -> bool:
        """한 번 봄. 새 프레임이 들어왔으면 True. 다른 카메라면 WrongCamera."""
        rows = self.ear.read() if self.chosen else None
        if rows is not None:
            hit = next((c for c in rows if c["id"] == self.chosen), None)
            if hit is None:
                raise WrongCamera("고른 카메라가 이 Alfred 계정에 없습니다. 관리 화면 2단계에서 다시 고르세요.")
            self.want, self.others = hit["name"], {c["name"] for c in rows if c["id"] != self.chosen} - {hit["name"]}
        p = self.last = self.page.evaluate(PROBE)
        bad = p["tiles"] > 1 or (p["tiles"] == 1 and p["name"].strip() in self.others)
        self._wrong = self._wrong + 1 if bad else 0
        if self._wrong >= 3:            # 화면이 바뀌는 순간의 한두 번은 넘김
            raise WrongCamera("고른 카메라가 아닌 화면이 떴습니다. 관리 화면 2단계에서 다시 고르세요.")
        n = p.get("frames", 0) if p.get("w") else -1
        fresh = n >= 0 and n != self._frames and not bad
        if fresh:
            self._moved = self.now()
        self._frames = n
        return fresh

    @property
    def still(self) -> float:
        """마지막 새 프레임 뒤 지난 시간(초)."""
        return self.now() - self._moved

    @property
    def named(self) -> bool:
        return bool(self.want) and self.last.get("name", "").strip() == self.want

    def reason(self) -> str:
        """영상이 없는 까닭으로 보이는 화면 글. 카메라 이름은 뺌."""
        if not self.last.get("tiles"):
            return "카메라 칸이 없음(로그인이 풀렸거나 뷰어가 바뀜)"
        if status := self.last.get("status", ""):
            return f"카메라 상태: {status[:30]} — 카메라 폰이 켜져 있고 Alfred 앱이 실행 중인지 확인하세요"
        t = self.last.get("text", "")
        for name in {self.last.get("name", ""), self.want} - {""}:
            t = t.replace(name, "")
        return "화면 글: " + (re.sub(r"\S+@\S+", "", t).strip()[:80] or "없음")

    def tidy(self) -> None:
        """팝업을 닫고 마우스를 구석으로(카메라 위에 두면 조작 버튼이 떠서 같이 찍힘)."""
        self.closer.sweep()
        self.page.mouse.move(1, 1)

    def reopen(self) -> None:
        self.page.goto(self.url, wait_until="domcontentloaded")
        self._frames, self._moved = -1, self.now()

    def wait(self, seconds: float) -> bool:
        """영상이 이어서 들어올 때까지. 절반이 지나면 한 번 새로 엶."""
        end, again, run = self.now() + seconds, self.now() + seconds / 2, 0
        while self.now() < end:
            self.tidy()
            run = run + 1 if self.look() else 0
            if run >= 3 and (self.named or not self.chosen or self.now() > again):
                return True
            if not run and self.now() > again:
                again = end
                self.reopen()
            self.page.wait_for_timeout(1000)
        return False


def _open(pw, headless: bool):
    """Playwright 의 Chromium, 없으면 설치된 Chrome·Edge(서버 PC)."""
    from . import viewer
    args, why = [*viewer.CI_ARGS, "--window-position=0,0", *(["--mute-audio"] if headless else [])], None
    for start in (lambda: viewer._launch(pw, headless=headless, args=args),
                  *(lambda b=b: pw.chromium.launch(channel=viewer.BROWSERS[b]["channel"], headless=headless, args=args)
                    for b in viewer.BROWSERS)):
        try:
            return start()
        except Exception as exc:  # noqa: BLE001
            why = exc
    raise RuntimeError(f"브라우저를 열지 못했습니다: {str(why).splitlines()[0][:200]}")


def watch(live: Live, rep: Report, proc, seconds: float, *, every: float = EVERY, halt: Callable[[], str] | None = None) -> None:
    """녹화하는 동안 살핌. ffmpeg 가 먼저 끝나거나 halt() 가 까닭을 돌려주면 바로 돌아옴."""
    start = prev = live.now()
    next_open, ask = start, start + HALT_EVERY
    try:
        while live.now() - start < seconds and proc.poll() is None:
            live.page.wait_for_timeout(int(max(0.05, min(every, seconds - (live.now() - start))) * 1000))
            try:
                live.tidy()
                live.look()
                if hasattr(proc, "tick"):               # 창 없는 녹화(tap.py)
                    proc.tick()
            except WrongCamera:
                raise
            except Exception as exc:  # noqa: BLE001 — 살피기가 한 번 실패해도 녹화는 계속
                log.debug("살피기 실패: %s", exc)
            t = live.now()
            if halt and t >= ask:
                ask = t + HALT_EVERY
                if why := halt():
                    rep.halted = why
                    return
            if live.still < 5:
                rep.live += t - prev
            prev = t
            if live.still > STALL_SEC and t >= next_open and seconds - (t - start) > 20:
                log.warning("영상이 %.0f초 멈춤 — 새로 엶. %s", live.still, live.reason())
                rep.reopened += 1
                next_open = t + RETRY_SEC[min(rep.reopened, len(RETRY_SEC) - 1)]
                try:
                    live.reopen()
                except Exception as exc:  # noqa: BLE001 — 인터넷이 잠깐 끊긴 것일 수 있음. 다음 간격에 다시
                    log.warning("새로 열지 못함: %s", str(exc).splitlines()[0][:160])
    finally:
        rep.recorded = live.now() - start


def inspect(files: list[Path], rep: Report, exe: str) -> None:
    """만들어진 파일의 길이와 가장 큰 소리. 화면은 안 봄(이름·얼굴이 있음)."""
    rep.files = len(files)
    total, peaks = 0.0, []
    for f in files:
        out = subprocess.run([exe, "-hide_banner", "-nostdin", "-i", str(f), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", check=False).stderr
        if m := re.findall(r"time=(\d+):(\d+):([\d.]+)", out):
            h, mi, s = m[-1]
            total += int(h) * 3600 + int(mi) * 60 + float(s)
        if m := re.search(r"max_volume: (-?[\d.]+|-inf) dB", out):
            peaks.append(-200.0 if m[1] == "-inf" else float(m[1]))
    rep.seconds, rep.peak_db = total, max(peaks, default=None)
    if total < rep.live * 0.8:
        rep.problems.append(f"파일 길이({total:.0f}초)가 영상이 들어온 시간({rep.live:.0f}초)보다 짧습니다.")


def _refresh_token(state: dict) -> str:
    import json
    for o in state.get("origins", []):
        for kv in o.get("localStorage", []):
            if kv.get("name") == "ALFRED_WEB_VIEWER_SETTINGS":
                try:
                    return str((json.loads(kv["value"]).get("auth") or {}).get("refreshToken") or "")
                except (ValueError, AttributeError):
                    return ""
    return ""


def run(*, url: str, state_path: Path, minutes: float, folder: Path, start: Callable, stop: Callable, exe: str,
        errlog: Path | None = None, headless: bool = False, ready: float = READY_SEC,
        halt: Callable[[], str] | None = None) -> int:
    """화면을 열고 녹화까지. start(page) 는 녹화하는 것(프로세스 또는 Tap)을 돌려주고 stop(그것) 은 끝냄."""
    import json

    from . import cameras, identity, viewer
    from .popups import Closer
    state_path, rep, code, proc = Path(state_path), Report(minutes=minutes), 1, None
    if not state_path.exists():
        raise FileNotFoundError(f"세션 파일이 없습니다: {state_path} (먼저 'alfred login')")
    before = set(folder.glob("*.mkv"))
    try:
        with viewer._sync_playwright() as pw:
            browser = _open(pw, headless)
            try:
                ctx = browser.new_context(storage_state=str(state_path), no_viewport=True)
                page = ctx.new_page()
                if not headless:
                    rep.full = fullscreen(page)
                chosen, ear = identity.session_identity(state_path).camera, cameras.Listener(page)
                live = Live(page, Closer(page, home=url), ear, url=url, chosen=chosen)
                page.goto(url, wait_until="domcontentloaded")
                if not live.wait(ready):
                    rep.problems.append(f"{ready:.0f}초 안에 카메라 영상이 들어오지 않아 녹화하지 않았습니다. {live.reason()}")
                else:
                    rep.size = f"{live.last['w']}x{live.last['h']}"
                    rep.audio_track, rep.muted = bool(live.last["audio"]), bool(live.last["muted"])
                    rep.checked_name = live.named
                    if not headless:
                        page.wait_for_timeout(5000)     # '전체 화면을 끝내려면 Esc' 안내가 사라질 시간
                    live.tidy()
                    proc = start(page)
                    watch(live, rep, proc, minutes * 60, halt=halt)
                    if proc.poll() is not None:
                        rep.problems.append(f"녹화가 {rep.recorded:.0f}초 만에 끊겼습니다. {getattr(proc, 'why', '') or tail(errlog)}")
                    else:
                        code = 0
                    stop(proc)                          # 화면을 닫기 전에 먼저
                    if live.closer.actions:
                        log.info("팝업 처리 %d번", len(live.closer.actions))
                    old = _refresh_token(json.loads(state_path.read_text(encoding="utf-8")))
                    rep.token_changed = bool(old) and _refresh_token(ctx.storage_state()) not in ("", old)
            finally:
                stop(proc)
                browser.close()
    except WrongCamera as exc:
        code = 3
        rep.problems.append(str(exc))
    except Exception as exc:  # noqa: BLE001 — 브라우저·접속 오류도 결과로 남김
        code = 1
        rep.problems.append("화면을 열거나 살피지 못했습니다: " + (str(exc).splitlines() or [type(exc).__name__])[0][:200])
    made = sorted(set(folder.glob("*.mkv")) - before)
    if code == 3:
        for f in made:                                  # 다른 사람의 카메라일 수 있으므로 올리는 폴더에서 뺌
            (folder / "wrong_camera").mkdir(exist_ok=True)
            f.replace(folder / "wrong_camera" / f.name)
    elif made:
        inspect(made, rep, exe)
        if rep.live < 1:
            rep.problems.append("녹화하는 동안 영상이 한 번도 들어오지 않았습니다.")
        if rep.problems:
            code = 1
    elif code == 0:
        code = 1
        rep.problems.append("녹화 파일이 만들어지지 않았습니다. " + tail(errlog))
    tell(rep, code)
    return code


def tail(path: Path | None, n: int = 3) -> str:
    """ffmpeg 가 남긴 마지막 몇 줄."""
    try:
        got = [x.strip() for x in Path(path).read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    except (OSError, TypeError):
        return ""
    return " / ".join(got[-n:])[:300]
