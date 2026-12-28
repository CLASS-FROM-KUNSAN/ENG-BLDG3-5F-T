"""Alfred 뷰어 위에 뜨는 팝업(할인 광고·튜토리얼·안내 …)을 닫아 카메라가 보이게 합니다.

팝업은 계속 바뀌고 몇 개가 뜰지 모릅니다(2026-12-28 실측: 같은 세션이라도 열 때마다 다름, 하나를 닫으면 다음 것이
바로 뜸, 닫기 버튼이 없는 것도 있음). 그래서 '어떤 팝업인지' 알아보지 않고 **카메라가 맨 위에 보이는지**만 봅니다.

  지킬 것(target) : 가장 큰 canvas·video(카메라 화면)와 그 조상. 절대 숨기거나 누르지 않음
  가린 것         : 지킬 것 위에 있는 층 — 누르면 지킬 것이 아닌 것이 잡히는 곳(입력 가림), 또는 글·불투명 배경을 가진
                    큰 고정 층(눈으로 가림, pointer-events:none 이어도). 가장 바깥 층 하나로 묶음
  닫기 순서       : ① 그 층 안의 '닫기' 꼴 버튼을 실제 마우스로 ② Esc ③ 숨기기(display:none + 스크롤 잠금 풀기).
                    한 단계마다 다시 보고, 안 없어졌으면 다음 단계
  절대 안 누름     : 구매·구독·업그레이드·체험·허용·삭제·로그아웃 꼴, 밖으로 가는 링크, 폼 제출. 애매하면 누르지 않고 숨김
  같은 것이 또     : 60초 안에 3번 다시 뜨면 이후로는 바로 숨김. 10초 안에 안 풀리면 숨김
  주소가 바뀌면   : /webapp/viewer 밖(결제 화면 등)으로 가면 바로 돌아옴

숨기기는 이 브라우저 화면만 바꿉니다(서버 상태·계정은 그대로).
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..logging_setup import get as get_logger

log = get_logger("alfred.popups")

REPEAT_N, REPEAT_SEC = 3, 60.0          # 같은 것이 이만큼 다시 뜨면 이후로는 바로 숨김
STUCK_SEC = 10.0                        # 이만큼 안 풀리면 숨김
VIEWER_PATH = "/webapp/viewer"

# 화면 안에서 한 번에 돌리는 조사. 반환: {target, obstructions:[{sig, kind, text, rect, closer:{x,y,label}|null, hidden}]}
SCAN = r"""
(opts) => {
  const NEVER = new RegExp(opts.never, 'i'), CLOSE = new RegExp(opts.close, 'i'), CLOSECLS = new RegExp(opts.closecls, 'i');
  const vw = innerWidth, vh = innerHeight, area = vw * vh;
  const up = e => e.parentElement || (e.getRootNode && e.getRootNode().host) || null;          // shadow DOM 도 넘어 올라감
  const within = (a, b) => { for (let e = b; e; e = up(e)) if (e === a) return true; return false; };
  const all = [];
  (function walk(root) { for (const el of root.querySelectorAll('*')) { all.push(el); if (el.shadowRoot) walk(el.shadowRoot); } })(document);
  const cs = e => getComputedStyle(e);
  const shown = e => { const s = cs(e), r = e.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && +s.opacity > 0.05 && r.width > 0 && r.height > 0; };
  const cover = e => { const r = e.getBoundingClientRect();
    return Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0)) / area; };
  const z = e => parseInt(cs(e).zIndex) || 0;
  const text = e => ((e.innerText || e.textContent || '') + '').replace(/\s+/g, ' ').trim();
  // 지킬 것: 가장 큰 보이는 canvas·video (없으면 null — 그러면 화면 가운데 80% 를 지킴)
  let target = null, best = 0;
  for (const e of all) if ((e.tagName === 'CANVAS' || e.tagName === 'VIDEO') && shown(e) && !e.closest('[data-sn-hidden]')) {
    const c = cover(e); if (c > best && c >= 0.15) { best = c; target = e; } }
  const tr = target ? target.getBoundingClientRect() : {left: vw * .1, top: vh * .1, right: vw * .9, bottom: vh * .9};
  const protectedEl = e => target && (within(e, target) || within(target, e));                 // 지킬 것과 그 조상·자손
  // 층의 뿌리: 위로 올라가며 대화상자 표식이나 큰 fixed/absolute 층 가운데 가장 바깥 것(지킬 것의 조상은 제외)
  const isLayer = e => { if (e === document.body || e === document.documentElement || protectedEl(e)) return false;
    if (e.matches('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')) return true;
    const p = cs(e).position; return (p === 'fixed' || p === 'sticky' || (p === 'absolute' && z(e) >= 10)) && cover(e) >= 0.25; };
  const rootOf = e => { let r = null; for (let x = e; x; x = up(x)) { if (protectedEl(x)) break; if (isLayer(x)) r = x; } return r; };
  const roots = new Set();
  // ① 입력 가림: 지킬 곳의 9 점에서 맨 위 요소
  const deepAt = (x, y) => { let e = document.elementFromPoint(x, y); while (e && e.shadowRoot) { const d = e.shadowRoot.elementFromPoint(x, y); if (!d || d === e) break; e = d; } return e; };
  for (const fx of [.2, .5, .8]) for (const fy of [.2, .5, .8]) {
    const e = deepAt(tr.left + (tr.right - tr.left) * fx, tr.top + (tr.bottom - tr.top) * fy);
    if (!e || protectedEl(e) || e.closest('[data-sn-hidden]')) continue;
    const r = rootOf(e);
    if (r) roots.add(r);
    else if (cs(e).pointerEvents !== 'none' && cover(e) >= 0.9 && !text(e) && !e.querySelector('img,video,canvas,svg')) roots.add(e);   // 보이지 않는 클릭 잡이
  }
  // ② 눈으로 가림: 글이나 불투명 배경이 있는 큰 고정 층(pointer-events:none 이어도 녹화에 찍힘)
  const opaque = e => { const m = cs(e).backgroundColor.match(/rgba?\(([^)]+)\)/); if (!m) return false; const p = m[1].split(',').map(Number); return (p.length < 4 ? 1 : p[3]) >= 0.3; };
  for (const e of all) { const s = cs(e);
    if ((s.position === 'fixed' || s.position === 'sticky') && z(e) >= 10 && shown(e) && cover(e) >= 0.25 && !protectedEl(e) && !e.closest('[data-sn-hidden]')
        && (text(e).length >= 3 || opaque(e))) { const r = rootOf(e) || e; roots.add(r); } }
  for (const f of document.querySelectorAll('iframe')) if (shown(f) && cover(f) >= 0.25 && !protectedEl(f)) roots.add(rootOf(f) || f);
  // 바깥 것만 남김
  const list = [...roots].filter(r => ![...roots].some(o => o !== r && within(o, r)));
  const sig = r => { const cls = String(r.className && r.className.baseVal !== undefined ? r.className.baseVal : r.className || '')
      .split(/\s+/).filter(c => c && !/^svelte-|^css-|\d{3,}/.test(c)).slice(0, 6).join('.');
    return [r.tagName.toLowerCase(), r.getAttribute('role') || '', r.getAttribute('aria-label') || '', cls, text(r).slice(0, 60)].join('|'); };
  // 닫기 후보: 층 안의 누를 수 있는 것 가운데 닫기 꼴. 금지어가 자신·조상(층 안)에 있으면 제외. 점수 높은 것 하나
  const closerIn = r => {
    let pick = null, top = 0;
    for (const e of all) { if (!within(r, e) || !shown(e)) continue;
      const tag = e.tagName.toLowerCase();
      if (!(tag === 'button' || e.getAttribute('role') === 'button' || (tag === 'a' && !e.getAttribute('href')) || (e.onclick && tag !== 'div'))) continue;
      if (tag === 'a' && /^(https?:)?\/\//.test(e.getAttribute('href') || '')) continue;
      if ((e.getAttribute('type') || '').toLowerCase() === 'submit' || e.closest('form')) continue;
      const t = text(e), lab = (e.getAttribute('aria-label') || e.getAttribute('title') || '').trim();
      const cls = String(e.className && e.className.baseVal !== undefined ? e.className.baseVal : e.className || '') + ' ' + (e.id || '') + ' ' + (e.getAttribute('data-testid') || '');
      if (NEVER.test(t) || NEVER.test(lab)) continue;
      const b = e.getBoundingClientRect(), rr = r.getBoundingClientRect();
      let s = 0;
      if (CLOSE.test(lab)) s += 5;
      if (CLOSE.test(t)) s += 4;
      if (CLOSECLS.test(cls)) s += 3;
      if (!t && e.querySelector('svg') && b.width <= 64 && b.height <= 64) s += 1;
      if (s && b.right > rr.left + rr.width * .7 && b.top < rr.top + rr.height * .25) s += 1;          // 오른쪽 위 모서리
      if (s > top) { top = s; pick = {x: b.left + b.width / 2, y: b.top + b.height / 2, label: (lab || t).slice(0, 30), score: s}; }
    }
    return top >= 4 ? pick : null;                 // 애매하면(작은 아이콘 하나뿐 등) 누르지 않음
  };
  return {target: target ? target.tagName.toLowerCase() : null, url: location.href,
          obstructions: list.map((r, i) => { r.setAttribute('data-sn-layer', String(i));
            if (!r.dataset.snUid) r.dataset.snUid = String(window.__snUid = (window.__snUid || 0) + 1);   // 같은 꼴이라도 새 요소면 새로 뜬 것
            const b = r.getBoundingClientRect();
            return {id: i, uid: r.dataset.snUid, sig: sig(r), text: text(r).slice(0, 80), cover: +cover(r).toFixed(2),
                    rect: [b.left, b.top, b.width, b.height].map(Math.round), closer: closerIn(r)}; })};
}
"""

HIDE = r"""
(i) => { const r = document.querySelector(`[data-sn-layer="${i}"]`); if (!r) return false;
  r.setAttribute('data-sn-hidden', '1'); r.style.setProperty('display', 'none', 'important');
  for (const e of [document.body, document.documentElement]) { if (getComputedStyle(e).overflow === 'hidden') e.style.setProperty('overflow', 'auto', 'important'); }
  return true; }
