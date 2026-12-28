"""관리 서버의 웹 쪽 — 권한 없음. 브라우저 요청을 받아 본체(core.py)에 넘기고 답을 돌려줄 뿐입니다.

이 파일은 낮은 계정(LOCAL SERVICE)으로 **혼자** 돌도록 따로 복사됩니다(scripts/admin_web_task.ps1). 그래서
- 표준 라이브러리만 쓰고 syncnote 의 다른 파일을 import 하지 않습니다(tests/test_admin_split.py 가 막음).
- 비밀번호·토큰을 저장하거나 비교하지 않고, 로그인 여부도 모릅니다. 판단은 모두 본체가 합니다.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import html
import json
import posixpath
import re
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

PROTOCOL = 2                       # 본체와 주고받는 형식. 바꾸면 웹 쪽을 다시 설치해야 함
COOKIE = "sn_admin"
MAX_BODY = 128 * 1024
MAX_TARGET = 2048
MAX_REPLY = 8 * 1024 * 1024
IDLE_SEC = 75                      # 답한 뒤 이만큼은 연결을 열어 둠. 화면이 스스로 다시 읽는 간격(15초)보다 길어야 새로 맺지 않음
ZIP_MIN = 1000                     # 이보다 작으면 압축해도 한 묶음(패킷)이라 이득이 없음
KEEP = "private, max-age=31536000, immutable"      # 주소에 내용의 해시가 든 파일만. 내용이 바뀌면 주소가 바뀜
REPLY_SEC = 180                    # GitHub 에 코드를 올리는 요청이 가장 오래 걸림
# 본체 없이도 보여야 하는 오류 화면의 모양(값은 static/tokens.css 와 같아야 함 — 시험이 확인). 이 글만 CSP 에서 허용
ERROR_CSS = ("*{box-sizing:border-box}body{margin:0;min-height:100vh;background:#181817;color:#f3ece1;font:16px/1.5 "
             "\"Malgun Gothic\",\"Apple SD Gothic Neo\",\"Noto Sans CJK KR\",\"Noto Sans KR\",system-ui,sans-serif;word-break:keep-all}"
             "main{max-width:460px;margin:0 auto;padding:24px 16px 32px}h1{margin:0 0 24px;font-size:24px;line-height:1.3}"
             "section{padding:16px;border:1px solid #d0604f;border-radius:12px;background:#321d1a}"
             "h2{margin:0 0 8px;font-size:20px}p{margin:0 0 16px;overflow-wrap:anywhere}"
             "small{display:block;margin-top:16px;font-size:13px;color:#bdb6ab}"
             "a{display:flex;align-items:center;justify-content:center;height:44px;border-radius:8px;background:#dcbf95;color:#1d1a17;"
             "font-size:14px;font-weight:700;text-decoration:none}a:focus-visible{outline:2px solid #e6cba3;outline-offset:2px}"
             "@media(prefers-color-scheme:light){body{background:#fff8ed;color:#2f2a26}section{border-color:#b44e3a;background:#fbe9e4}"
             "small{color:#6b5646}a{background:#7a5c45;color:#ffffff}a:focus-visible{outline-color:#7a4b2c}}")
CSP = ("default-src 'self'; style-src 'self' 'sha256-"
       + base64.b64encode(hashlib.sha256(ERROR_CSS.encode("utf-8")).digest()).decode("ascii")
       + "'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
AGAIN_FROM, AGAIN_TO = 2.0, 120.0   # IP 로 온 https 를 끊은 뒤, 이 사이(초)에 다시 오면 들여서 안내함
PLAIN_PORT = 80
AGAIN_SEC = 15                     # 기다리면 풀릴 수 있는 오류 화면이 스스로 다시 여는 간격
# 본체에 묻지 않고 웹 쪽이 혼자 내는 오류: 코드 → (상태 번호, 제목, 할 일, 기다리면 풀릴 수 있나). 본체 것은 errors.py
ERRORS = {
    "wrong_address": (409, "이름 주소로 옮기는 중입니다", "이 PC의 이름 주소로 옮깁니다. 옮긴 뒤 열리지 않으면 "
                      "이 기기의 Tailscale 앱에서 Tailscale DNS 사용을 켜세요.", False),
    "core_down": (503, "관리 서버 본체가 꺼져 있습니다", "서버 PC에 로그온돼 있는지 확인하세요. 켜지는 중이면 잠시 뒤 열립니다.", True),
    "bad_request": (400, "요청을 읽을 수 없습니다", "홈에서 다시 들어가세요. 계속 나오면 화면을 새로 고치세요.", False),
    "too_long": (414, "주소가 너무 깁니다", "홈에서 다시 들어가세요.", False),
    "too_big": (413, "보낸 내용이 너무 큽니다", "내용을 줄여 다시 보내세요.", False),
    "method": (405, "쓸 수 없는 요청입니다", "홈에서 다시 들어가세요.", False),
}
Forward = Callable[[dict], dict]   # 요청 → {status, type, body(bytes), cookie, location, keep}


# ---------------------------------------------------------------------------
# 정규화 — 웹과 본체가 **같은 함수**를 씁니다(본체는 이 모듈을 import). 정상 웹은 여기서 걸린 요청을
# 본체에 보내지 않으므로, 본체가 같은 검사에서 걸리는 요청을 받으면 '웹이 바뀌었다' 는 확실한 신호입니다.
# ---------------------------------------------------------------------------
_COOKIE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_SAFE_PATH = "/-._~!$&'()*+,;=:@"
FIELDS = frozenset({"v", "method", "target", "ip", "port", "local", "cookie", "body"})


def normalize_target(target: str) -> str | None:
    """요청 주소의 정규형. 디코딩 한 번 → normpath → 다시 인코딩한 값이 원래와 같아야 함. 아니면 None."""
    if not isinstance(target, str) or not target.startswith("/") or len(target) > MAX_TARGET:
        return None
    if any(c in target for c in "\x00\\#") or any(ord(c) < 0x21 or ord(c) > 0x7e for c in target):
        return None
    path, _, query = target.partition("?")
    try:
        raw = unquote(path, errors="strict")
    except UnicodeDecodeError:
        return None
    if "\x00" in raw or "\\" in raw or "//" in raw or ".." in raw.split("/"):
        return None
    norm = posixpath.normpath(raw)
    if raw.endswith("/") and norm != "/":
        return None
    if norm != raw or quote(norm, safe=_SAFE_PATH) != path:
        return None
    return path + ("?" + query if query else "")


def normalize_cookie(value: str) -> str:
    """세션 쿠키 정규형(token_urlsafe(32) = 43자). 모양이 다르면 빈 값."""
    return value if isinstance(value, str) and _COOKIE_RE.fullmatch(value) else ""


def json_depth_ok(body: str, limit: int = 6) -> bool:
    """JSON 본문이 객체 하나이고 깊이가 limit 이하인가."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return False

    def depth(x, d=1):
        if d > limit:
            return False
        if isinstance(x, dict):
            return all(isinstance(k, str) and depth(v, d + 1) for k, v in x.items())
        if isinstance(x, list):
            return all(depth(v, d + 1) for v in x)
        return True
    return isinstance(data, dict) and depth(data)


