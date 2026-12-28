"""서버 PC 에서 하는 일: 로그인 추가 확인(stepup.py) 등록(scripts\\admin_login.bat).

인증 앱 확인 → 소유자의 비공개 메일 → 메일과 PC 인증서(admin_cert.bat 과 같은 코드) → GitHub 권고 시험. 모두 실제로 되는 것을 본 뒤에만 저장합니다
(안 되는 채로 켜면 처음 보는 기기에서 아무도 못 들어옴).
"""

from __future__ import annotations

import json
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import enroll, stepup
from .issue import _ADDR, Issuer
from .local import bare
from .report import ReportCode, ReportError


def exposed(addr: str, owner: str, approval: ReportCode) -> str:
    """이 주소가 이미 공개돼 있으면 까닭. 커밋에 적힌 주소는 GitHub 에서 비공개로 해도 누구나 볼 수 있음."""
    from .. import updater
    a = stepup.norm_mail(addr)
    if a.endswith("@users.noreply.github.com"):
        return "GitHub 이 만들어 준 noreply 주소는 계정 이름과 번호로 누구나 알아낼 수 있습니다."
    repo = updater.repo_root()
    try:
        got = updater.git(repo, "log", "--all", "--format=%ae%n%ce")
        if a in {x.strip().casefold() for x in got.stdout.splitlines()}:
            return "이 주소는 저장소의 커밋 기록에 적혀 있어, GitHub 에서 비공개로 해도 누구나 볼 수 있습니다."
    except Exception:  # noqa: BLE001 — git 이 없으면 이 검사만 건너뜀
        pass
    try:
        t = approval._make()
        if t is not None and stepup.norm_mail(str((t.get_json(f"/users/{owner}") or {}).get("email") or "")) == a:
            return "이 주소는 GitHub 프로필에 공개돼 있습니다."
    except Exception:  # noqa: BLE001
        pass
    return ""


def on_account(addr: str, approval: ReportCode) -> bool | None:
    """GitHub 계정에 등록된 주소인지. 토큰에 메일 읽기 권한이 없으면 None."""
    try:
        t = approval._make()
        rows = t.get_json("/user/emails") if t is not None else None
        return stepup.norm_mail(addr) in {stepup.norm_mail(str(r["email"])) for r in rows if r.get("verified")} if isinstance(rows, list) else None
    except Exception:  # noqa: BLE001
        return None


@dataclass
class Setup:
    issuer: Issuer                                       # 메일 등록과 묻는 방법을 같이 씀
    approval: ReportCode
    path: Path
    exposed: Callable[[str, str, ReportCode], str] = exposed
    on_account: Callable[[str, ReportCode], bool | None] = on_account

    def run(self, *, remove: bool = False) -> int:
        i = self.issuer
        say, ask, owner = i.say, i.ask, self.approval.owner
        if not i.tty():
            say("사람이 서버 PC 의 창에서 직접 실행해야 합니다: scripts\\admin_login.bat")
            return 1
        if i.shut():                                     # 경보 중에 끄면 추가 확인이 가장 필요한 때에 사라짐
            return 1
        if not i.alarm.configured():
            say("인증 앱을 먼저 등록해야 합니다. " + enroll.SETUP_HINT)
            return 1
        if not remove and not self.approval.configured():
            say('config.toml 의 [admin_server] repo 를 "소유자/저장소" 로 먼저 적으세요.')
            return 1
        say("로그인 추가 확인: " + ("등록됨" if self.path.exists() else "등록 안 됨"))
        if not enroll._code(i.alarm, i.tries, "인증 앱의 6자리 코드(그만두려면 Enter): ", ask=ask, say=say):
            return 1
        if remove:
            self.path.unlink(missing_ok=True)
            i.audit.add("로그인 추가 확인", detail="끔 · 서버 PC")
            say("껐습니다. 처음 보는 기기도 학번과 PC 계정만으로 들어올 수 있습니다.")
            return 0
        say(f"\n1/3. GitHub 계정 {owner} 의 메일 가운데 **공개되지 않은 것**을 넣으세요(GitHub Settings → Emails). 서버에는 해시만 남깁니다.")
        addr = bare(ask("메일 주소: "))
        if not _ADDR.fullmatch(addr):
            say("메일 주소가 아닙니다.")
            return 1
        why = self.exposed(addr, owner, self.approval)
        if why:
            say(why + "\n다른 주소를 쓰세요. 없으면 GitHub Settings → Emails 에서 커밋에 쓴 적 없는 주소를 하나 더하고, "
                "'Keep my email addresses private' 를 켠 뒤 다시 실행하세요.")
            return 1
        mine = self.on_account(addr, self.approval)
        if mine is False:
            say(f"GitHub 계정에 확인된 주소가 아닙니다. {owner} 계정의 Emails 화면에 있는 주소를 넣으세요.")
            return 1
        if mine is None:
            say("(서버 토큰에 메일을 읽을 권한이 없어 GitHub 계정의 주소인지는 확인하지 못했습니다. 넣은 값을 그대로 씁니다)")
        say("\n2/3. 토큰을 보낼 메일과 이 PC 의 인증서")
        box, pw = i._mailbox(i.st.box())
        if box is None:
            return 1
        keep, phrase = i.st.cert_now(), ""
        if not i.st.passkey() and not (keep and enroll.yes(ask, "이 PC 의 인증서가 이미 있습니다. 그대로 쓸까요?")):
            phrase = i._phrase()
            if not phrase:
                return 1
        say("\n3/3. GitHub 비공개 보안 권고")
        try:
            got = self.approval.send("setup", what="로그인 추가 확인 등록", device=socket.gethostname(), ip="서버 PC", token=True)
        except ReportError as exc:
            say(f"올리지 못했습니다. {exc}")
            return 1
        say(f"토큰을 올렸습니다: {got['url']}")
        for left in (2, 1, 0):
            if self.approval.check("setup", re.sub(r"\s", "", ask("권고에 적힌 토큰 전체: "))):
                break
            say("토큰이 맞지 않습니다." + (f" {left}번 더 할 수 있습니다." if left else " 등록하지 않았습니다."))
        else:
            return 1
        i.finish(box, pw, phrase, keep=keep)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".new")
        tmp.write_text(json.dumps(stepup.make_record(owner, addr, i.st.now())), encoding="utf-8")
        tmp.replace(self.path)
        i.audit.add("로그인 추가 확인", detail="켬 · 서버 PC")
        f = stepup.pc_facts()
        say("\n켰습니다. 처음 보는 기기, 비정상 접속, 경보 때 네 가지를 더 묻습니다. 관리 서버를 다시 켜지 않아도 바로 적용됩니다.\n"
            f"'서버 PC 정보' 에는 이렇게 넣으면 됩니다: {f['name']} / {f['os']} / {' 또는 '.join(sorted(f['versions']))}\n"
            "Windows 가 업데이트되면 버전이 바뀝니다. 미리 패스키를 등록해 두면 이 확인을 건너뜁니다(scripts\\admin_passkey.bat).")
        return 0
