"""잠김 안내판 — 관리 서버가 잠겨 내려간 동안 같은 주소에 '잠겼다' 는 글 한 장만 띄우는 독립 프로그램.

이 파일 하나로만 돕니다. syncnote 의 다른 코드도, 설정도, 비밀도 읽지 않습니다(python -I notice.py …).
받은 요청은 **해석하지 않습니다**. 주소·방법·쿠키·본문이 무엇이든 미리 만들어 둔 같은 글을 보내고 끊습니다.
그래서 이 화면에서는 아무것도 할 수 없고, 요청으로 이 프로그램을 움직일 수도 없습니다.
글에는 단추·링크·입력 칸·스크립트가 없고, 자세한 사유나 기기 이름도 적지 않습니다(누구나 볼 수 있으므로).

잠금 파일(--until)이 없어지면 스스로 끝나 포트를 돌려줍니다. 포트가 아직 안 비었으면 빌 때까지 기다립니다.
"""

import argparse
import base64
import hashlib
import socket
import ssl
import sys
import threading
import time
from pathlib import Path

MARK = b"X-Sync-Note: notice"
WAIT, HEAD_MAX, DRAIN_MAX, MAX_CONN, REFRESH = 5.0, 16 * 1024, 64 * 1024, 32, 20
WHY = {"person": "사람이 긴급 잠금을 눌렀습니다.", "auto": "침입으로 보이는 일을 알아채 스스로 잠갔습니다.", "unknown": "잠금 기록을 읽을 수 없어 안전하게 닫아 두었습니다."}

CSS = """:root{color-scheme:light dark;--bg:#faf6ee;--card:#fffdf8;--ink:#2b2620;--sub:#655c50;--line:#d9cfbf;--bad:#9c2f22}
@media (prefers-color-scheme:dark){:root{--bg:#181816;--card:#22221f;--ink:#f3efe6;--sub:#b5ada0;--line:#3b3a35;--bad:#f0a093}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px 16px;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,-apple-system,"Segoe UI","Malgun Gothic",sans-serif;word-break:keep-all;overflow-wrap:anywhere}
main{width:100%;max-width:520px;padding:24px;background:var(--card);border:1px solid var(--line);border-radius:14px}
h1{margin:0 0 4px;font-size:1.5rem;line-height:1.3;color:var(--bad)}
h2{margin:20px 0 4px;font-size:1rem}
p{margin:0 0 8px}
.sub{color:var(--sub)}
code{font:0.95em ui-monospace,Consolas,monospace}"""


def page(why, since):
    at = time.strftime("%Y년 %m월 %d일 %H시 %M분", time.localtime(since)) if since > 0 else ""
    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>관리 서버 잠김</title><style>{CSS}</style></head>