def is_api(target: object) -> bool:
    """화면이 부른 것(JSON 으로 답함). 나머지는 사람이 연 주소라 오류 화면으로 답함."""
    return isinstance(target, str) and target.startswith("/api/")


def error_page(status: int, body: dict, go: str = "") -> bytes:
    """오류 화면 한 장. go 가 있으면 저절로 그 주소로 옮김. 스크립트·다른 파일 없이 뜸(본체가 꺼져도 보여야 하므로)."""
    esc = lambda k: html.escape(str(body.get(k, "")))  # noqa: E731
    wait = bool(body.get("retry"))
    turn = f"1;url={go}" if go else str(AGAIN_SEC) if wait else ""
    note = f"{AGAIN_SEC}초마다 스스로 다시 확인합니다. " if wait else ""
    again = "바로 가기" if go else "홈으로" if status in (400, 404, 405, 413, 414) else "다시 확인"
    return ('<!DOCTYPE html>\n<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            '<meta name="color-scheme" content="dark light">'
            + (f'<meta http-equiv="refresh" content="{html.escape(turn)}">' if turn else "")
            + f'<title>{esc("title")} · sync-note</title><style>{ERROR_CSS}</style></head><body><main>'
              f'<h1>sync-note 관리 서버</h1><section role="alert"><h2>{esc("title")}</h2><p>{esc("message")}</p>'
              f'<a href="{html.escape(go or "/")}">{again}</a><small>{note}오류 {esc("error")} · {status}</small></section></main></body></html>'
            ).encode("utf-8")


