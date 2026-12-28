"""Alfred 로그인 가져오기 — 안 되면 되돌아갈 길이 있음.

    평소 브라우저에서 가져오기 ──실패──▶ Alfred 전용 창에서 사람이 직접 로그인 ──▶ 다음부터는 전용 폴더에서 바로
    (전용 폴더로 한 번 성공했으면 처음부터 전용 폴더. 로그인이 풀렸으면 다시 전용 창)

왜 전용 폴더인가: Chrome 136 부터 평소 데이터 폴더는 자동화로 열 수 없고, 복사본은 암호화 열쇠가 달라 쿠키를 잃을 수 있습니다.
전용 폴더는 처음부터 그 폴더에서 로그인하므로 둘 다 해당하지 않습니다. 로그인하는 창은 **자동화 없이** 평소처럼 띄웁니다
(Google 은 자동화된 창의 로그인을 막음). 사람이 창을 닫은 뒤에만 Playwright 로 열어 Alfred 것만 꺼냅니다.

- 확인된 세션만 저장합니다. 실패하면 **예전 세션 파일은 그대로** 두고 0 이 아닌 코드로 끝납니다.
- 전용 폴더에는 Google 로그인이 남습니다. 데이터 폴더 안이라 홈 백업(backup.home)에 들어가지 않습니다.
  시크릿으로 올리면 자동으로 지우고(session-secret --set), 관리 창·관리 화면의 버튼이나 login --forget 으로도 지웁니다.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ..logging_setup import get as get_logger
from . import identity, viewer

log = get_logger("alfred.login")

LIMIT_SEC = 15 * 60                 # 사람이 전용 창에서 로그인하고 닫기까지
GIVE_UP_SEC = 20                    # 이만큼 봐도 계정이 안 보이면 로그인 안 된 것으로 봄
OWN = "alfred_browser"              # 세션 파일 옆의 전용 폴더. 브라우저마다 따로(서로 못 읽음)
MARK = "alfred-ok"                  # 이 폴더로 성공한 적이 있음
_LOGIN_PAGE = re.compile(r"/(log-?in|sign-?in|oauth)(/|$)", re.I)


class Failed(RuntimeError):
    """이 길로는 안 됨. 다음 길로."""


def _say(text: str) -> None:
    print(f"[alfred] {text}", flush=True)


@dataclass
class Want:
    """무엇이 있어야 로그인된 것인가."""

    url: str
    account: str = ""           # 카메라는 로그인한 뒤에 고르므로 여기서 보지 않음(cameras.py)

    def problem(self, state: dict, at: str) -> str:
        """모자란 것. 다 됐으면 빈 글."""
        there, host = urlsplit(at), urlsplit(self.url).hostname or ""
        here = there.hostname or ""
        if here != host and not here.endswith("alfred.camera") or _LOGIN_PAGE.search(there.path):
            return "로그인 화면에 있음"
        who = identity.of_state(state)
        if not (who.email or who.user_id):
            return "Alfred 계정이 보이지 않음(로그인 안 됨)"
        return " / ".join(identity.verify(who, expect_account=self.account))


# ---------------------------------------------------------------------------
# 꺼내기 — Playwright 로 폴더를 열어 Alfred 것만
# ---------------------------------------------------------------------------
def grab(want: Want, *, browser: str, folder: Path, profile: str = "", wait: float = GIVE_UP_SEC,
         hold: bool = False, had_cookies: bool = False) -> dict:
    """확인된 세션. 아니면 Failed. hold: 사람이 Enter 를 칠 때까지 기다림(명령줄)."""
    args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]
    if profile:
        args.append(f"--profile-directory={profile}")
    state, why = {}, ""
    try:
        with viewer._sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                str(folder), channel=viewer.BROWSERS[browser]["channel"], headless=False, no_viewport=True,
                ignore_default_args=["--enable-automation"], args=args)
            try:
                page = ctx.new_page()
                page.goto(want.url, wait_until="domcontentloaded")
                if hold:
                    _say("카메라 라이브뷰가 보이면 이 터미널에서 Enter 를 누르세요.")
                    try:
                        input()
                    except EOFError:
                        hold = False
                began = time.monotonic()
                while True:
                    state = viewer._filter_state(ctx.storage_state(indexed_db=True))
                    why = want.problem(state, page.url)
                    spent = time.monotonic() - began
                    who = identity.of_state(state)
                    if not why and who.device or hold or spent >= wait or why and spent >= GIVE_UP_SEC and not (who.email or who.user_id):
                        break
                    page.wait_for_timeout(1000)
            finally:
                ctx.close()
    except Exception as exc:  # noqa: BLE001 — 못 열어도 다음 길이 있음
        raise Failed(f"{viewer.BROWSERS[browser]['name']} 을(를) 열지 못함: {str(exc).splitlines()[0][:200]}") from exc
    if not why and had_cookies and not state["cookies"]:
        why = "쿠키를 읽지 못함(브라우저의 암호화 때문일 수 있음)"
    if not why and (urlsplit(want.url).hostname or "").endswith("alfred.camera") and not viewer.has_auth_token(state):
        why = "로그인 토큰(IndexedDB)을 담지 못함 — 이대로면 클라우드에서 로그인 화면이 뜸"
    if why:
        raise Failed(why)
    return state


# ---------------------------------------------------------------------------
# 길 1 — 평소 브라우저
# ---------------------------------------------------------------------------
def from_usual(want: Want, *, browser: str, profile: str, copy: bool, work: Path, wait: float | None) -> dict:
    name = viewer.BROWSERS[browser]["name"]
    had = viewer.has_alfred_login(browser, profile)
    kw = {"browser": browser, "profile": profile, "wait": wait or GIVE_UP_SEC, "hold": wait is None, "had_cookies": had}
    if not copy:
        if viewer._running(browser):
            raise Failed(f"{name} 이(가) 켜져 있음(평소 폴더를 직접 열려면 완전히 닫아야 함)")
        return grab(want, folder=viewer.user_data_dir(browser), **kw)
    tmp = work / "alfred_chrome_copy"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        viewer.copy_chrome_profile(viewer.user_data_dir(browser), profile, tmp)
        return grab(want, folder=tmp, **kw)
    except OSError as exc:
        raise Failed(f"프로필을 복사하지 못함: {exc}") from exc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)               # 사본(쿠키 포함) 정리


# ---------------------------------------------------------------------------
# 길 2 — 전용 폴더
# ---------------------------------------------------------------------------
def in_use(folder: Path) -> bool:
    """이 폴더로 브라우저가 떠 있는지. 띄운 프로세스는 다른 프로세스에 넘기고 먼저 끝날 수 있어 잠금으로 봄.
    비정상 종료로 남은 잠금 파일은 떠 있는 것이 아님."""
    if os.name == "nt":
        try:
            with (folder / "lockfile").open("r+b"):          # 브라우저가 쥐고 있으면 쓰기로 열리지 않음
                return False
        except FileNotFoundError:
            return False
        except OSError:
            return True
    try:
        os.kill(int(str((folder / "SingletonLock").readlink()).rpartition("-")[2]), 0)      # 이름-프로세스번호
        return True
    except (OSError, ValueError):
        return False


def keep_going(folder: Path) -> None:
    """새 전용 폴더의 시작 설정을 '이전 세션 이어서 열기' 로. 이것이 꺼져 있으면 브라우저가 '창을 닫으면 끝나는' 쿠키를
    디스크에 적지 않아, 창을 닫은 뒤에는 꺼낼 수 없음(실측. 같은 뜻의 명령줄 옵션으로는 안 됨)."""
    p = folder / "Default" / "Preferences"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(json.dumps({"session": {"restore_on_startup": 1}}), encoding="utf-8")


def by_hand(want: Want, *, browser: str, folder: Path, limit: float = LIMIT_SEC, popen: Callable = subprocess.Popen,
            sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.monotonic) -> None:
    """자동화 없는 창을 띄우고 사람이 로그인한 뒤 닫을 때까지 기다림."""
    exe = viewer.exe_path(browser)
    if exe is None:
        raise Failed(f"{viewer.BROWSERS[browser]['name']} 실행 파일을 찾지 못함")
    keep_going(folder)
    _say("")
    _say(f"Alfred 전용 {viewer.BROWSERS[browser]['name']} 창을 엽니다. 이 PC 화면에서 하세요:")
    _say("  1. 그 창에서 Alfred 에 로그인합니다(처음 한 번).")
    _say("  2. 볼 카메라를 눌러 라이브뷰가 나오는지 봅니다.")
    _say(f"  3. 그 창을 닫습니다. 닫으면 저장합니다({int(limit // 60)}분 안에).")
    args = [str(exe), f"--user-data-dir={folder}", "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
            want.url]
    if os.name != "nt":
        args.insert(1, "--password-store=basic")             # Playwright 와 같은 열쇠
    try:
        proc = popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise Failed(f"창을 열지 못함: {exc}") from exc
    end, seen, quiet = now() + limit, False, 0
    start = now()
    while now() < end:
        if in_use(folder):
            seen, quiet = True, 0
        else:
            quiet += 1
            if quiet >= 3 and (seen or proc.poll() is not None and now() - start > 10):      # 닫히고 파일을 다 쓸 시간
                if not seen:
                    raise Failed("전용 창이 열리지 않음")
                return
        sleep(1.0)
    raise Failed(f"{int(limit // 60)}분 안에 창을 닫지 않음. 로그인을 마치고 창을 닫은 뒤 다시 실행하면 이어집니다")


# ---------------------------------------------------------------------------
def save(state_path: Path, state: dict) -> None:
    """다 쓴 뒤에 바꿔치기 — 쓰다 멈춰도 예전 세션이 남음."""
    tmp = state_path.with_name(state_path.name + ".new")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(state_path)


def leftovers(state_path: Path) -> list[Path]:
    """이 PC 에 남은, 로그인이 든 브라우저 폴더: 전용 폴더, 지우다 만 것, 중지돼 남은 프로필 사본, 예전 판의 폴더."""
    d = Path(state_path).parent
    return sorted(p for pat in (OWN, OWN + ".deleting*", "alfred_chrome_copy", "alfred_chrome_profile") for p in d.glob(pat))


def owned(state_path: Path) -> list[str]:
    """화면에 보일 이름. 없으면 빈 목록."""
    out = []
    for p in leftovers(state_path):
        kids = [b for b in viewer.BROWSERS if (p / b).is_dir()] if p.name == OWN else []
        out += [viewer.BROWSERS[b]["name"] for b in kids] or ["남은 사본"]
    return list(dict.fromkeys(out))


def clear(state_path: Path, *, sleep: Callable[[float], None] = time.sleep) -> tuple[bool, str]:
    """전용 폴더와 남은 사본을 지움 → (다 지웠나, 한 줄). 세션 파일은 건드리지 않음."""
    found = leftovers(state_path)
    if not found:
        return True, "지울 Alfred 전용 브라우저 폴더가 없습니다."
    if any(in_use(p) for f in found for p in (f, *f.glob("*")) if p.is_dir()):
        return False, "Alfred 전용 창이 열려 있어 지우지 않았습니다. 창을 닫은 뒤 다시 하세요."
    for n, p in enumerate(found):
        try:                                              # 이름부터 바꿈: 반만 지워진 폴더를 다음 로그인이 쓰지 않게
            # 번호도 붙임: Windows 시계는 거칠어 연달아 바꾸면 같은 이름이 나와 '이미 있음'으로 실패함(CI 실측)
            gone = p if ".deleting" in p.name else p.rename(p.with_name(f"{OWN}.deleting-{time.time_ns()}-{os.getpid()}-{n}"))
        except OSError as exc:
            return False, f"다른 프로그램이 쓰고 있어 지우지 못했습니다({exc.strerror or exc}). 잠시 뒤 다시 하세요."
        for _ in range(6):                                # 닫은 직후에는 백신·브라우저가 파일을 잠깐 쥐고 있음
            shutil.rmtree(gone, ignore_errors=True)
            if not gone.exists():
                break
            sleep(0.5)
    left = leftovers(state_path)
    if left:
        return False, "일부 파일이 남았습니다. 잠시 뒤 다시 지우세요: " + ", ".join(p.name for p in left)
    return True, "Alfred 전용 브라우저 폴더(그 안의 로그인 포함)를 지웠습니다."


def forget(state_path: Path) -> int:
    ok, text = clear(state_path)
    _say(("[OK] " if ok else "[X] ") + text)
    if ok and Path(state_path).exists():
        _say("저장된 세션 파일은 그대로입니다. 다음에 다시 로그인하면 전용 창이 새로 열립니다.")
    return 0 if ok else 1


def run(want: Want, state_path: Path, *, wait: float | None = None, profile: str = "Default", copy: bool = False,
        browser: str = "auto", source: str = "auto", limit: float = LIMIT_SEC) -> int:
    """source: auto(위 그림) · usual(평소 브라우저만) · own(전용 폴더만). 0 저장함 · 1 못 함(예전 세션 그대로)."""
    state_path = Path(state_path)
    base = state_path.parent / OWN
    state_path.parent.mkdir(parents=True, exist_ok=True)
    known = [b for b in viewer.BROWSERS if (base / b / MARK).exists() and viewer.installed(b)]
    if browser in ("", "auto") and source != "usual" and known:
        b = known[0]                                          # 이미 되는 전용 폴더가 있으면 그것
    else:
        b = viewer.pick_browser(browser, profile)
    own, name = base / b, viewer.BROWSERS[b]["name"]
    reused = (own / MARK).exists()

    def usual() -> dict:
        _say(f"평소 쓰는 {name} 에서 로그인을 가져옵니다…")
        return from_usual(want, browser=b, profile=profile, copy=copy, work=state_path.parent, wait=wait)

    def kept() -> dict:
        if in_use(own):
            raise Failed("전용 창이 아직 열려 있음")
        _say(f"Alfred 전용 {name} 폴더에서 로그인을 꺼냅니다…")
        return grab(want, browser=b, folder=own)

    def asked() -> dict:
        by_hand(want, browser=b, folder=own, limit=limit)
        try:
            return kept()
        except Failed as exc:                                 # 로그인은 했는데 창을 닫으며 풀린 경우의 다음 할 일
            raise Failed(f"{exc}. 전용 창에서 분명히 로그인했다면, 그 창의 설정 → 시작할 때 → '이전 세션 이어서 열기'"
                         "(Chrome 은 '중단한 위치에서 계속하기')를 켜고 로그인한 뒤 다시 닫으세요") from exc
    ways = [usual] if source == "usual" else ([kept] if reused else [usual] if source == "auto" else []) + [asked]
    for n, way in enumerate(ways, 1):
        try:
            state = way()
        except Failed as exc:
            _say(f"[!] 안 됐습니다: {exc}")
            if n < len(ways):
                _say("전용 창에서 직접 로그인하는 방식으로 넘어갑니다.")
            continue
        save(state_path, state)
        if way is not usual:
            (own / MARK).write_text("", encoding="utf-8")
        _say(f"[OK] 세션을 저장했습니다: {state_path} (Alfred 것만, 쿠키 {len(state['cookies'])}개)")
        _say(f"     {identity.of_state(state).masked()}")
        return 0
    _say("[X] 세션을 저장하지 못했습니다. " + ("예전에 저장한 세션은 그대로 두었습니다." if state_path.exists() else "저장된 세션이 없습니다."))
    return 1
