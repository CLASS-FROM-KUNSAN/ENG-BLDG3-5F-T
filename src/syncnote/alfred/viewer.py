"""Alfred 웹뷰어(alfred.camera) 접근 — Google 로그인 **세션**을 저장해 CI(헤드리스)에서 재사용.

Alfred 계정은 Google 로그인이라 CI 에서 이메일/비번 자동입력이 불가합니다(2FA·봇탐지). 그래서
사람이 **한 번** 로컬에서 로그인한 브라우저 세션(storage_state: 쿠키+localStorage)을 저장하고,
그걸 GitHub 시크릿으로 올려 CI 의 Playwright 가 그대로 씁니다(두 과정 = login + session-secret).

  login          : 창 있는 브라우저로 alfred.camera 를 열고, 사람이 Google 로그인한 뒤 세션 저장.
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


def chrome_user_data_dir() -> Path:
    """이 PC 의 '평소 쓰는 Chrome' 사용자 데이터 폴더."""
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "Google" / "Chrome" / "User Data"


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
                "Network/Cookies", "Network/Cookies-journal"):
        _safe_copy(sp / rel, dp / rel)
    for sub in ("Local Storage", "Session Storage", "IndexedDB"):
        if (sp / sub).exists():
            shutil.copytree(sp / sub, dp / sub, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("LOCK"))


# 세션에 담을 도메인 — Alfred 만. 실제 Chrome 프로필을 쓰면 storage_state 가 '모든 사이트' 쿠키를
# 담으므로(은행·구글 등), Alfred 관련만 남겨 시크릿에 올립니다(프라이버시).
SESSION_DOMAINS = ("alfred.camera",)


def _filter_state(state: dict, needles=SESSION_DOMAINS) -> dict:
    """storage_state 를 지정 도메인(기본 alfred.camera)만 남깁니다."""
    def keep(val: str) -> bool:
        v = str(val or "").lower()
        return any(n in v for n in needles)
    cookies = [c for c in state.get("cookies", []) if keep(c.get("domain", ""))]
    origins = [o for o in state.get("origins", []) if keep(o.get("origin", ""))]
    return {"cookies": cookies, "origins": origins}


def _chrome_running() -> bool:
    """이 Windows 사용자 세션에 chrome.exe 가 떠 있는지(프로필 잠금 판단용)."""
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", check=False).stdout or ""
    except OSError:
        return False
    return "chrome.exe" in out.lower()


def save_session(*, url: str = DEFAULT_URL, state_path: Path, wait: float | None = None,
                 channel: str = "chrome", profile_dir: Path | None = None,
                 use_real_chrome: bool = False, chrome_profile: str = "Default",
                 copy_profile: bool = False) -> Path:
    """창 있는 **진짜 Chrome** 으로 url 을 열고, (이미 로그인돼 있으면) 세션을 state_path 에 저장.

    Google OAuth 는 Playwright 가 제어하는 브라우저에서 '안전하지 않은 브라우저' 로 끝내 막습니다
    (빈 팝업에서 멈춤). 가장 확실한 길은 **로그인을 새로 하지 않고**, 당신이 **평소 쓰는 Chrome
    프로필(이미 Alfred/Google 로그인됨)을 그대로 여는 것**입니다(use_real_chrome=True). 그러면
    OAuth 없이 라이브뷰가 바로 뜨고, 그 쿠키/스토리지를 세션으로 저장합니다.

    use_real_chrome=True + copy_profile=False(기본, **권장**): **Chrome 을 완전히 닫고** 평소
      프로필을 **직접** 엽니다. 세션이 그대로 있으니 로그인 화면이 안 뜹니다(가장 확실).
    use_real_chrome=True + copy_profile=True: Chrome 을 안 닫아도 되게 프로필을 임시 복사해
      사본으로 엽니다. 단, 실행 중 Chrome 이 Cookies/localStorage 를 잠그면 사본에 세션이 빠져
      로그인 화면이 뜰 수 있습니다(그때는 copy_profile 없이 Chrome 닫고 다시 하세요).
    use_real_chrome=False 면 전용 프로필에서 직접 로그인(대개 Google 이 막음 — 되면 좋고).
    wait(초)를 주면 그만큼 기다렸다 저장(무인), 아니면 콘솔에서 Enter 를 기다립니다.
    """
    state_path = Path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    copy_dir = None
    if use_real_chrome and copy_profile:
        copy_dir = state_path.parent / "alfred_chrome_copy"
        shutil.rmtree(copy_dir, ignore_errors=True)
        print("[alfred] 실행 중인 Chrome 을 닫지 않도록 프로필을 임시 복사합니다(쿠키 복호화는 같은 "
              "사용자라 가능)...")
        copy_chrome_profile(chrome_user_data_dir(), chrome_profile, copy_dir)
        profile = copy_dir
        prof_args = [f"--profile-directory={chrome_profile}"]
    elif use_real_chrome:
        if _chrome_running():
            raise RuntimeError(
                "Chrome 이 실행 중입니다. 평소 프로필을 직접 열려면 Chrome 을 **완전히 닫고** 다시 "
                "실행하세요(트레이·백그라운드 포함). 닫기 싫으면 --copy-profile 로 복사본을 쓰세요.")
        profile = chrome_user_data_dir()
        print(f"[alfred] 평소 Chrome 프로필을 직접 엽니다: {profile} (프로필 '{chrome_profile}')")
        prof_args = [f"--profile-directory={chrome_profile}"]
    else:
        profile = Path(profile_dir) if profile_dir else state_path.parent / "alfred_chrome_profile"
        profile.mkdir(parents=True, exist_ok=True)
        prof_args = []
    launch = {
        "user_data_dir": str(profile),
        "headless": False,
        "no_viewport": True,
        "ignore_default_args": ["--enable-automation"],
        "args": ["--disable-blink-features=AutomationControlled", "--start-maximized", *prof_args],
    }
    filtered: dict = {"cookies": [], "origins": []}
    try:
        with _sync_playwright() as pw:
            try:
                ctx = pw.chromium.launch_persistent_context(channel=channel, **launch)
            except Exception as exc:            # noqa: BLE001 — Chrome 없으면 번들로
                if use_real_chrome:
                    raise                       # 사본엔 번들 폴백이 의미 없음(복사/경로 문제면 재시도)
                log.warning("진짜 Chrome(channel=%s) 실행 실패 — 번들 Chromium 으로 폴백"
                            "(Google 로그인이 막힐 수 있음): %s", channel, exc)
                ctx = pw.chromium.launch_persistent_context(**launch)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(url, wait_until="domcontentloaded")
            if use_real_chrome:
                print("\n[alfred] 당신의 Chrome 프로필(사본)로 열었습니다 — 이미 로그인돼 있으면 로그인 불필요.")
                print("[alfred] 카메라 **라이브뷰**가 보이는지 확인하세요(안 보이면 거기서 라이브뷰로 이동).")
            else:
                print("\n[alfred] 열린 Chrome 에서 Google 로그인을 끝내고, 카메라 **라이브뷰**가 보이게 하세요.")
            if wait:
                print(f"[alfred] {int(wait)}초 뒤 세션을 저장합니다...")
                time.sleep(float(wait))
            else:
                try:
                    input("[alfred] 다 됐으면 이 터미널에서 Enter 를 누르세요... ")
                except EOFError:
                    time.sleep(60)              # 무인(파이프) 이면 60초 뒤 저장
            filtered = _filter_state(ctx.storage_state())
            state_path.write_text(json.dumps(filtered), encoding="utf-8")
            ctx.close()
    finally:
        if copy_dir is not None:
            shutil.rmtree(copy_dir, ignore_errors=True)   # 사본(쿠키 포함) 정리
    nc = len(filtered.get("cookies", []))
    print(f"[alfred] 세션 저장됨: {state_path}  (alfred.camera 쿠키 {nc}개만; 다른 사이트 제외)")
    if nc == 0:
        print("[alfred] [!] alfred.camera 쿠키가 0개 - 라이브뷰가 로그인된 상태가 아니었을 수 있습니다.")
    return state_path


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
        page.goto(url, wait_until="domcontentloaded")
        # TODO(러너 실측): 카메라 라이브뷰를 최대화/전체화면으로 여는 클릭. UI 셀렉터는 로그인한
        # 실제 페이지를 러너에서 보며 확정합니다. 지금은 첫 페이지를 그대로 유지.
        log.info("Alfred 라이브뷰 유지 %.0f초 (그동안 alfred record 가 x11grab) ...", keep_sec)
        time.sleep(float(keep_sec))
        browser.close()


def session_to_secret(*, state_path: Path, name: str = SECRET_NAME, repo: str = "",
                      do_set: bool = False) -> str:
    """저장된 세션을 base64 로 인코딩. do_set 이면 gh 로 GitHub 시크릿에 올립니다(값은 stdin 으로
    넘겨 argv/로그에 안 남게). 아니면 <state>.b64 파일로 쓰고 올릴 명령을 안내합니다."""
    state_path = Path(state_path)
    if not state_path.exists():
        raise FileNotFoundError(f"세션 파일이 없습니다: {state_path} (먼저 'alfred login')")
    b64 = base64.b64encode(state_path.read_bytes()).decode("ascii")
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