class CoreDown(Exception):
    """본체에 닿지 않음(꺼짐·재시작 중·로그온 전)."""


class ChannelClient:
    """본체로 가는 통로. 양쪽이 서로 열쇠를 확인한 뒤에만 요청을 보냅니다(가짜 본체에 비밀번호를 주지 않게)."""

    def __init__(self, port: int, key: bytes) -> None:
        self.port, self.key = port, key

    def __call__(self, req: dict) -> dict:
        try:
            with Client(("127.0.0.1", self.port), authkey=self.key) as conn:
                conn.send_bytes(json.dumps({**req, "v": PROTOCOL}).encode("utf-8"))
                if not conn.poll(REPLY_SEC):
                    raise CoreDown("답이 없음")
                head = json.loads(conn.recv_bytes(64 * 1024))
                return {**head, "body": conn.recv_bytes(MAX_REPLY)}
        except (OSError, EOFError, ValueError, AuthenticationError) as exc:
            raise CoreDown(type(exc).__name__) from exc


class Lines:
    """열린 연결을 기억했다가 서버를 닫을 때 같이 끊음. 끊지 않으면 이어 쓰는 연결이 예전 열쇠를 든 채 계속 답함."""

    def __init__(self, *args, **kw) -> None:
        self._open, self._guard = set(), threading.Lock()
        super().__init__(*args, **kw)

    def server_close(self) -> None:
        super().server_close()
        with self._guard:
            left = list(self._open)
        for sock in left:
            try:
                socket.socket.shutdown(sock, socket.SHUT_RDWR)      # TLS 라도 바로 끊음
            except OSError:
                pass

    def process_request_thread(self, request, client_address) -> None:
        with self._guard:
            self._open.add(request)
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._guard:
                self._open.discard(request)

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exc_info()[1], OSError):               # 상대가 끊은 것은 오류가 아님
            super().handle_error(request, client_address)


class Talk(BaseHTTPRequestHandler):
    """관리 서버와 중계가 같이 쓰는 연결 방식. 느린 회선에서는 연결을 새로 맺는 왕복이 가장 비싸므로 한 연결을 이어 씀."""

    protocol_version = "HTTP/1.1"
    timeout = 30                                      # 요청을 보내다 멈춘 연결을 붙잡아 두지 않음
    idle = IDLE_SEC
    wbufsize = 64 * 1024                              # 머리글과 본문을 한 번에 보냄
    disable_nagle_algorithm = True                    # 앞의 답을 받았다는 신호를 기다리지 않고 바로 보냄
    _used = False

    def handle_one_request(self) -> None:
        if self._used:
            self.connection.settimeout(self.idle)     # 다음 요청을 기다리는 동안만
        self._used = True
        super().handle_one_request()

    def parse_request(self) -> bool:
        self.connection.settimeout(self.timeout)
        if not super().parse_request():
            return False
        if self.command != "POST" and (self.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in self.headers):
            self.close_connection = True              # 읽지 않은 본문이 다음 요청으로 읽히지 않게
        return True

    def handle_expect_100(self) -> bool:
        ok = super().handle_expect_100()
        self.wfile.flush()                            # 모아 보내므로, 상대가 기다리는 이 답은 바로
        return ok

    def _accepts(self) -> str:
        return (getattr(self, "headers", None) or {}).get("Accept-Encoding", "")      # 요청 줄이 깨졌으면 머리글이 없음

    def end(self, body: bytes, ctype: str = "") -> None:
        """본문까지 보내고 끝냄. 글이면 압축."""
        if ctype.startswith(("text/", "application/json")) and len(body) >= ZIP_MIN:
            self.send_header("Vary", "Accept-Encoding")
            if re.search(r"\bgzip\b(?!\s*;\s*q=0(\.0*)?\s*(,|$))", self._accepts()):
                body = gzip.compress(body, 6, mtime=0)
                self.send_header("Content-Encoding", "gzip")
        if ctype:
            self.send_header("Content-Type", ctype)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