"""

# 절대 누르지 않을 말(자신·aria-label 에 있으면). 구매·구독·체험·허용·삭제·로그아웃 등
NEVER = (r"buy|purchase|subscribe|upgrade|premium|grab|deal|trial|checkout|pay\b|payment|plan|price|offer|claim|get\s+plus|go\s+plus|"
         r"allow|enable|turn\s+on|install|download|delete|remove|sign\s*out|log\s*out|logout|unsubscribe|"
         r"결제|구매|구독|업그레이드|프리미엄|체험|혜택|할인|허용|설치|삭제|로그아웃|탈퇴|가입")
CLOSE = (r"^(×|✕|✖|x|close|dismiss|no,?\s*thanks|not\s+now|maybe\s+later|later|skip|got\s+it|ok|okay|done|cancel|"
         r"닫기|나중에|다음에|건너뛰기|괜찮습니다|확인|취소|그만 보기|오늘 하루 보지 않기)$|^close\b|\bclose$|닫기")
CLOSECLS = r"close|dismiss|btn-x|icon-x|ic_close|cross"


def _sig_hash(sig: str) -> str:
    return hashlib.sha1(sig.encode("utf-8", "replace")).hexdigest()[:10]


@dataclass
class _Seen:
    first: float
    uid: str = ""
    rung: int = 0
    appear: list[float] = field(default_factory=list)


@dataclass
class Closer:
    """page 위의 팝업을 닫음. sweep() 한 번 = 한 번 보고 필요한 한 단계씩."""

    page: object
    home: str = ""                                    # 주소가 /webapp/viewer 밖으로 가면 돌아갈 곳
    now: Callable[[], float] = time.monotonic
    actions: list[dict] = field(default_factory=list)
    _seen: dict[str, _Seen] = field(default_factory=dict)
    _always_hide: set[str] = field(default_factory=set)

    def _scan(self) -> dict:
        return self.page.evaluate(SCAN, {"never": NEVER, "close": CLOSE, "closecls": CLOSECLS})

    def _act(self, what: str, o: dict, rung: str) -> None:
        a = {"at": round(self.now(), 1), "what": what, "rung": rung, "sig": _sig_hash(o["sig"]), "text": o["text"][:60]}
        self.actions.append(a)
        log.info("팝업 %s (%s): %s", what, rung, o["text"][:60] or o["sig"][:60])

    def sweep(self) -> int:
        """한 번 보고 가린 것마다 한 단계. 반환: 남아 있던 가린 것 수(0 = 카메라가 보임)."""
        try:
            path = urlsplit(self.page.url).path
        except Exception:  # noqa: BLE001
            path = VIEWER_PATH
        if self.home and not path.startswith(VIEWER_PATH):
            log.warning("뷰어 밖으로 나감(%s) — 돌아갑니다", path)
            self.actions.append({"at": round(self.now(), 1), "what": "돌아감", "rung": "url", "sig": "", "text": path[:60]})
            self.page.goto(self.home, wait_until="domcontentloaded")
            return 1
        res = self._scan()
        now = self.now()
        live = {_sig_hash(o["sig"]): o for o in res["obstructions"]}
        for h in list(self._seen):
            if h not in live:                         # 사라짐(닫힘)
                self._seen.pop(h)
        for h, o in live.items():
            s = self._seen.get(h)
            if s is None or s.uid != o["uid"]:        # 처음 보거나, 닫힌 자리에 같은 꼴의 새 팝업
                s = self._seen[h] = _Seen(first=now, uid=o["uid"])
                prev = [t for t in self._recent.get(h, []) if now - t < REPEAT_SEC] + [now]
                self._recent[h] = prev
                if len(prev) >= REPEAT_N:
                    self._always_hide.add(h)
            if h in self._always_hide or now - s.first >= STUCK_SEC or s.rung >= 2:
                if self.page.evaluate(HIDE, o["id"]):
                    self._act("숨김", o, "반복" if h in self._always_hide else "안 닫힘" if s.rung < 2 else "마지막 단계")
                continue
            if s.rung == 0:
                s.rung = 1
                if o["closer"]:
                    self.page.mouse.click(o["closer"]["x"], o["closer"]["y"])
                    self._act("닫기 누름", o, f"버튼 '{o['closer']['label']}'")
                    continue                          # 버튼이 없으면 같은 차례에 Esc 로
            if s.rung == 1:
                s.rung = 2
                self.page.keyboard.press("Escape")
                self._act("Esc", o, "Esc")
        return len(live)

    def __post_init__(self) -> None:
        self._recent: dict[str, list[float]] = {}

    def clear(self, *, within: float = 30.0, settle: float = 1.0) -> bool:
        """가린 것이 없어질 때까지(또는 within 초) 닫음. 끝에 settle 초 더 보아 바로 다음 팝업이 뜨는지도 봄."""
        end, quiet_since = self.now() + within, None
        while self.now() < end:
            left = self.sweep()
            if left:
                quiet_since = None
            elif quiet_since is None:
                quiet_since = self.now()
            elif self.now() - quiet_since >= settle:
                return True
            self.page.wait_for_timeout(500)
        return self.sweep() == 0

    def watch(self, seconds: float, every: float = 1.5) -> None:
        """seconds 동안 every 초마다 살피며 새로 뜨는 팝업을 닫음(녹화하는 동안)."""
        end = self.now() + seconds
        while self.now() < end:
            try:
                self.sweep()
            except Exception as exc:  # noqa: BLE001 — 팝업 처리 때문에 녹화를 멈추지 않음
                log.debug("팝업 살피기 실패: %s", exc)
            self.page.wait_for_timeout(int(min(every, max(0.0, end - self.now())) * 1000) or 1)


def is_never(label: str) -> bool:
    """시험용: 이 글을 가진 버튼은 절대 누르지 않는가."""
    return bool(re.search(NEVER, label, re.I))
