"""Alfred 웹뷰어(alfred.camera) 접근 — Google 로그인 **세션**을 저장해 CI(헤드리스)에서 재사용.

Alfred 계정은 Google 로그인이라 CI 에서 이메일/비번 자동입력이 불가합니다(2FA·봇탐지). 그래서
사람이 **한 번** 로컬에서 로그인한 브라우저 세션(storage_state: 쿠키+localStorage)을 저장하고,
그걸 GitHub 시크릿으로 올려 CI 의 Playwright 가 그대로 씁니다(두 과정 = login + session-secret).

  login          : 평소 브라우저에서 가져오고, 안 되면 전용 창에서 사람이 로그인(login.py).
  session-secret : 저장된 세션을 base64 로 GitHub 시크릿(ALFRED_SESSION_B64)에 올림.
  view (CI)      : 저장된 세션으로 라이브뷰를 열고 N 분 유지 — 그동안 alfred record 가 x11grab.

실제 라이브뷰 셀렉터/WebRTC 캡처는 러너에서 실측하며 잡습니다(docs/ALFRED_CLOUD.md).
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from ..logging_setup import get as get_logger

log = get_logger("alfred.viewer")

# Alfred 웹뷰어(라이브뷰). 로그인 안 돼 있으면 로그인으로 리다이렉트됨. 필요 시 alfred.viewer_url
# 또는 --url 로 덮어씁니다. (홈페이지 alfred.camera 가 이 경로를 웹뷰어로 가리킵니다.)
DEFAULT_URL = "https://alfred.camera/webapp/viewer/"
SECRET_NAME = "ALFRED_SESSION_B64"
# CI(헤드리스+WebRTC)용 크로미움 인자: 자동재생 허용·GPU 없는 러너 대응.
CI_ARGS = [
    "--autoplay-policy=no-user-gesture-required",
    "--disable-dev-shm-usage",
    "--no-sandbox",
    "--use-gl=swiftshader",
]


def _sync_playwright():
    from playwright.sync_api import sync_playwright  # 지연 import(플레이라이트 없는 환경 보호)

    return sync_playwright()


def _launch(pw, *, headless: bool, args: list[str] | None = None):
    """Chromium 실행. headless shell 이 없으면 일반 Chromium(channel) 로(학교망 부분설치 대응,
    eclass.browser 와 같은 폴백)."""
    kwargs = {"headless": headless}
    if args:
        kwargs["args"] = args
    try:
        return pw.chromium.launch(**kwargs)
    except Exception as exc:                    # noqa: BLE001
        if headless and "Executable doesn't exist" in str(exc):
            return pw.chromium.launch(channel="chromium", **kwargs)
        raise


# 평소 쓰는 브라우저 프로필로 로그인 세션을 가져올 수 있는 것. 둘 다 Chromium 이라 같은 방식으로 엽니다.
#   channel   : Playwright 가 설치된 브라우저를 고르는 이름
#   exe       : 실행 중인지 볼 프로세스 이름(프로필을 직접 열 때는 닫혀 있어야 함)
#   data      : %LOCALAPPDATA% 아래 사용자 데이터 폴더
#   installed : 설치 확인용 실행 파일 위치(Program Files 기준)
BROWSERS: dict[str, dict] = {
    "chrome": {"name": "Chrome", "channel": "chrome", "exe": "chrome.exe",
               "data": ("Google", "Chrome", "User Data"),
               "installed": ("Google/Chrome/Application/chrome.exe",)},
    "edge": {"name": "Edge", "channel": "msedge", "exe": "msedge.exe",
             "data": ("Microsoft", "Edge", "User Data"),
             "installed": ("Microsoft/Edge/Application/msedge.exe",)},
}
BROWSER_CHOICES = ("auto", *BROWSERS)
NO_BROWSER = ("Chrome 도 Edge 도 찾지 못했습니다. 둘 중 하나를 설치하고 그 브라우저로 alfred.camera 에 로그인한 뒤 "
              "다시 하세요.")


def _local() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"))


def user_data_dir(browser: str = "chrome") -> Path:
    """이 PC 에서 평소 쓰는 그 브라우저의 사용자 데이터 폴더."""
    return _local().joinpath(*BROWSERS[browser]["data"])


def exe_path(browser: str) -> Path | None:
    """그 브라우저의 실행 파일(Playwright 가 찾는 곳과 같음). 없으면 None.
    사용자 데이터 폴더는 브라우저를 지워도 남으므로 보지 않음."""
    spec = BROWSERS[browser]
    roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")] + [str(_local())]
    return next((p for r in roots if r for rel in spec["installed"] if (p := Path(r, rel)).exists()), None)


def installed(browser: str) -> bool:
    return exe_path(browser) is not None


def has_alfred_login(browser: str, profile: str = "Default") -> bool:
    """그 브라우저 프로필의 쿠키 파일에 alfred.camera 가 들어 있는가(값은 암호화돼 있어도 도메인은 그대로 적힘).
    실행 중이라 파일이 잠겨 있으면 모른다고 보고 False."""
    base = user_data_dir(browser) / profile
    for rel in ("Network/Cookies", "Cookies"):
        try:
            with (base / rel).open("rb") as f:
                if b"alfred.camera" in f.read():
                    return True
        except OSError:
            continue
    return False


def visited_alfred(browser: str, profile: str = "Default") -> bool:
    """그 프로필로 alfred.camera 를 쓴 흔적(사이트 설정·로컬 저장소)이 있는가. 쿠키 파일과 달리 실행 중에도 읽힘.
    로그인돼 있다는 뜻은 아니라, 쿠키로 알 수 없을 때만 봄."""
    base = user_data_dir(browser) / profile
    try:
        files = [base / "Preferences", *sorted((base / "Local Storage" / "leveldb").glob("*.l*"))]
    except OSError:
        files = [base / "Preferences"]
    for p in files:
        try:
            if b"alfred.camera" in p.read_bytes():
                return True
        except OSError:
            continue
    return False


def default_browser() -> str:
    """Windows 의 기본 브라우저가 Chrome·Edge 면 그 이름, 아니거나 모르면 빈 글."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice") as k:
            prog = str(winreg.QueryValueEx(k, "ProgId")[0]).lower()
    except (ImportError, OSError):
        return ""
    return "chrome" if prog.startswith("chromehtml") else "edge" if prog.startswith("msedgehtm") else ""