def _peer(sock: socket.socket) -> str:
    try:
        return sock.getpeername()[0]
    except OSError:
        return ""


def _point(base: str, sock: socket.socket) -> None:
    """https 주소에 http 로 온 사람(옛 즐겨찾기)을 https 로. 가는 곳은 이 서버의 이름뿐이고 상대가 적은 Host 는 안 씀."""
    with sock.makefile("rb") as f:
        line = f.readline(MAX_TARGET + 64).split()
        for _ in range(100):                      # 읽지 않고 끊으면 답이 지워질 수 있음
            if f.readline(8192) in (b"\r\n", b"\n", b""):
                break
    if not base or len(line) != 3 or line[0] not in (b"GET", b"HEAD"):
        return
    path = normalize_target(line[1].decode("latin-1")) or "/"
    sock.sendall(f"HTTP/1.1 302 Found\r\nLocation: {base}{path}\r\nCache-Control: no-store\r\n"
                 "Content-Length: 0\r\nConnection: close\r\n\r\n".encode("latin-1"))


class _Side(ThreadingHTTPServer):
    """80번: 포트나 https 를 빼고 주소만 넣은 사람을 base 로 보내기만 함. 본체에는 아무것도 넘기지 않음."""
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, host: str, port: int, base: str) -> None:
        self.base, self._on = base, False
        super().__init__((host, port), None)

    def process_request_thread(self, request, client_address) -> None:
        try:
            request.settimeout(Talk.timeout)
            _point(self.base, request)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)

    def serve_forever(self, *a, **k) -> None:
        self._on = True
        super().serve_forever(*a, **k)

    def close(self) -> None:
        if self._on:
            self.shutdown()
        self.server_close()


class _Server(Lines, ThreadingHTTPServer):
    daemon_threads = True
    tls: ssl.SSLContext | None = None
    base = ""                                         # https 로 열 때의 주소(https://이름:포트)
    side: _Side | None = None                         # 80번으로 온 사람을 base 로 보내는 것

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self._refused: dict[str, float] = {}

    def by_name(self, sock, asked: str | None, _ctx) -> int | None:
        """TLS 첫 인사의 이름이 인증서와 다르면(IP 로 오면 비어 있음) 경고가 뜨기 전에 끊음.
        요즘 브라우저는 http 주소도 https 로 먼저 열어 보고, 안 되면 http 로 다시 옴 → 그때 _point 가 이름 주소로 보냄.
        https://IP 를 직접 적은 사람은 되돌아오지 않으므로, 잠시 뒤 다시 오면 들여서(경고가 뜸) 옮기는 화면을 보여 줌."""
        if asked and asked.lower() == (urlsplit(self.base).hostname or ""):
            return None
        ip, t = sock.getpeername()[0], time.monotonic()
        first = self._refused.get(ip, 0.0)
        if AGAIN_FROM <= t - first <= AGAIN_TO:
            return None
        if t - first > AGAIN_TO:                       # 브라우저가 곧바로 되풀이하는 것은 새로 세지 않음
            self._refused = {k: v for k, v in self._refused.items() if t - v <= AGAIN_TO}
            self._refused[ip] = t
        return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME

    def serve_forever(self, *a, **k) -> None:
        if self.side is not None:
            threading.Thread(target=self.side.serve_forever, name="admin-http", daemon=True).start()
        super().serve_forever(*a, **k)

    def server_close(self) -> None:
        super().server_close()
        if self.side is not None:                      # 잠글 때 이 문도 함께 닫힘
            self.side.close()

    def process_request_thread(self, request, client_address) -> None:
        if self.tls is not None:                      # 첫 글자를 봐야 하므로 받는 실이 아니라 여기서(느린 상대가 다른 사람을 막지 않게)
            try:
                request.settimeout(Talk.timeout)
                if request.recv(1, socket.MSG_PEEK) != b"\x16":
                    self._point(request)
                    self.shutdown_request(request)
                    return
                request = self.tls.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
            except OSError:
                self.shutdown_request(request)
                return
        super().process_request_thread(request, client_address)

    def _point(self, sock: socket.socket) -> None:
        _point(self.base, sock)
        self._refused.pop(_peer(sock), None)

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)     # Windows: 다른 프로그램이 같은 포트를 가로채지 못하게
        if exclusive is not None:
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