<body><main>
<h1>관리 서버가 잠겨 있습니다</h1>
<p class="sub">{at + "부터" if at else "언제부터인지 알 수 없습니다"}</p>
<p>{WHY[why]} 모든 접속을 끊고 관리 서버를 내렸습니다.</p>
<h2>녹화</h2>
<p>녹화는 관리 서버와 따로 돌아 이 잠금으로 멈추지 않습니다.</p>
<h2>푸는 방법</h2>
<p>서버 PC에서 직접 <code>scripts\\admin_unlock.bat</code>을 실행해야 합니다. 직접 잠근 것이 아니면 풀기 전에 <code>scripts\\admin_audit.bat</code>으로 활동 기록부터 보세요.</p>
<p class="sub">이 화면은 안내만 합니다. 여기서는 아무것도 할 수 없고, 비밀번호나 코드를 묻지 않습니다. 서버 PC에서 잠금을 풀면 저절로 접속 화면으로 바뀝니다. 직접 풀지 않았는데 접속 화면이 나오면 아무것도 입력하지 마세요.</p>
</main></body></html>
""".encode()


def answer(why="unknown", since=0):
    """보낼 것 전체. 한 번 만들고 다시는 안 바뀜."""
    body = page(why, since)
    style = base64.b64encode(hashlib.sha256(CSS.encode()).digest()).decode()
    # sandbox 의 allow-scripts 는 저절로 새로 고침에 필요함. 스크립트는 default-src 'none' 이 막음
    csp = f"default-src 'none'; style-src 'sha256-{style}'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'; sandbox allow-scripts"
    return b"\r\n".join([
        b"HTTP/1.1 503 Service Unavailable", MARK, b"Content-Type: text/html; charset=utf-8", b"Content-Length: %d" % len(body),
        b"Refresh: %d" % REFRESH, b"Retry-After: %d" % REFRESH, b"Cache-Control: no-store", b"Content-Security-Policy: " + csp.encode(),
        b"X-Content-Type-Options: nosniff", b"X-Frame-Options: DENY", b"Referrer-Policy: no-referrer",
        b"Cross-Origin-Opener-Policy: same-origin", b"Connection: close", b"", b""]) + body


def serve(conn, reply, ctx):
    """한 연결: 머리글이 끝날 때까지 읽어 버리고, 같은 답을 보내고 끊음. 읽은 것은 어디에도 쓰지 않음."""
    end = time.monotonic() + WAIT
    try:
        conn.settimeout(WAIT)
        if ctx is not None and conn.recv(1, socket.MSG_PEEK) == b"\x16":      # 같은 포트로 https 와 http 를 다 받음
            conn = ctx.wrap_socket(conn, server_side=True)
        tail, seen = b"", 0
        while b"\r\n\r\n" not in tail and seen < HEAD_MAX and time.monotonic() < end:
            got = conn.recv(2048)
            if not got:
                return
            tail, seen = tail[-3:] + got, seen + len(got)
        conn.sendall(reply)
        conn.shutdown(socket.SHUT_WR)
        seen = 0
        while seen < DRAIN_MAX and time.monotonic() < end:                    # 남은 본문을 버림(그냥 끊으면 답이 안 닿을 수 있음)
            got = conn.recv(8192)
            if not got:
                break
            seen += len(got)
    except (OSError, ValueError):
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass


def listen(host, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # Windows 의 REUSEADDR 는 남이 쓰는 포트에 겹쳐 앉게 하므로 반대로 혼자 쓰기를 켬
        s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
        s.bind((host, port))
        s.listen(64)
        s.settimeout(0.5)
        return s
    except OSError:
        s.close()
        return None


def run(host, port, until, *, why="unknown", since=0, crt="", key="", sleep=time.sleep):
    reply, ctx, room = answer(why, since), None, threading.BoundedSemaphore(MAX_CONN)
    if crt and key:
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(crt, key)
        except (OSError, ValueError):
            ctx = None                                       # 인증서가 없어도 http 로는 알림
    srv = None
    while Path(until).exists():
        if srv is None:
            srv = listen(host, port)
            if srv is None:
                sleep(1.0)
                continue
        try:
            conn, _ = srv.accept()
        except TimeoutError:
            continue
        except OSError:                                      # 망이 바뀜 → 다시 앉아 봄
            srv.close()
            srv = None
            continue
        if not room.acquire(blocking=False):                 # 한꺼번에 몰리면 새 연결을 끊음
            conn.close()
            continue

        def work(c=conn):
            try:
                serve(c, reply, ctx)
            finally:
                room.release()
        threading.Thread(target=work, daemon=True).start()
    if srv is not None:
        srv.close()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="관리 서버 잠김 안내판")
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--until", required=True, help="이 파일이 없어지면 끝냄")
    ap.add_argument("--why", choices=sorted(WHY), default="unknown")
    ap.add_argument("--since", type=int, default=0)
    ap.add_argument("--crt", default="")
    ap.add_argument("--key", default="")
    a = ap.parse_args(argv)
    return run(a.host, a.port, a.until, why=a.why, since=a.since, crt=a.crt, key=a.key)


if __name__ == "__main__":
    sys.exit(main())