def pick_browser(choice: str = "auto", profile: str = "Default") -> str:
    """쓸 브라우저 이름(chrome|edge). auto: Alfred 쿠키가 있는 쪽 → 쓴 흔적이 있는 쪽 → Windows 기본 브라우저 → Chrome.
    직접 고른 것이 없으면 그 이유로 RuntimeError."""
    choice = (choice or "auto").strip().lower()
    if choice in BROWSERS:
        if not installed(choice):
            other = next(b for b in BROWSERS if b != choice)
            raise RuntimeError(f"{BROWSERS[choice]['name']} 가 이 PC 에 없습니다. 설치하거나 브라우저를 "
                               f"'{BROWSERS[other]['name']}' 또는 '자동' 으로 바꾸세요.")
        return choice
    if choice != "auto":
        raise RuntimeError(f"모르는 브라우저입니다: {choice!r} (auto · chrome · edge)")
    found = [b for b in BROWSERS if installed(b)]
    if not found:
        raise RuntimeError(NO_BROWSER)
    usual = default_browser()
    rules = (("alfred.camera 쿠키 있음", lambda b: has_alfred_login(b, profile)),
             ("alfred.camera 를 쓴 흔적 있음", lambda b: visited_alfred(b, profile)),
             ("Windows 기본 브라우저", lambda b: b == usual))
    reason, hits = "설치된 것 중 먼저", found               # 아무 규칙에도 안 맞으면
    for why, hit in rules:
        if got := [b for b in found if hit(b)]:
            reason, hits = why, got
            break
    pick = usual if usual in hits else hits[0]           # 둘 다 해당하면 기본 브라우저를 먼저
    print(f"[alfred] 브라우저 자동 선택: {BROWSERS[pick]['name']} ({reason})")
    return pick


