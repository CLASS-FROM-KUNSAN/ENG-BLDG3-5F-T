"""서버 PC 에서 하는 활동 기록 점검과 새 사슬 시작(python -m syncnote admin-audit, scripts\\admin_audit.bat).

점검은 아무것도 고치지 않습니다. 새 사슬은 어긋났을 때만, 사람이 인증 앱 코드를 넣어야 시작하고, 어긋난 기록은 지우지
않고 보관 폴더로 옮깁니다. GitHub 앵커도 예전 것 위에 이어 붙여 바꾼 자리가 밖에 남습니다.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path

from . import seal
from .alarm import SETUP_HINT, Alarm, path_of, stored_secret
from .anchor import Anchors, Keeper, Unreachable
from .audit import Audit
from .control import Control
from .unlock import Tries, norm_code


def _when(t: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(t))


def _alarm_of(state: Path, mine: bool, **kw) -> Alarm:
    from ..stream.gate import StreamAlarm
    return Alarm(path_of(state), **kw) if mine else StreamAlarm(state, **kw)


def alarm_steps(state: Path | None, alarm: Alarm, *, mine: bool = True, menu: bool = False, used: bool = False) -> list[str]:
    """경보가 울리는 중이면 이유와 끄는 순서. 아니면 빈 목록. state 가 None 이면 잠금은 안 봄. menu: admin_unlock.bat 안에서 봄 · used: 방금 코드를 하나 썼음."""
    from .manage import ITEMS                                # manage 가 이 파일을 불러와 여기서 늦게

    a, name = alarm.public(), "관리 서버" if mine else "중계"
    if not a["on"]:
        return []
    out = [f"\n{name} 경보가 울리는 중입니다({_when(a['at'])} 부터). 이유: {a['why']}"]
    if mine and Control(state).active() is not None:
        return [*out, "관리 서버가 잠겨 있어 경보만 따로 끌 수 없습니다. scripts\\admin_unlock.bat 으로 잠금을 풀면 경보도 같이 꺼집니다."]
    if not a["totp"]:
        return [*out, "경보는 인증 앱 코드로만 끌 수 있습니다. " + SETUP_HINT + " 등록이 끝나면 다시 이 순서대로 하세요."]
    at = {item: n for n, item in enumerate(ITEMS, 1 if mine else 1 + len(ITEMS))}
    steps = ([] if menu else ["scripts\\admin_unlock.bat 을 실행합니다(관리 서버를 켜는 Windows 계정으로)."]) + [
        f"[{name}] 의 {at['접속']}번(접속)과 {at['활동 기록']}번(활동 기록)에서 모르는 기기가 없는지 봅니다. "
        f"있으면 경보를 끄지 말고 {at['허용 기기']}번(허용 기기)에서 차단하세요.",
        f"{at['경보']}번(경보)을 고르고, '해제할까요?' 에 Y 를 넣습니다.",
        "인증 앱의 6자리 코드를 넣습니다." + (" 방금 쓴 코드는 안 됩니다. 앱의 숫자가 바뀐 뒤(최대 30초) 넣으세요." if used else ""),
        f"'되돌렸습니다: [{name}] 경보 해제' 가 나오면 끝입니다."]
    return [*out, "저절로 꺼지지 않습니다. 울리는 동안에는 들어올 때마다 인증 앱 코드가 더 필요합니다.",
            "끄는 순서" + ("(이 화면의 첫 목록에서):" if menu else ":"), *(f"  {n}. {t}" for n, t in enumerate(steps, 1)),
            "  다른 기기에서 하려면: " + ("관리 화면에 들어가 '경보 중입니다' 안내의 [경보 해제]" if mine
                                  else "중계 페이지에 들어가 '경보 중입니다' 안내의 [경보 끄기]")]


def run(state: Path, owner: str, repo: str, *, new_chain: bool = False, offline: bool = False,
        anchors: Anchors | None = None, ask: Callable[[str], str] = input, say: Callable[[str], None] = print,
        secret: Callable[[], str] = stored_secret, tty: Callable[[], bool] | None = None,
        now: Callable[[], float] = time.time, server: str = "admin_server", menu: bool = False) -> int:
    """server="stream" 이면 중계의 기록. 중계는 GitHub 앵커가 없어 이 PC 안의 사슬만 봄."""
    d, mine = Path(state) / server, server == "admin_server"
    audit = Audit(d / "audit.jsonl", now=now)
    anchors = anchors or (Anchors(owner, repo) if mine else Anchors("", ""))
    keeper = Keeper(audit, anchors, now=now)
    try:
        r, note = keeper.check(remote=mine and not offline, write=False)
    except (seal.Busy, OSError) as exc:
        say(f"점검하지 못했습니다: {exc}. 잠시 뒤 다시 하세요.")
        return 2
    alarm = _alarm_of(state, mine, secret=secret, now=now)

    def tell_alarm(used: bool = False) -> None:
        for line in alarm_steps(state, alarm, mine=mine, menu=menu, used=used):
            say(line)
    if not r.count and r.ok:
        say(r.notes[0] if r.notes else "아직 활동 기록이 없습니다.")
        tell_alarm()
        return 0
    say(f"기록 {r.count}개 · 마지막 {r.seq}번 · 지문 {r.digest[:16] or '-'}")
    if note:
        say(note)
    for n in r.notes:
        say(f"참고: {n}")
    for o in r.open[-10:]:
        say(f"결과가 없는 승인 작업: {o['seq']}번 {_when(o['at'])} {o['detail']}")
    if r.ok:
        say("사슬이 이어져 있습니다." + ("" if keeper._last else " GitHub 와 맞춰 보지 않아, 통째로 다시 만든 것인지는 알 수 없습니다."))
        if new_chain:
            say("어긋난 것이 없어 새 사슬을 시작하지 않았습니다.")
        tell_alarm()
        return 0
    say("\n기록이 바뀌었거나 빠졌습니다.")
    for line in r.lines():
        say(f"  - {line}")
    if not new_chain:
        say("\n누가 이 PC 를 만졌는지 먼저 확인하세요(docs/ADMIN_COMPROMISE.md 4.4). 살펴본 뒤 새로 시작하려면: "
            + ("scripts\\admin_audit.bat --new-chain" if mine else "scripts\\admin_unlock.bat 의 중계 활동 기록"))
        if alarm.on:
            say("경보도 울리는 중입니다. 기록을 새로 시작한 다음에 끄세요. 먼저 끄면 서버를 다시 켤 때 또 울립니다."
                if mine else "경보도 울리는 중입니다. 끄는 순서는 새로 시작한 뒤에 나옵니다.")
        return 1
    rc = _new_chain(state, keeper, r, anchors, offline, ask, say, alarm, tty, now)
    if rc == 0:
        if alarm.on:
            tell_alarm(used=True)
        else:
            say("울리는 경보는 없습니다. 더 할 일이 없습니다.")
        if mine:
            say("관리 화면의 '기록이 바뀌었거나 빠졌습니다' 는 켜져 있는 서버가 다시 점검하면 사라집니다(최대 15분).")
    return rc


def _new_chain(state, keeper: Keeper, r: seal.Report, anchors: Anchors, offline, ask, say, alarm: Alarm, tty, now) -> int:
    if not (tty or (lambda: sys.stdin is not None and sys.stdin.isatty()))():
        say("사람이 서버 PC 의 창에서 직접 실행해야 합니다.")
        return 1
    tries = Tries(Path(state) / "admin_server" / "unlock_tries.json", now)
    if not alarm.configured():
        say(f"새 사슬은 인증 앱 코드로만 시작할 수 있습니다. {SETUP_HINT}")
        return 1
    if tries.wait():
        say(f"여러 번 틀려 막혀 있습니다. {tries.wait() // 60 + 1}분 뒤에 다시 하세요.")
        return 1
    if offline or anchors.configured():                      # 밖에 남기지 못할 때는 시작하지 않음
        try:
            anchors.latest()
        except Unreachable as exc:
            say(f"GitHub 에 닿지 않아 시작하지 않았습니다(바꾼 자리를 밖에 남겨야 함): {exc}")
            return 1
    say("\n지금 기록을 보관 폴더로 옮기고 새 사슬을 시작합니다. 지우지는 않습니다.")
    if not alarm.verify(norm_code(ask("인증 앱 6자리 코드: "))):
        tries.miss()
        say("코드가 맞지 않습니다. 기록은 그대로입니다.")
        return 1
    tries.reset()
    try:
        to = keeper.audit.chain.reset(r.lines()[0])
        r2, note = keeper.check(remote=anchors.configured(), fresh=True)
    except (seal.Busy, OSError) as exc:
        say(f"끝내지 못했습니다: {exc}. 다시 점검하세요.")
        return 2
    say(f"예전 기록을 옮겼습니다: {to}")
    if note:
        say(note)
    if not r2.ok:
        say("새 사슬도 어긋나 있습니다. 다른 프로그램이 기록 파일을 고치고 있는지 확인하세요.")
        return 1
    say("새 사슬을 시작했습니다.")
    return 0
