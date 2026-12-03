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


def save_session(*, url: str = DEFAULT_URL, state_path: Path, wait: float | None = None,
                 channel: str = "chrome", profile_dir: Path | None = None) -> Path:
    """창 있는 **진짜 Chrome** 으로 url 을 열고, 사람이 로그인하면 세션을 state_path 에 저장.

    Google OAuth 는 '자동화 브라우저'(Chrome for Testing)에서 '안전하지 않은 브라우저' 로 막습니다.
    그래서 (1) channel="chrome" 로 설치된 **진짜 Chrome** 을, (2) 자동화 플래그(--enable-automation /
    AutomationControlled)를 떼고, (3) 전용 영속 프로필(user-data-dir)로 띄웁니다 — 그래야 Google
    로그인이 통과하고 로그인이 그 프로필에 유지됩니다. Chrome 이 없으면 번들 Chromium 으로 폴백
    (그 경우 Google 로그인이 막힐 수 있습니다).

    wait(초)를 주면 그만큼 기다렸다 저장(무인), 아니면 콘솔에서 Enter 를 기다립니다.
    """
    state_path = Path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    profile = Path(profile_dir) if profile_dir else state_path.parent / "alfred_chrome_profile"
    profile.mkdir(parents=True, exist_ok=True)
    launch = {
        "user_data_dir": str(profile),
        "headless": False,
        "no_viewport": True,
        "ignore_default_args": ["--enable-automation"],
        "args": ["--disable-blink-features=AutomationControlled", "--start-maximized"],
    }
    with _sync_playwright() as pw:
        try:
            ctx = pw.chromium.launch_persistent_context(channel=channel, **launch)
        except Exception as exc:            # noqa: BLE001 — Chrome 없으면 번들로
            log.warning("진짜 Chrome(channel=%s) 실행 실패 — 번들 Chromium 으로 폴백"
                        "(Google 로그인이 막힐 수 있음): %s", channel, exc)
            ctx = pw.chromium.launch_persistent_context(**launch)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded")
        print("\n[alfred] 열린 Chrome 에서 Google 로그인을 끝내고, 카메라 **라이브뷰**가 보이게 하세요.")
        if wait:
            print(f"[alfred] {int(wait)}초 뒤 세션을 저장합니다...")
            time.sleep(float(wait))
        else:
            try:
                input("[alfred] 다 됐으면 이 터미널에서 Enter 를 누르세요... ")
            except EOFError:
                time.sleep(60)              # 무인(파이프) 이면 60초 뒤 저장
        ctx.storage_state(path=str(state_path))
        ctx.close()
    print(f"[alfred] 세션 저장됨: {state_path}  (프로필: {profile})")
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