def _safe_copy(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(src, dst)
    except (PermissionError, OSError):
        try:                                # 잠긴 SQLite 도 대개 공유읽기로 복사됨
            with src.open("rb") as fi, dst.open("wb") as fo:
                shutil.copyfileobj(fi, fo)
        except OSError as exc:
            log.warning("프로필 파일 복사 실패(건너뜀): %s (%s)", src.name, exc)


def copy_chrome_profile(user_data: Path, profile: str, dest_user_data: Path) -> None:
    """실행 중인 Chrome 의 프로필을 임시 User Data 로 복사(잠금 회피). 세션에 필요한 파일만.

    쿠키 복호화 키(Local State)는 같은 Windows 사용자면 DPAPI 로 사본에서도 풀립니다. 그래서
    Chrome 을 닫지 않고도 로그인된 쿠키/로컬스토리지를 그대로 쓸 수 있습니다.
    """
    dest_user_data.mkdir(parents=True, exist_ok=True)
    _safe_copy(user_data / "Local State", dest_user_data / "Local State")
    sp = user_data / profile
    dp = dest_user_data / profile
    for rel in ("Preferences", "Secure Preferences",
                "Cookies", "Cookies-journal",
                "Network/Cookies", "Network/Cookies-journal",
                # 새 Chromium 은 로컬 저장소가 폴더가 아니라 SQLite 파일(실측). 계정 정보가 여기 있음
                "LocalStorage", "LocalStorage-journal", "LocalStorage-wal", "SessionStorage", "SessionStorage-journal"):
        if (sp / rel).is_dir():
            continue
        _safe_copy(sp / rel, dp / rel)
    for sub in ("Local Storage", "Session Storage", "IndexedDB", "WebStorage"):
        if (sp / sub).exists():
            shutil.copytree(sp / sub, dp / sub, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("LOCK"))


# 세션에 담을 도메인 — Alfred 만. 실제 Chrome 프로필을 쓰면 storage_state 가 '모든 사이트' 쿠키를
# 담으므로(은행·구글 등), Alfred 관련만 남겨 시크릿에 올립니다(프라이버시).
SESSION_DOMAINS = ("alfred.camera",)
# Alfred 의 로그인 토큰은 쿠키·localStorage 가 아니라 IndexedDB(Firebase)에 있음(2026-12-28 실측: 이것 없이 연
# 새 브라우저는 로그인 화면으로 감). 로그인에 필요한 것만 담음 — 전부 담으면 firebase_remote_config(약 50KB)
# 때문에 GitHub 시크릿 한도(48KB)를 넘음.
SESSION_IDB = ("firebaseLocalStorageDb", "firebase-installations-database", "firebase-app-check-database")
AUTH_IDB = "firebaseLocalStorageDb"
SECRET_MAX = 48 * 1024              # GitHub 시크릿 한 개의 최대 크기(바이트)
LIST_WAIT_SEC = 20                  # 라이브뷰에서 카메라 목록을 기다리는 시간(고른 카메라가 계정에 있는지 보려고)


def _filter_state(state: dict, needles=SESSION_DOMAINS) -> dict:
    """storage_state 를 지정 도메인(기본 alfred.camera)만, IndexedDB 는 로그인에 필요한 것만 남깁니다."""
    def keep(val: str) -> bool:
        v = str(val or "").lower()
        return any(n in v for n in needles)
    cookies = [c for c in state.get("cookies", []) if keep(c.get("domain", ""))]
    origins = []
    for o in state.get("origins", []):
        if keep(o.get("origin", "")):
            o = dict(o)
            if "indexedDB" in o:
                o["indexedDB"] = [d for d in o["indexedDB"] if d.get("name") in SESSION_IDB]
            origins.append(o)
    return {"cookies": cookies, "origins": origins}


def has_auth_token(state: dict) -> bool:
    """새 브라우저에서도 로그인돼 있을 만큼 담겼는지(Alfred 로그인 토큰 IndexedDB)."""
    return any(d.get("name") == AUTH_IDB for o in state.get("origins", []) for d in o.get("indexedDB", []))


def _running(browser: str = "chrome") -> bool:
    """이 Windows 사용자 세션에 그 브라우저가 떠 있는지(프로필 잠금 판단용)."""
    if os.name != "nt":
        return False
    exe = BROWSERS[browser]["exe"]
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}", "/NH"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", check=False).stdout or ""
    except OSError:
        return False
    return exe in out.lower()


