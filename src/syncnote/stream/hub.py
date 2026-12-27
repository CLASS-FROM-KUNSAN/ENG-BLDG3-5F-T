"""내장 오디오 서버: 인코딩된 바이트를 여러 청취자에게 나눠 보냅니다.

Icecast 같은 별도 서버 없이 표준 라이브러리(http.server)만으로 돕니다.
mp3 / aac(ADTS) 는 프레임마다 동기 신호가 있어서, 청취자가 중간에
들어와도 다음 프레임부터 바로 재생됩니다. 그래서 헤더를 따로 들고
있을 필요가 없습니다(ogg/opus 는 그게 안 돼서 고르지 않았습니다).

느린 청취자 하나가 전체를 막으면 안 됩니다. 청취자마다 큐를 따로
두고, 큐가 가득 차면(=client_buffer_kb 만큼 밀리면) 그 청취자만
끊습니다. 송출은 계속됩니다.

회선이 달라도 기다리는 시간이 비슷하도록:
- 들어오면 방금 나간 소리(BURST 초)를 한꺼번에 줘서 브라우저가 바로 재생을 시작함
- 큐에서 LAG 초 넘게 밀린 소리는 버리고 지금 소리로 건너뜀
- 보내는 쪽 버퍼를 작게 둠. 크면 밀린 것이 운영체제 안에 쌓여 위의 규칙이 보지 못함

로그인 방식(auth = "login", 기본): 게이트를 모두 지난 접속만(gate.py). 주소에는 아무 비밀도 없습니다.

  GET  /                 게이트 화면 또는 재생 페이지
  POST /gate/<단계>      student · pc · totp
  POST /alarm /logout    경보 끄기(인증 앱) · 나가기
  GET  /live             오디오 스트림
  GET  /screen           화면(screen.py, 켰을 때만)
  GET  /status           JSON 상태

토큰 방식(auth = "token"): /live · / · /status 에 ?t=<토큰>. 화면은 볼 수 없습니다.
"""

from __future__ import annotations

import hmac
import json
import queue
import select
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

from ..admin_server.web import Lines, Talk
from ..logging_setup import get as get_logger
from . import pages
from .gate import COOKIE_SEC, STEPS

log = get_logger("stream.hub")

CONTENT_TYPES = {"mp3": "audio/mpeg", "aac": "audio/aac"}
CHUNK = 4096
COOKIE = "syncnote_stream"
MAX_BODY = 4096
BURST = 8.0                       # 들어오자마자 한꺼번에 주는 지난 소리(초)
LAG = 6.0                         # 이보다 밀리면 지금 소리로 건너뜀(초)
SOUND_BUF, SCREEN_BUF = 32 * 1024, 128 * 1024      # 보내는 버퍼(바이트)
STILL = 10.0                      # 화면이 그대로일 때 다시 보내는 간격(초)
RECHECK = 5.0                     # 듣거나 보는 중에도 이 간격으로 접속을 다시 확인


@dataclass
class _Listener:
    addr: str
    q: queue.Queue
    since: float = field(default_factory=time.time)
    dropped: bool = False
    skipped: int = 0

    def get(self) -> bytes | None:
        """다음에 보낼 소리. 너무 밀렸으면 쌓인 것을 버리고 가장 새것. 끝이면 None."""
        got = self.q.get()
        while got is not None and time.monotonic() - got[0] > LAG and not self.q.empty():
            got = self.q.get()
            self.skipped += 1
        return None if got is None else got[1]


class Hub:
    """인코더 출력 -> 청취자 큐들."""

    def __init__(self, *, max_listeners: int = 5, client_buffer_kb: int = 512) -> None:
        self.max_listeners = int(max_listeners)
        # 큐 한 칸 = CHUNK 바이트. 최소 4칸은 둡니다.
        self.slots = max(4, int(client_buffer_kb) * 1024 // CHUNK)
        self._lock = threading.Lock()
        self._listeners: list[_Listener] = []
        self._recent: deque[tuple[float, bytes]] = deque()
        self.bytes_in = 0
        self.closed = False
        self.total_listeners = 0

    # -- 청취자 --------------------------------------------------------
    def join(self, addr: str) -> _Listener | None:
        with self._lock:
            if self.closed:
                return None
            if self.max_listeners > 0 and len(self._listeners) >= self.max_listeners:
                return None
            lst = _Listener(addr=addr, q=queue.Queue(maxsize=self.slots))
            now = time.monotonic()
            old = b"".join(c for at, c in self._recent if now - at < BURST)
            if old:
                lst.q.put_nowait((now, old))
            self._listeners.append(lst)
            self.total_listeners += 1
        log.info("청취자 접속: %s (현재 %d명)", addr, self.count)
        return lst

    def leave(self, lst: _Listener) -> None:
        with self._lock:
            if lst in self._listeners:
                self._listeners.remove(lst)
        log.info("청취자 나감: %s (현재 %d명)%s", lst.addr, self.count,
                 " — 너무 느려서 끊었습니다" if lst.dropped else "")

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._listeners)

    # -- 인코더 쪽 -----------------------------------------------------
    def publish(self, chunk: bytes) -> None:
        if not chunk:
            return
        self.bytes_in += len(chunk)
        now = time.monotonic()
        with self._lock:
            self._recent.append((now, chunk))
            while now - self._recent[0][0] > BURST:
                self._recent.popleft()
            listeners = list(self._listeners)
        for lst in listeners:
            if lst.dropped:
                continue
            try:
                lst.q.put_nowait((now, chunk))
            except queue.Full:
                lst.dropped = True
                try:
                    lst.q.put_nowait(None)  # 깨워서 끝내게
                except queue.Full:
                    pass

    def close(self) -> None:
        with self._lock:
            self.closed = True
            listeners = list(self._listeners)
        for lst in listeners:
            try:
                lst.q.put_nowait(None)
            except queue.Full:
                lst.dropped = True


