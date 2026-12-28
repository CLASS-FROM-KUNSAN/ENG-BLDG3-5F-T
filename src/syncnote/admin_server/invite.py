"""서버 PC 에서 하는 일: 패스키 등록 번호 내주기와 지우기(scripts\\admin_passkey.bat). 만들기는 접속한 기기의 브라우저에서."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from . import enroll, passkey
from .alarm import SETUP_HINT, Alarm
from .audit import Audit
from .control import Control
from .local import Tries, person_here


@dataclass
class Inviter:
    alarm: Alarm
    control: Control
    tries: Tries
    audit: Audit
    pk: passkey.Passkeys
    ask: Callable[[str], str] = input
    say: Callable[[str], None] = print
    tty: Callable[[], bool] = person_here
    sleep: Callable[[float], None] = time.sleep

    def run(self, *, remove: bool = False) -> int:
        say = self.say
        if not self.tty():
            say("사람이 서버 PC 의 창에서 직접 실행해야 합니다: scripts\\admin_passkey.bat")
            return 1
        if self.control.active() is not None:
            say("관리 서버가 잠겨 있습니다. 먼저 scripts\\admin_unlock.bat 으로 푸세요.")
            return 1
        if not self.alarm.configured():
            say("인증 앱을 먼저 등록해야 합니다. " + SETUP_HINT)
            return 1
        have = self.pk.active()
        say("등록된 패스키: " + (", ".join(f"{k['name']}({time.strftime('%Y-%m-%d', time.localtime(k['at']))})" for k in have) or "없음"))
        if self.alarm.on and not remove:
            say("경보 중에는 새로 등록하지 않습니다. 먼저 scripts\\admin_unlock.bat 에서 경보를 끄세요.")
            return 1
        if not enroll._code(self.alarm, self.tries, "인증 앱의 6자리 코드(그만두려면 Enter): ", ask=self.ask, say=say):
            return 1
        if remove:
            self.pk.path.unlink(missing_ok=True)
            self.pk.path.with_name("passkey_invite.json").unlink(missing_ok=True)
            self.audit.add("패스키", detail="모두 지움 · 서버 PC")
            say("패스키를 모두 지웠습니다. 경보 해제와 기기 차단은 다시 인증 앱 코드로 됩니다. 폰에 남은 패스키는 폰의 암호 설정에서 지우세요.")
            return 0
        code = passkey.new_invite(self.pk.path, self.pk.now())
        say(f"\n등록 번호: {code}\n\n패스키를 만들 기기에서 관리 서버에 접속해 홈의 '패스키 등록' 을 누르고 이 번호를 넣으세요. "
            f"{passkey.INVITE_SEC // 60}분 안에 한 번 쓸 수 있습니다. 번호를 다른 사람에게 알려 주지 마세요.\n기다리는 중… (그만두려면 Ctrl+C)")
        end, before = self.pk.now() + passkey.INVITE_SEC, {k["id"] for k in have}
        try:
            while self.pk.now() < end:
                new = next((k for k in self.pk.active() if k["id"] not in before), None)
                if new is not None:
                    say(f"등록됐습니다: {new['name']}. 직접 한 것이 아니면 지금 scripts\\admin_passkey.bat --remove 를 실행하세요.")
                    return 0
                self.sleep(2)
        finally:
            self.pk.path.with_name("passkey_invite.json").unlink(missing_ok=True)      # 창을 닫으면 번호도 끝
        say("시간이 지나 번호가 끝났습니다. 다시 실행하세요.")
        return 1