def make_http(host: str, port: int, forward: Forward, ssl_ctx: ssl.SSLContext | None = None,
              name: str = "", plain: int | None = None) -> ThreadingHTTPServer:
    """plain: 주소만 넣은 사람을 https 로 보내는 포트(보통 80). 다른 프로그램이 쓰고 있으면 그것만 빼고 엶."""
    secure = ssl_ctx is not None

    class Handler(Talk):
        server_version = "sync-note-admin"
        sys_version = ""

        def log_message(self, fmt, *args):            # 주소만 있는 요청 줄도 남기지 않음(기록은 본체의 활동 기록)
            pass

        def _send(self, status: int, body: bytes, ctype: str, *, cookie: str = "", location: str = "",
                  keep: bool = False) -> None:
            self.send_response(status)
            self.send_header("Cache-Control", KEEP if keep and status == 200 and not cookie else "no-store")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if cookie:
                self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Strict"
                                 + ("; Secure" if secure else ""))
            if location:
                self.send_header("Location", location)
            self.end(body, ctype)

        def _error(self, code: str) -> None:
            status, title, message, retry = ERRORS[code]
            body = {"error": code, "title": title, "message": message, "retry": retry}
            if is_api(getattr(self, "path", "")):
                return self._send(status, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                  "application/json; charset=utf-8")
            go = srv.base if code == "wrong_address" else ""
            return self._send(status, error_page(status, body, go), "text/html; charset=utf-8")

        def _astray(self) -> bool:
            """https 인데 인증서의 이름이 아닌 주소(IP)로 옴 = 브라우저의 경고를 넘기고 온 것. 비밀번호를 받지 않고, 패스키도 여기서는 안 됨."""
            host = self.headers.get("Host", "").lower()
            return bool(srv.base) and f"https://{host}" not in (srv.base.lower(), srv.base.lower().removesuffix(":443"))

        def send_error(self, code, message=None, explain=None):
            """http.server 가 스스로 내는 오류(모르는 메서드, 깨진 요청 줄)도 같은 모양·같은 보안 머리글로."""
            self.close_connection = True
            # 요청 줄이 깨지면 http.server 는 request_version 을 HTTP/0.9 로 둡니다. 3.10~3.11 은 그때 머리글을 아예
            # 보내지 않아 보안 머리글이 빠짐 — 1.0 으로 답해 언제나 머리글이 가게 함
            if not str(getattr(self, "request_version", "")).startswith("HTTP/1"):
                self.request_version = "HTTP/1.0"
            self._error({501: "method", 414: "too_long"}.get(int(code), "bad_request"))

        def _cookie(self) -> str:
            jar = SimpleCookie()
            try:
                jar.load(self.headers.get("Cookie", ""))
            except CookieError:
                return ""
            return jar[COOKIE].value if COOKIE in jar else ""

        def _pass(self, method: str, body: str = "") -> None:
            if len(self.path) > MAX_TARGET:
                return self._error("too_long")
            if self._astray():
                self.close_connection = True
                return self._error("wrong_address")
            target = normalize_target(self.path)
            if target is None or (body and not json_depth_ok(body)):
                return self._error("bad_request")
            local = self.connection.getsockname()
            try:
                r = forward({"method": method, "target": target, "ip": self.client_address[0],
                             "port": int(self.client_address[1]), "local": f"{local[0]}:{local[1]}",
                             "cookie": normalize_cookie(self._cookie()), "body": body})
            except CoreDown:
                self.close_connection = True          # 본체가 다시 뜨면 새 열쇠를 쓰는 연결로 오게
                return self._error("core_down")
            return self._send(r["status"], r["body"], r["type"], cookie=r.get("cookie", ""),
                              location=r.get("location", ""), keep=r.get("keep") is True)

        def do_GET(self):  # noqa: N802
            return self._pass("GET")

        def do_HEAD(self):  # noqa: N802
            return self._pass("GET")

        def do_POST(self):  # noqa: N802
            """JSON + 같은 출처만(CSRF)."""
            ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            origin = self.headers.get("Origin", "")
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if n > MAX_BODY:
                    self.close_connection = True      # 본문을 읽지 않고 답함
                    return self._error("too_big")
                # 거절할 요청이라도 한도 안의 본문은 읽어 버림. 읽지 않은 채 닫으면 Windows 가 연결을 리셋해 답이 지워질 수 있음
                raw = self.rfile.read(n) if n > 0 else b""
                if n <= 0 or ctype != "application/json" or not origin or urlsplit(origin).netloc != self.headers.get("Host", ""):
                    self.close_connection = True      # 거절한 요청 뒤로는 이 연결을 더 쓰지 않음
                    raw = b""
                body = raw.decode("utf-8")
            except ValueError:                        # 숫자가 아닌 길이 · UTF-8 아님
                self.close_connection = True
                body = ""
            return self._pass("POST", body) if body else self._error("bad_request")

    srv = _Server((host, port), Handler)
    srv.tls = ssl_ctx
    if ssl_ctx is not None and re.fullmatch(r"[A-Za-z0-9.-]{1,253}", name):
        srv.base = f"https://{name.lower()}:{srv.server_address[1]}"
        ssl_ctx.sni_callback = srv.by_name
        if plain is not None and plain != port:
            try:
                srv.side = _Side(host, plain, srv.base)
            except OSError:
                pass
    return srv


