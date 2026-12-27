"""관리 서버의 HTTPS 인증서 — `tailscale cert` 로 받아 server.crt · server.key 로 둠.

90일짜리이고 갱신은 이쪽 몫입니다. 30일 안에 끝나거나 PC 이름이 바뀌었으면 새로 받습니다. 새로 받지 못해도 지금 것이
아직 맞으면 그대로 씁니다. 임시 파일로 받아 짝이 맞는지 본 뒤에만 바꿔치기하므로, 받다가 실패해도 쓰던 것은 남습니다.
"""

from __future__ import annotations

import os
import re
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..logging_setup import get as get_logger
from . import web

log = get_logger("admin_server.cert")
RENEW_SEC = 30 * 86400                     # 이만큼 남으면 새로 받음
LAST_SEC = 3600                            # 이보다 적게 남은 것은 못 쓰는 것으로 봄
CHECK_SEC, RETRY_SEC = 12 * 3600, 3600     # 다시 보는 간격: 괜찮을 때 · 못 받았을 때
DNS_PAGE = "https://login.tailscale.com/admin/dns"


@dataclass(frozen=True)
class Got:
    ok: bool                               # HTTPS 로 열 수 있음
    why: str = ""                          # 새로 받지 못했으면 이유와 할 일
    renewed: bool = False


def left(crt: Path, dns_name: str, now: float) -> float:
    """이 이름으로 쓸 수 있는 남은 초. 없거나 읽을 수 없거나 다른 이름의 것이면 0."""
    try:
        info = ssl._ssl._test_decode_cert(str(crt))          # 표준 라이브러리에서 파일의 끝나는 날을 읽는 하나뿐인 길
        names = {v.lower() for k, v in info.get("subjectAltName", ()) if k == "DNS"}
        return ssl.cert_time_to_seconds(info["notAfter"]) - now if dns_name.lower() in names else 0
    except (OSError, ValueError, KeyError, AttributeError):
        return 0


def explain(text: str) -> str:
    """tailscale 의 말 → 이유와 할 일."""
    low = text.lower()
    if "does not support getting tls" in low or "https" in low and "enable" in low:
        return f"Tailscale 에서 HTTPS 인증서가 꺼져 있습니다. {DNS_PAGE} 에서 MagicDNS 와 HTTPS Certificates 를 켜세요."
    if "access denied" in low or "permission" in low:
        return "이 Windows 계정으로는 인증서를 받을 수 없습니다. Tailscale 에 로그인한 계정으로 관리 서버를 켜세요."
    if "ratelimit" in low.replace(" ", "") or "too many certificates" in low:
        return "인증서를 너무 자주 받아 발급처가 잠시 막았습니다. 며칠 뒤 저절로 다시 받습니다."
    return "인증서를 받지 못했습니다: " + (re.sub(r"\s+", " ", text).strip()[:200] or "이유 없음")


def _ask(crt: Path, key: Path, dns_name: str) -> str:
    """받아 달라고 함. 못 받았으면 tailscale 이 한 말."""
    from ..stream import tailnet
    r = tailnet._run(tailnet.find_exe(), "cert", "--cert-file", str(crt), "--key-file", str(key), dns_name, timeout=120)
    return "" if r.returncode == 0 else (r.stderr or r.stdout or f"코드 {r.returncode}")


def ensure(dns_name: str, d: Path, *, ask: Callable[[Path, Path, str], str] = _ask,
           now: Callable[[], float] = time.time) -> Got:
    """쓸 수 있는 인증서를 d 에 둠. 예외 없음."""
    if not dns_name:
        return Got(False, f"이 PC 의 Tailscale 이름이 없습니다. {DNS_PAGE} 에서 MagicDNS 를 켜세요.")
    crt, key = d / "server.crt", d / "server.key"
    have = left(crt, dns_name, now())
    if have:
        try:
            web.tls_context(str(crt), str(key))
        except (OSError, ValueError):                        # 열쇠가 없거나 짝이 안 맞음
            have = 0
    if have > RENEW_SEC:
        return Got(True)
    new_crt, new_key = d / f"new-{os.getpid()}.crt", d / f"new-{os.getpid()}.key"
    try:
        d.mkdir(parents=True, exist_ok=True)
        why = ask(new_crt, new_key, dns_name)
        if why:
            why = explain(why)
        else:
            web.tls_context(str(new_crt), str(new_key))
            fresh = left(new_crt, dns_name, now())
            if fresh > max(have, LAST_SEC):
                new_key.replace(key)
                new_crt.replace(crt)
                log.info("HTTPS 인증서를 받았습니다(%d일 남음): %s", fresh // 86400, dns_name)
                return Got(True, renewed=True)
            why = "tailscale 이 아직 새 인증서를 주지 않았습니다."
    except Exception as exc:  # noqa: BLE001 — 인증서 때문에 서버가 안 뜨면 안 됨
        why = explain(str(exc))
    finally:
        for p in (new_crt, new_key):
            p.unlink(missing_ok=True)
    return Got(have > LAST_SEC, why + (f" 지금 인증서는 {int(have // 86400)}일 더 쓸 수 있습니다." if have > LAST_SEC else ""))
