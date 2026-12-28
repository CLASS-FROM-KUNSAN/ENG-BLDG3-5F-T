"""서버 PC 에서 하는 일: 강한 승인(strong.py)에 쓸 메일과 이 PC 의 인증서 등록(scripts\\admin_cert.bat).

인증 앱 코드를 먼저 확인합니다. 메일은 실제로 보내 코드를 받아 본 뒤에만, 인증서는 파일을 쓴 뒤에만 저장합니다.
"""

from __future__ import annotations

import getpass
import json
import re
import secrets as _rand
import socket
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import enroll, stepup, strong
from .alarm import SETUP_HINT, Alarm
from .audit import Audit
from .control import Control
from .local import Tries, bare, norm_code, norm_password, person_here

HOSTS = {"gmail.com": "smtp.gmail.com", "naver.com": "smtp.naver.com", "daum.net": "smtp.daum.net",
         "hanmail.net": "smtp.daum.net", "kakao.com": "smtp.kakao.com"}
_ADDR = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
_HOST = re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
MIN_PASS = 12


def save_password(value: str) -> None:
    from .. import secrets
    if value:
        secrets.put("admin_mail", value)
    else:
        secrets.remove("admin_mail")


@dataclass
class Issuer:
    alarm: Alarm
    control: Control
    tries: Tries
    audit: Audit
    st: strong.Strong
    folder: Callable[[], Path] = lambda: Path.home() / "Downloads"
    ask: Callable[[str], str] = input
    hidden: Callable[[str], str] = getpass.getpass
    say: Callable[[str], None] = print
    save: Callable[[str], None] = save_password
    tty: Callable[[], bool] = person_here

    def run(self, *, remove: bool = False) -> int:
        say = self.say
        if not self.tty():
            say("사람이 서버 PC 의 창에서 직접 실행해야 합니다: scripts\\admin_cert.bat")
            return 1
        if self.shut():
            return 1
        if remove:
            if self.st.path.with_name(stepup.path_of(Path()).name).exists():
                say("로그인 추가 확인이 이 메일을 쓰고 있어, 지우면 처음 보는 기기가 들어올 수 없게 됩니다.\n"
                    "먼저 scripts\\admin_login.bat --remove 로 끈 뒤 다시 실행하세요.")
                return 1
            self.save("")
            self.st.path.unlink(missing_ok=True)
            self.audit.add("PC 인증서", detail="지움 · 서버 PC")
            say("인증서와 메일을 지웠습니다. 서버 PC 전용 설정은 이제 웹에서 바꿀 수 없습니다.")
            return 0
        if not self.alarm.configured():
            say("인증 앱을 먼저 등록해야 합니다. " + SETUP_HINT)
            return 1
        old = self.st.box()
        say("서버 PC 전용 설정을 웹에서 바꿀 때 쓸 메일과 이 PC 의 인증서를 등록합니다.")
        say("웹에서는 메일 토큰 · 인증서 · 인증 앱 코드가 모두 있어야 바꿀 수 있습니다." + (
            " 새로 발급하면 예전 인증서 파일은 못 쓰게 됩니다." if old else ""))
        if not enroll._code(self.alarm, self.tries, "인증 앱의 6자리 코드(그만두려면 Enter): ", ask=self.ask, say=say):
            return 1
        box, pw = self._mailbox(old)
        if box is None:
            return 1
        phrase = "" if self.st.passkey() else self._phrase()
        if not phrase and not self.st.passkey():
            return 1
        self.finish(box, pw, phrase)
        return 0

    def shut(self) -> bool:
        """잠겼거나 경보 중이면 알리고 True. 그동안에는 등록도 끄기도 하지 않음."""
        if self.control.active() is None and not self.alarm.on:
            return False
        self.say("관리 서버가 잠겨 있거나 경보 중입니다. 먼저 scripts\\admin_unlock.bat 으로 푸세요.")
        return True

    def finish(self, box: dict, pw: str, phrase: str, *, keep: str = "") -> None:
        """메일과 인증서를 저장. phrase 가 있으면 새로 발급하고, 없으면 keep(지금 인증서)을 그대로 둠."""
        say = self.say
        if not phrase:
            self.save(pw)
            self.st.save_box(box, cert=keep)
            self.audit.add("PC 인증서", detail=("메일 등록 · 인증서는 그대로" if keep else "메일 등록 · 패스키 사용") + " · 서버 PC")
            say("\n메일을 등록했습니다. " + ("인증서는 지금 것을 그대로 씁니다." if keep else "패스키가 있으므로 인증서 파일은 만들지 않았습니다."))
            return
        pc = socket.gethostname()
        pem, content = strong.make_cert(pc, phrase)
        path = self._write(pc, content)
        self.save(pw)
        self.st.save_box(box, cert=pem)
        self.audit.add("PC 인증서", detail=f"발급 · {content['id']} · 서버 PC")
        say(f"\n인증서 파일: {path}\n  1. 이 파일을 쓸 폰이나 노트북으로 옮기세요. Tailscale 의 파일 보내기가 가장 안전합니다. 메일로는 보내지 마세요.\n"
            "  2. 옮긴 뒤 이 PC 의 파일은 지우세요.\n"
            f"  3. {strong.DAYS}일 뒤 만료됩니다. 파일이나 비밀번호를 잃어버리면 scripts\\admin_cert.bat 으로 새로 발급하세요.")

    def _mailbox(self, old: dict | None) -> tuple[dict | None, str]:
        say, now = self.say, strong.mail_password() if self.st.password is strong.mail_password else self.st.password()
        if old and now and enroll.yes(self.ask, f"메일은 {old['to']} 을(를) 그대로 쓸까요?"):
            box, pw = {k: old[k] for k in ("to", "from", "host", "port")}, now
        else:
            say("\n토큰을 보낼 메일 계정입니다. 본래 비밀번호가 아니라 메일 서비스에서 만든 '앱 비밀번호' 를 넣으세요.")
            say("Gmail 은 2단계 인증을 켠 뒤 https://myaccount.google.com/apppasswords 에서 만듭니다. "
                "네이버·다음은 메일 설정에서 SMTP 사용도 켜야 합니다.")
            addr = bare(self.ask("보내는 메일 주소: "))
            if not _ADDR.fullmatch(addr):
                say("메일 주소가 아닙니다.")
                return None, ""
            host = HOSTS.get(addr.rpartition("@")[2].lower()) or bare(self.ask("이 메일의 SMTP 서버(예: smtp.example.com, 465 포트): "))
            if not _HOST.fullmatch(host):
                say("SMTP 서버 이름이 아닙니다.")
                return None, ""
            pw = norm_password(self.hidden("앱 비밀번호(보이지 않음): "))
            pw = pw.replace(" ", "") if host == "smtp.gmail.com" else pw       # Google 은 네 글자씩 띄워 보여 줌
            to = bare(self.ask(f"받는 주소(그대로 {addr} 이면 Enter): ")) or addr
            if not pw or not _ADDR.fullmatch(to):
                say("앱 비밀번호나 받는 주소가 올바르지 않습니다.")
                return None, ""
            box = {"to": to, "from": addr, "host": host, "port": 465}
        code = f"{_rand.randbelow(10 ** 6):06d}"
        try:
            self.st.send(box, pw, "[sync-note] 메일 등록 확인", f"서버 PC 창에 이 코드를 넣으세요: {code}\n")
        except strong.MailError as exc:
            say(f"메일을 보내지 못했습니다. {exc}")
            return None, ""
        for left in (2, 1, 0):
            if norm_code(self.ask(f"{box['to']} 로 보낸 6자리 코드: ")) == code:
                return box, pw
            say("코드가 맞지 않습니다." + (f" {left}번 더 할 수 있습니다." if left else " 등록하지 않았습니다."))
        return None, ""

    def _phrase(self) -> str:
        self.say(f"\n인증서 파일을 잠글 비밀번호를 정하세요({MIN_PASS}자 이상). 저장하지 않으니 잊으면 새로 발급해야 합니다.")
        for _ in range(3):
            a = norm_password(self.hidden("인증서 비밀번호: "))
            if len(a) < MIN_PASS:
                self.say(f"{MIN_PASS}자 이상이어야 합니다.")
            elif norm_password(self.hidden("한 번 더: ")) != a:
                self.say("두 번 넣은 값이 다릅니다.")
            else:
                return a
        return ""

    def _write(self, pc: str, content: dict) -> Path:
        d = self.folder()
        d.mkdir(parents=True, exist_ok=True)
        name = re.sub(r"[^A-Za-z0-9-]", "-", pc)
        path = d / f"sync-note-{name}-{content['id'][:6]}.cert.json"
        path.write_text(json.dumps(content, indent=1), encoding="utf-8")
        return path