def tls_context(crt: str, key: str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3       # 같은 tailnet 의 브라우저는 모두 1.3
    ctx.load_cert_chain(crt, key)
    return ctx


# ---------------------------------------------------------------------------
# 따로 돌 때: 본체가 link 폴더에 적어 둔 web.json 을 따라 열고, 바뀌면 다시 엽니다
# ---------------------------------------------------------------------------
def main(link: Path, *, wait: float = 5.0) -> None:
    cfg_path, srv, seen, ctx, stamp = link / "web.json", None, None, None, None
    crt, key = link / "server.crt", link / "server.key"

    def stamps() -> tuple[int, int]:
        return crt.stat().st_mtime_ns, key.stat().st_mtime_ns
    while True:
        try:
            try:
                raw = cfg_path.read_bytes()
            except FileNotFoundError:
                # 본체가 잠그며 열쇠를 바꿀 때 web.json 을 지움. 예전에는 읽기 실패로 넘겨 쓰던 포트를 그대로 열어 둠 —
                # 본체가 웹 작업을 끄지 못하면(권한·옛 설치) 잠긴 동안에도 문이 열려 있었음. 스스로 닫음.
                # (평소 publish 는 바꿔치기라 이 파일이 비는 순간이 없음)
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                    srv, seen, ctx = None, None, None
                raise
            if raw != seen:
                cfg = json.loads(raw)
                stamp = stamps() if cfg["https"] else None
                ctx = tls_context(str(crt), str(key)) if cfg["https"] else None
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                    srv = None
                srv = make_http(cfg["host"], cfg["port"], ChannelClient(cfg["core_port"], bytes.fromhex(cfg["key"])), ctx,
                                str(cfg.get("name", "")), PLAIN_PORT)
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                seen = raw
            elif ctx is not None and (now := stamps()) != stamp:      # 본체가 인증서를 갱신함. 새 연결부터 새것
                ctx.load_cert_chain(str(crt), str(key))
                stamp = now
        except (OSError, ValueError, KeyError):        # 본체가 아직 안 떴거나 태일넷 IP 가 아직 없음 — 다시
            pass
        time.sleep(wait)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