def open_live_view(*, url: str = DEFAULT_URL, state_path: Path, keep_sec: float,
                   headless: bool = True) -> None:
    """(CI) 저장된 세션으로 라이브뷰를 열고 keep_sec 동안 유지(그동안 ffmpeg 가 화면 캡처).

    x11grab 으로 창을 잡으려면 headless=False + Xvfb(DISPLAY) 로 띄워야 합니다(그래야 그 창이
    X 디스플레이에 그려집니다). headless=True 는 오프스크린이라 x11grab 으로 안 잡힙니다.
    """
    state_path = Path(state_path)
    if not state_path.exists():
        raise FileNotFoundError(f"세션 파일이 없습니다: {state_path} (먼저 'alfred login')")
    with _sync_playwright() as pw:
        browser = _launch(pw, headless=headless, args=CI_ARGS)
        ctx = browser.new_context(storage_state=str(state_path),
                                  viewport={"width": 720, "height": 1280})
        page = ctx.new_page()
        # 어느 카메라가 뜨는지는 세션에 적힌 배치·순서가 정함(cameras.py). 고른 카메라가 계정에서 사라지면 다른 카메라가
        # 대신 뜨므로, 목록에 없으면 닫음
        from . import cameras, identity
        chosen, ear = identity.session_identity(state_path).camera, cameras.Listener(page)
        page.goto(url, wait_until="domcontentloaded")
        from .popups import Closer
        closer = Closer(page, home=url)              # 할인 광고·튜토리얼 등 카메라를 가리는 팝업(몇 개든)
        t0 = time.monotonic()
        clear = closer.clear(within=min(30.0, float(keep_sec)))
        # 목록은 페이지가 뜨고 몇 초 뒤에 옴(실측 약 5초). 팝업이 없으면 위의 정리가 그보다 먼저 끝나므로 기다림
        rows = ear.read() if chosen else None
        while chosen and rows is None and time.monotonic() - t0 < LIST_WAIT_SEC:
            closer.sweep()
            page.wait_for_timeout(500)
            rows = ear.read()
        if chosen and rows is None:
            log.warning("카메라 목록을 %d초 안에 받지 못해 고른 카메라가 계정에 있는지 확인하지 못했습니다", LIST_WAIT_SEC)
        if rows is not None and all(c["id"] != chosen for c in rows):
            browser.close()
            raise RuntimeError("고른 카메라가 이 Alfred 계정에 없어 화면을 닫았습니다(다른 카메라를 녹화하지 않게). "
                               "관리 화면 2단계에서 카메라를 다시 고르세요.")
        log.info("Alfred 라이브뷰 유지 %.0f초 (그동안 alfred record 가 x11grab) — 팝업 %s", keep_sec,
                 "없음" if not closer.actions else f"{len(closer.actions)}번 처리" + ("" if clear else ", 아직 가림"))
        closer.watch(max(0.0, float(keep_sec) - (time.monotonic() - t0)))      # 녹화 중에 새로 뜨는 것도
        if closer.actions:
            log.info("팝업 처리 %d번: %s", len(closer.actions),
                     ", ".join(f"{a['what']}({a['rung']})" for a in closer.actions[:10]))
        browser.close()


def expect_to_secrets(account: str, device: str, *, repo: str = "") -> None:
    """클라우드의 신원 게이트가 견줄 값(계정·카메라)을 시크릿으로. 값은 stdin, 비었으면 안 건드림."""
    from .identity import ENV_ACCOUNT, ENV_DEVICE
    for name, value in ((ENV_ACCOUNT, account), (ENV_DEVICE, device)):
        if value:
            subprocess.run(["gh", "secret", "set", name, *(["--repo", repo] if repo else [])], input=value, text=True,
                           encoding="utf-8", check=True)
            print(f"[alfred] GitHub 시크릿 '{name}' 설정 완료" + (f" ({repo})" if repo else ""))


def session_to_secret(*, state_path: Path, name: str = SECRET_NAME, repo: str = "",
                      do_set: bool = False) -> str:
    """저장된 세션을 base64 로 인코딩. do_set 이면 gh 로 GitHub 시크릿에 올립니다(값은 stdin 으로
    넘겨 argv/로그에 안 남게). 아니면 <state>.b64 파일로 쓰고 올릴 명령을 안내합니다."""
    state_path = Path(state_path)
    if not state_path.exists():
        raise FileNotFoundError(f"세션 파일이 없습니다: {state_path} (먼저 'alfred login')")
    b64 = base64.b64encode(state_path.read_bytes()).decode("ascii")
    if len(b64) > SECRET_MAX:
        raise ValueError(f"세션이 GitHub 시크릿 한도를 넘습니다({len(b64)} > {SECRET_MAX} 바이트). "
                         "'alfred login' 으로 다시 저장하세요(필요한 것만 담음).")
    if not has_auth_token(json.loads(state_path.read_bytes())):
        print("[alfred] [!] 세션에 로그인 토큰(IndexedDB)이 없습니다 — 클라우드에서 로그인 화면이 뜹니다. "
              "'alfred login' 으로 다시 저장하세요.", flush=True)
    if do_set:
        cmd = ["gh", "secret", "set", name]
        if repo:
            cmd += ["--repo", repo]
        subprocess.run(cmd, input=b64, text=True, encoding="utf-8", check=True)   # 값은 stdin
        print(f"[alfred] GitHub 시크릿 '{name}' 설정 완료" + (f" ({repo})" if repo else ""))
    else:
        out = state_path.with_suffix(state_path.suffix + ".b64")
        out.write_text(b64, encoding="ascii")
        print(f"[alfred] base64 저장: {out}")
        print(f"[alfred] 올리려면:  gh secret set {name}" + (f" --repo {repo}" if repo else "")
              + f" < \"{out}\"")
    return b64
