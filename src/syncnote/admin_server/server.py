"""상시 관리 서버 — Tailscale 망 안에서 `https://<이 PC 의 Tailscale 이름>:<포트>`(인증서를 못 받으면 http). 여기서는 조립만 합니다.

권한별로 나뉜 부분(docs/ADMIN_SERVER.md "권한 분리"):
- web.py      권한 없음 — 브라우저를 상대. 낮은 Windows 계정(LOCAL SERVICE)으로 따로 돎
- channel.py  둘 사이의 통로(127.0.0.1, 서로 열쇠 확인)
- core.py     권한 판단 — 게이트·세션·승인. 이 사용자 계정
- checks·report·owner_token·apps·link  비밀을 쓰는 일. core 가 허락한 뒤에만

웹 쪽을 아직 설치하지 않았으면(scripts/admin_web_task.ps1) 예전처럼 한 프로세스로 엽니다.
"""

from __future__ import annotations

import hashlib
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

from ..logging_setup import get as get_logger
from . import cert, channel, checks, console, link, web
from .alarm import Alarm
from .alarm import path_of as alarm_path
from .anchor import Anchors, Keeper
from .audit import Audit
from .board import Board, here
from .control import Control
from .core import Core, make_conn_check
from .gate import Gatekeeper
from .guard import Integrity, Watcher, gone, stop_web_task
from .leftover import CHECK_SEC, Sweeper
from .notify import Notifier
from .passkey import Passkeys
from .passkey import path_of as passkey_path
from .recovery import Recovery
from .report import ReportCode, forget_old_key
from .stepup import StepUp
from .stepup import path_of as stepup_path
from .strong import Strong
from .strong import path_of as strong_path

log = get_logger("admin_server")


def make_server(host: str, port: int, *, ssl_ctx: ssl.SSLContext | None = None, **core_args) -> ThreadingHTTPServer:
    """한 프로세스로 여는 서버(웹 쪽 설치 전 · 테스트)."""
    core = Core(**core_args)
    return web.make_http(host, port, lambda req: vars(core.handle(req)), ssl_ctx)