def check_token(expected: str, given: str) -> bool:
    if not expected:
        return True
    return hmac.compare_digest(expected.encode(), (given or "").encode())


def make_server(hub: Hub, *, host: str, port: int, path: str, codec: str, token: str,
                player_page: bool = True, title: str = "실시간 송출", gate=None, screen=None,
                https: bool = False, proxied: bool = False) -> ThreadingHTTPServer:
    """gate 가 있으면 로그인 방식(token 은 안 봄). https = 접속하는 쪽이 HTTPS(serve/funnel).
    proxied = 앞에 tailscale 이 있어 X-Forwarded-For 를 믿어도 됨."""
    stream_path = "/" + path.lstrip("/")
    ctype = CONTENT_TYPES[codec]
    # __Host- : 같은 이름의 다른 주소가 이 쿠키를 심거나 바꾸지 못함(HTTPS 에서만 쓸 수 있는 이름)
    cookie = "__Host-" + COOKIE if https else COOKIE

    class Handler(Talk):
        server_version = "syncnote-stream"
        sys_version = ""
        idle = 120                        # tailscale serve 는 쉬는 연결을 90초 갖고 있음. 이쪽이 먼저 끊으면 그 순간의 요청이 실패함

        def log_message(self, fmt, *args):  # noqa: A003 - http.server 의 이름
            log.debug("%s %s", self.address_string(), fmt % args)

        def _deny(self, code: int, msg: str) -> None:
            body = msg.encode("utf-8")
            if self.command == "POST":
                self.close_connection = True      # 본문을 읽지 않고 거절
            self.send_response(code)
            self.end(body, "text/plain; charset=utf-8")

        # -- 로그인 방식 --------------------------------------------------
        def _who(self) -> str:
            """접속한 주소. tailscale serve/funnel 은 X-Forwarded-For 를 스스로 채움."""
            peer = self.client_address[0]
            if proxied and peer in ("127.0.0.1", "::1"):
                return (self.headers.get("X-Forwarded-For") or peer).split(",")[-1].strip()[:64]
            return peer

        def _ticket(self) -> str:
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == cookie:
                    return v
            return ""

        def _set_cookie(self, ticket: str, age: int = COOKIE_SEC) -> None:
            self.send_header("Set-Cookie", f"{cookie}={ticket}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}"
                             + ("; Secure" if https else ""))

        def _html(self, body: bytes, code: int = 200, ticket: str = "") -> None:
            self.send_response(code)
            if ticket:
                self._set_cookie(ticket)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", pages.CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end(body, "text/html; charset=utf-8")

        def _home(self, ticket: str = "", *, forget: bool = False) -> None:
            self.send_response(303)
            if ticket or forget:
                self._set_cookie(ticket, 0 if forget else COOKIE_SEC)
            self.send_header("Location", "/")
            self.end(b"")

        def _same_site(self) -> bool:
            """다른 사이트가 대신 보낸 요청인지."""
            site = self.headers.get("Sec-Fetch-Site")
            if site:
                return site in ("same-origin", "none")
            origin = self.headers.get("Origin")
            return not origin or urlsplit(origin).netloc in (self.headers.get("Host"), self.headers.get("X-Forwarded-Host"))

        def do_POST(self):  # noqa: N802 - http.server 의 이름
            size = self.headers.get("Content-Length") or ""
            if gate is None or self.path not in ("/alarm", "/logout", *(f"/gate/{x}" for x in STEPS)):
                self._deny(404, "없는 경로입니다.")
            elif not size.isdecimal() or int(size) > MAX_BODY:
                self._deny(413, "요청이 너무 큽니다.")
            elif not self._same_site():
                self._deny(403, "다른 사이트에서 보낸 요청입니다.")
            else:
                form = parse_qs(self.rfile.read(int(size)).decode("utf-8", "replace"), keep_blank_values=True)
                name, secret = form.get("name", [""])[0], form.get("secret", [""])[0]
                mine, who = self._ticket(), self._who()
                if self.path == "/logout":
                    gate.logout(mine, who)
                    self._home(forget=True)
                elif self.path == "/alarm":
                    why = gate.clear_alarm(mine, who, secret)
                    if why:
                        self._front(gate.look(mine, who), why, 401)
                    else:
                        self._home()
                else:
                    v = gate.submit(self.path.rpartition("/")[2], mine, who, name, secret)
                    if v.error:
                        self._front(v, code=401)
                    else:                          # 새로고침해도 다시 보내지 않게
                        self._home(v.ticket)

        def _front(self, v, error: str = "", code: int = 200) -> None:
            page = (pages.watch(title, stream_path, screen=screen is not None, alarm=v.alarm, error=error)
                    if v.step == "done" else pages.gate(title, v))
            self._html(page, code, v.ticket)

        def _gated(self, path: str) -> None:
            if path == "/":
                self._front(gate.look(self._ticket(), self._who()))
            elif path not in (stream_path, "/status", "/screen"):
                self._deny(404, "없는 경로입니다.")
            elif not gate.ok(self._ticket(), self._who()):
                self._deny(401, "로그인이 필요합니다. 이 주소의 첫 화면에서 들어가세요.")
            elif path == stream_path:
                self._stream()
            elif path == "/screen":
                self._screen()
            else:
                self._status()

        def _watching(self):
            """부르면 듣거나 보는 것을 이어도 되는지. 나가기는 바로, 기기·경보는 RECHECK 마다 확인."""
            ticket, who = self._ticket(), self._who()
            last = [time.monotonic()]

            def still() -> bool:
                if gate is None:
                    return True
                if not gate.keeper.has(ticket):
                    return False
                if time.monotonic() - last[0] < RECHECK:
                    return True
                last[0] = time.monotonic()
                return gate.still(ticket, who)
            return still

        def _status(self) -> None:
            info = {"listeners": hub.count, "bytes": hub.bytes_in, "codec": codec}
            if screen is not None:
                info |= {"viewers": screen.viewers, "screen_error": bool(screen.error)}
            body = json.dumps(info).encode()
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.end(body, "application/json")

        def _flow(self, ctype: str, buf: int) -> None:
            """끝없이 보내는 답의 머리글."""
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, buf)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()                # 보낼 것이 아직 없어도 연결됐음을 바로 알림

        def _push(self, data: bytes) -> None:
            self.wfile.write(data)
            self.wfile.flush()

        def _gone(self) -> bool:
            """보는 사람이 창을 닫았는지. 보낼 것이 없는 동안에도 자리를 바로 비우려고."""
            return bool(select.select([self.connection], [], [], 0)[0]) and not self.connection.recv(1, socket.MSG_PEEK)

        def _screen(self) -> None:
            if screen is None:
                self._deny(404, "화면 중계가 꺼져 있습니다([stream.screen] enabled).")
                return
            view = screen.watch()
            if view is None:
                self._deny(503, "보는 사람이 가득 찼거나 송출이 끝났습니다.")
                return
            log.info("화면 보기 시작: %s (현재 %d명)", self._who(), screen.viewers)
            still, seen, sent = self._watching(), 0, 0.0
            try:
                self._flow("multipart/x-mixed-replace; boundary=frame", SCREEN_BUF)
                self._push(b"--frame\r\n")
                while still() and not self._gone() and (got := view.next(1.0)) is not None:
                    n, frame = got
                    began = time.monotonic()
                    if not frame or n == seen and began - sent < STILL:
                        continue
                    self._push(b"Content-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(frame)
                               + frame + b"\r\n--frame\r\n")      # 경계를 바로 뒤에 붙여야 크롬이 이 그림을 곧바로 그림
                    seen, sent = n, time.monotonic()
                    view.took(sent - began)
            except OSError:                        # 끊김 · 30초 동안 받지 않음
                pass
            finally:
                view.close()
                log.info("화면 보기 끝: %s (현재 %d명)", self._who(), screen.viewers)

        def do_GET(self):  # noqa: N802 - http.server 의 이름
            url = urlsplit(self.path)
            if gate is not None:
                self._gated(url.path)
                return
            given = (parse_qs(url.query).get("t") or [""])[0]
            if not check_token(token, given):
                self._deny(403, "토큰이 맞지 않습니다.")
                return
            if url.path == stream_path:
                self._stream()
            elif url.path == "/status":
                self._status()
            elif url.path == "/" and player_page:
                self._html(pages.token_player(title, stream_path + (f"?t={quote(given)}" if given else "")))
            else:
                self._deny(404, "없는 경로입니다.")

        def _stream(self) -> None:
            who = f"{self._who()} {self.headers.get('Tailscale-User-Login', '')}".strip()
            still = self._watching()
            lst = hub.join(who)
            if lst is None:
                self._deny(503, "청취자 수가 가득 찼거나 송출이 끝났습니다.")
                return
            try:
                self._flow(ctype, SOUND_BUF)
                while True:
                    chunk = lst.get()
                    if chunk is None or not still():
                        break                      # 송출 끝 · 나가기 · 기기가 빠짐 · 경보
                    self._push(chunk)
            except OSError:                        # 끊김 · 30초 동안 받지 않음
                pass
            finally:
                hub.leave(lst)

    class Server(Lines, ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            """끊긴 접속의 긴 오류 자취를 화면에 쏟지 않게."""
            log.debug("요청 처리 중 끊김: %s", client_address, exc_info=True)

    server = Server((host, int(port)), Handler)
    server.daemon_threads = True
    return server