# ---------------------------------------------------------------------------
# 상시 실행
# ---------------------------------------------------------------------------
def port_busy(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        try:
            return s.connect_ex((host, port)) == 0
        except OSError:                                  # 이름을 모름
            return False


def code_stamp() -> tuple[str, float]:
    """지금 돌고 있는 우리 코드와 화면 파일의 (모습, 가장 최근에 바뀐 때). 자동 업데이트가 바꾸면 달라짐."""
    here = Path(__file__).resolve().parent
    files = {str(Path(f).resolve()) for m in list(sys.modules.values()) if (f := getattr(m, "__file__", None))}
    files = {f for f in files if Path(f).is_relative_to(here.parent)} | {str(p) for p in (here / "static").iterdir()}
    out, newest = hashlib.sha256(), 0.0
    for f in sorted(files):
        try:
            st = Path(f).stat()
            out.update(f"{f}|{st.st_mtime_ns}|{st.st_size}\n".encode())
            newest = max(newest, st.st_mtime)
        except OSError:
            out.update(f"{f}|없음\n".encode())
    return out.hexdigest(), newest


def start_again() -> bool:
    """이 프로세스가 끝나는 대로 작업 스케줄러의 AdminServer 를 다시 띄우게 해 둠. 안 되면 작업이 15분 안에 스스로 다시 뜸."""
    if sys.platform != "win32":
        return False
    from ..exec_policy import _powershell, ps_env
    ps = ("$n='AdminServer'; $p='\\Sync Note\\'; for ($i=0; $i -lt 24; $i++) { Start-Sleep -Seconds 5; "
          "$t = Get-ScheduledTask -TaskPath $p -TaskName $n -ErrorAction SilentlyContinue; if (-not $t) { break }; "
          "if (\"$($t.State)\" -eq 'Ready') { Start-ScheduledTask -InputObject $t; break } }")
    try:
        subprocess.Popen([_powershell(), "-NoProfile", "-NonInteractive", "-Command", ps], env=ps_env(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        log.warning("다시 띄우기를 맡기지 못했습니다(15분 안에 스스로 다시 뜸): %s", exc)
        return False
    return True


def rest(down: threading.Event, sec: float) -> bool:
    """다음 점검까지 쉼. 그사이 잠기면 바로 True."""
    return down.wait(sec)


SETTLE_SEC = 30.0           # 마지막으로 바뀐 지 이만큼 지나야 다 받은 것으로 봄


class Updated:
    """켜진 뒤로 코드가 바뀌었고, 다 받은 것으로 보이는가."""

    def __init__(self, stamp=code_stamp):
        self.stamp, self.born = stamp, stamp()[0]

    def ready(self, now: float) -> bool:
        seen, newest = self.stamp()
        return seen != self.born and now - newest >= SETTLE_SEC


def _stamp(path: str) -> int:
    try:
        return Path(path).stat().st_mtime_ns
    except OSError:
        return 0


def speaks_https(host: str, port: int) -> bool:
    """열려 있는 서버가 https 로 답하는지. 설정을 바꾸고 아직 다시 켜지 않았을 수 있어 직접 물어봄(누구인지는 안 봄)."""
    ctx = ssl._create_unverified_context()  # noqa: S323 — 비밀을 보내지 않음
    try:
        with socket.create_connection((host, port), timeout=3) as s, ctx.wrap_socket(s):
            return True
    except ssl.SSLError as exc:                          # 이름 없이 물으면 끊는데(web.by_name), 그것도 https 로 한 답임
        return "UNRECOGNIZED_NAME" in (exc.reason or "")
    except OSError:
        return False


_REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?/(?!\.{1,2}$)[A-Za-z0-9._-]+")


def admin_repo(cfg) -> tuple[str, str]:
    """승인 코드·소유자 확인·접속 링크에 쓰는 저장소. [admin_server] repo, 비우면 [github] owner/repo.

    적었는데 모양이 틀리면 [github] 로 넘어가지 않고 ("", "") — 이 저장소의 관리자가 승인하는 사람이라,
    오타 때문에 다른 저장소의 관리자가 승인하게 되면 안 됩니다."""
    spec = str(cfg.get("admin_server.repo", "") or "").strip()
    if not spec:
        return str(cfg.get("github.owner", "") or "").strip(), str(cfg.get("github.repo", "") or "").strip()
    if not _REPO.fullmatch(spec):
        log.error("config.toml 의 [admin_server] repo 는 \"소유자/저장소\" 모양이어야 합니다 — 고칠 때까지 위험한 작업은 막힙니다")
        return "", ""
    owner, repo = spec.split("/")
    return owner, repo


def run(cfg, *, publish_only: bool = False, dry_run: bool = False) -> int:
    """설정대로 서버를 열고 계속 둠(작업 스케줄러가 띄움). 꺼져 있으면 0 으로 끝."""
    from ..paths import Layout
    from ..stream import tailnet

    ac = cfg.get("admin_server", {}) or {}
    if not bool(ac.get("enabled", True)):
        log.info("관리 서버가 꺼져 있습니다([admin_server] enabled = false)")
        return 0
    port = int(ac.get("port", 8765))
    want_https = bool(ac.get("https", True))
    owner, repo = admin_repo(cfg)
    devices = checks.DeviceList()
    allowed = list(ac.get("allowed_devices", []) or [])
    warned = False
    while True:                                          # Tailscale 이 준비될 때까지(크래시 반복 대신 기다림)
        try:
            node = tailnet.status(tailnet.find_exe())
            if node.running and node.ipv4:
                break
            why = f"상태 {node.backend_state or '?'}"
        except Exception as exc:  # noqa: BLE001
            why = str(exc)
        if not warned:
            log.warning("Tailscale 이 준비되지 않아 관리 서버를 기다립니다(60초마다 다시): %s", why)
            warned = True
        note = link.Status(Layout(cfg.data_dir).state)
        note.write(ok=False, msg=f"Tailscale 이 준비되지 않았습니다({why}). 앱을 열어 로그인하세요.", url="", repo=f"{owner}/{repo}")
        if publish_only:
            print(note.read().get("msg", why))
            return 1
        time.sleep(60)

    split = channel.installed()
    link_dir = channel.root() / "link"
    if split and not publish_only and channel.core_alive(link_dir):
        log.info("관리 서버 본체가 이미 실행 중입니다")
        return 0
    cert_dir = link_dir if split else Layout(cfg.data_dir).state / "admin_server"
    got = cert.ensure(node.dns_name, cert_dir) if want_https else cert.Got(False)
    if got.why:
        log.warning("%s: %s", "https 인증서를 갱신하지 못했습니다" if got.ok else "https 로 열지 못해 http 로 엽니다", got.why)
    https = got.ok
    if publish_only and port_busy(node.ipv4, port):      # 실제로 열려 있는 쪽의 주소를 올림
        https = speaks_https(node.ipv4, port)
    url = link.server_url(node.ipv4, port, https=https, dns_name=node.dns_name)
    if publish_only:
        changed, msg = link.publish(url, owner, repo, dry_run=dry_run, ip=node.ipv4)
        ok = changed or msg == link.SAME
        if not dry_run:
            link.Status(Layout(cfg.data_dir).state).write(ok=ok, msg=msg, url=url, repo=f"{owner}/{repo}", tls=got.why)
        print(f"주소      {url}\n저장소    {owner}/{repo}\n설명란    {'[O]' if ok else '[X]'} {msg}")
        up = port_busy(node.ipv4, port)
        if want_https:
            print("HTTPS     " + ("[O]" if https and not got.why else "[X] " + (
                got.why or "인증서는 있지만 서버가 아직 http 입니다. 관리 서버를 다시 켜세요.")))
        print("서버      " + ("[O] 열려 있음" if up else "[X] 열려 있지 않음 — 링크를 눌러도 안 열립니다. scripts\\admin_server.bat 을 실행하세요."))
        return 0 if ok else 1
    if not split and port_busy(node.ipv4, port) and not here(node.ipv4, port):      # 잠김 안내판은 관리 서버가 아님
        log.info("관리 서버가 이미 실행 중입니다(%s)", url)
        return 0
    pair = (str(cert_dir / "server.crt"), str(cert_dir / "server.key"))
    label = f"{node.dns_name.split('.')[0] or node.host_name} ({node.ipv4}:{port})"
    audit = Audit(Layout(cfg.data_dir).state / "admin_server" / "audit.jsonl")
    forget_old_key()
    approval = ReportCode(owner, repo)
    if not approval.configured():
        log.warning("[admin_server] repo 와 [github] owner/repo 로 정한 저장소가 없어 승인 코드를 보낼 수 없습니다 — 위험한 작업은 막힙니다")
    state = Layout(cfg.data_dir).state
    control = Control(state)
    gk = Gatekeeper(idle_sec=float(ac.get("session_idle_minutes", 30)) * 60)
    holder: dict = {}

    notifier = Notifier(approval, owner, repo)          # 비공개 권고(자세히) + owner 메일(짧게) — 이중 안내

    def alert(text: str) -> None:
        notifier("lockdown" if text.startswith("관리 서버를 잠갔습니다") else "security", text)

    gk.on_global_lock = lambda gate: notifier.later("alarm", f"전역 실패 상한에 닿아 `{gate}` 게이트를 잠갔습니다(10분). "
                                                             "여러 IP 에서 대입하고 있을 수 있습니다.")
    alarm = Alarm(alarm_path(state))
    # 패스키는 https 주소에 묶임. 안쪽에서 https · node 가 바뀌면 따라감(이름이 바뀌면 서버를 다시 켜고, 예전 패스키는 못 씀)
    passkeys = Passkeys(passkey_path(state), origin=lambda: f"https://{node.dns_name.lower()}:{port}" if https and node.dns_name else "",
                        totp_secret=alarm.secret, label=node.dns_name.split(".")[0] or node.host_name)
    strong = Strong(strong_path(state), totp_secret=alarm.secret, passkey=passkeys.required)
    core_args = {
        "label": label, "audit": audit, "approval": approval, "gatekeeper": gk, "control": control,
        "alarm": alarm, "strong": strong, "passkeys": passkeys, "quick": str(ac.get("quick_login", "passkey")),
        "stepup": StepUp(stepup_path(state), owner=owner, mail_why=strong.mail_why, report_ready=approval.configured),
        "split": split, "allowed": allowed, "on_lockdown": lambda r, d: holder["watcher"].on_lockdown(r, d),
        "on_alarm": lambda why: notifier("alarm", f"관리 서버 경보가 울렸습니다.\n\n- 사유: {why}\n- 이제 들어오기·승인은 "
                                                  "인증 앱 코드로만 됩니다.\n- 활동 기록이 어긋난 경보면 서버 PC 에서 "
                                                  "`scripts\\admin_audit.bat` 부터 실행하세요.\n- 끄기: 접속과 활동 기록에 모르는 기기가 "
                                                  "없는지 본 뒤, 서버 PC 의 `scripts\\admin_unlock.bat` 에서 관리 서버의 '경보' 를 고르거나 "
                                                  "관리 화면의 [경보 해제]. 둘 다 인증 앱 코드가 필요합니다."),
        "device_check": lambda ip, fresh: checks.check_device(ip, devices, allowed=allowed, fresh=fresh)}
    down = threading.Event()                             # 잠겨서 이 프로세스를 끝낼 때
    if control.active() is not None:
        log.error("관리 서버가 잠겨 있어 문을 닫은 채 해제만 기다립니다(%s). 풀려면 이 PC 에서 scripts\\admin_unlock.bat",
                  control.active().get("reason"))
    # 나뉜 설치면 웹의 python 으로 띄움(방화벽이 그것만 태일넷에서 받고, 밖으로 나가는 것은 막음)
    board = Board(node.ipv4, port, control.lock_file(), lambda: pair if https else ("", ""),
                  exe=str(channel.root() / ".python" / "python" / "python.exe") if split else "")
    web_now: dict = {}                                   # 한 프로세스로 열 때의 웹 서버
    if split:                                            # 이 프로세스는 망에 열리지 않음 — 웹 쪽이 염
        if channel.outdated():
            log.warning("%s", channel.OLD_WEB)
        exe = channel.root() / ".python" / "python" / "python.exe"
        core = Core(**core_args, conn_check=make_conn_check(node.ipv4, port, str(exe)))
        chan = channel.Channel(core.handle)
        chan.start()

        def republish() -> None:
            if control.active() is None:
                board.leave()
                chan.publish(link_dir, host=node.ipv4, port=port, https=https, name=node.dns_name)
        republish()
        reopen = republish
        rotate = lambda: chan.rotate(link_dir)  # noqa: E731
        stop = chan.close
    else:
        log.warning("관리 서버의 웹과 본체가 같은 계정에서 돕니다. 나누려면 scripts\\admin_web_task.ps1 을 한 번 실행하세요")
        core = Core(**core_args)

        def reopen() -> None:
            stop()
            if control.active() is not None:             # 잠긴 동안에는 포트를 열지 않음. 풀리면 Watcher 가 부름
                return
            board.leave()
            ctx = web.tls_context(*pair) if https else None
            srv = web.make_http(node.ipv4, port, lambda req: vars(core.handle(req)), ctx, node.dns_name, web.PLAIN_PORT)
            web_now.update(srv=srv, ctx=ctx, stamp=_stamp(pair[0]))
            threading.Thread(target=srv.serve_forever, name="admin-server", daemon=True).start()

        def stop() -> None:
            srv = web_now.pop("srv", None)
            if srv is not None:
                srv.shutdown()
                srv.server_close()
        reopen()
        republish, rotate = reopen, lambda: None

    def seal_broken(why: str) -> None:
        quiet = control.active() is not None or core.alarm.on       # 이미 울리는 중이면 core.ring 이 알리지 않음
        core.ring(why)
        if quiet:
            alert(f"{why}\n\n서버 PC 에서 `scripts\\admin_audit.bat` 으로 자세히 보세요. 되찾는 순서는 docs/ADMIN_COMPROMISE.md 4.4.")

    def shut() -> None:
        """잠기자마자: 도는 작업을 멈추고 문을 닫음. 잠갔다는 답이 화면에 닿을 틈만 둠."""
        core.alfred.stop()
        time.sleep(1.0)
        stop()

    def end_web() -> bool:
        """웹을 끝내고 포트가 닫힌 것을 본 뒤, 그 자리에 안내판을 띄움."""
        if split:
            stop_web_task()
        closed = gone(lambda: port_busy(node.ipv4, port) and not here(node.ipv4, port))
        board.show(control.active())                     # 안 닫혔어도 띄움: 포트가 비면 그때 앉음
        return closed

    keeper = Keeper(audit, Anchors(owner, repo), on_break=seal_broken)
    watcher = Watcher(control=control, gatekeeper=gk, audit=audit, integrity=Integrity(state),
                      lockdown=core.lockdown, rotate=rotate, republish=republish, alert=alert,
                      anchor=keeper.kick, close=shut, down=down.set, stop_web=end_web)
    sweeper = Sweeper(state, core.alarm, Recovery(state, now=time.time), control, audit, ring=core.ring, tell=alert, times=2)
    watcher.every(CHECK_SEC, sweeper.run)
    holder["watcher"] = watcher
    watcher.start()
    keeper.start()
    con = console.Console(core.console, state)
    con.start()
    log.info("관리 서버를 열었습니다: %s", url)
    looked, updated = time.time(), Updated()
    try:
        while True:
            board.show(control.active())                 # 잠긴 채 뜬 본체, 또는 안내판이 죽었을 때
            if want_https and time.time() - looked >= (cert.RETRY_SEC if got.why else cert.CHECK_SEC):
                looked, was = time.time(), got.why
                got = cert.ensure(node.dns_name, cert_dir)
                if got.why and got.why != was:
                    log.warning("https 인증서: %s", got.why)
                if got.ok != https:                      # 이제 받았거나(http → https) 끝내 만료됨(https → http)
                    https = got.ok
                    url = link.server_url(node.ipv4, port, https=https, dns_name=node.dns_name)
                    log.warning("관리 서버 주소가 바뀌었습니다: %s", url)
                    reopen()
            if https and "srv" in web_now and _stamp(pair[0]) != web_now["stamp"]:      # admin_link.bat 이 받아 놓은 것도.
                web_now["ctx"].load_cert_chain(*pair)    # 새 연결부터 새 인증서(나뉜 웹은 파일을 보고 스스로 바꿈)
                web_now["stamp"] = _stamp(pair[0])
            if bool(ac.get("publish_link", True)) and control.active() is None:       # 매번 설명란을 읽어 보고, 없거나 다르면 다시 올림
                changed, msg = link.publish(url, owner, repo, ip=node.ipv4)
                ok = changed or msg == link.SAME
                link.Status(state).write(ok=ok, msg=msg, url=url, repo=f"{owner}/{repo}", tls=got.why)
            if rest(down, link.CHECK_SEC):
                log.error("잠겨서 관리 서버 프로세스를 끝냅니다. 새 프로세스가 문을 닫은 채 해제를 기다립니다")
                start_again()
                return 0
            # 예전에는 업데이트를 받아도 다시 로그온할 때까지 옛 본체가 돌아, 새 화면의 버튼과 어긋났음.
            # Alfred 로그인·업로드 같은 작업이 도는 중이면 끝난 뒤에
            if not core.alfred.busy and updated.ready(time.time()):
                log.warning("새 코드를 받아 관리 서버를 다시 켭니다(다시 로그인해야 합니다)")
                start_again()
                return 0
            try:                                         # 태일넷 IP 가 바뀌면 다시 열기(작업 스케줄러가 곧 다시 띄움)
                seen = tailnet.status(tailnet.find_exe())
                now_ip, now_name = seen.ipv4, seen.dns_name
            except Exception:  # noqa: BLE001
                now_ip, now_name = node.ipv4, node.dns_name
            if want_https and now_name and now_name != node.dns_name:
                log.warning("이 PC 의 Tailscale 이름이 바뀌어(%s → %s) 관리 서버를 다시 엽니다", node.dns_name, now_name)
                return 0
            if now_ip and now_ip != node.ipv4:
                log.warning("태일넷 IP 가 바뀌어(%s → %s) 관리 서버를 다시 엽니다", node.ipv4, now_ip)
                return 0
    finally:
        keeper.stop()
        con.close()
        stop()


def main(argv: list[str] | None = None) -> int:
    import argparse

    from ..config import load

    ap = argparse.ArgumentParser(prog="python -m syncnote admin-server",
                                 description="Tailscale 망 안의 상시 관리 서버(3중 게이트)")
    ap.add_argument("--publish-only", action="store_true", help="접속 링크만 저장소 설명란에 올림")
    ap.add_argument("--dry-run", action="store_true", help="--publish-only 와 함께: 바뀔 설명란만 보여 줌")
    ap.add_argument("--owner-token", action="store_true",
                    help="승인을 기다리는 접속을 서버 PC 에서 소유자 토큰으로 승인(웹을 거치지 않음)")
    args = ap.parse_args(argv)
    if args.owner_token:
        from ..paths import Layout
        return console.owner_token_cli(Layout(load(lenient=True).data_dir).state)
    return run(load(lenient=True), publish_only=args.publish_only, dry_run=args.dry_run)
