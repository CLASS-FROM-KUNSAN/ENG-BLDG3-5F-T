"""Alfred 팝업 닫기(alfred/popups.py). 실제 브라우저로 꾸민 화면 위에서: 몇 개가 어떻게 떠도 카메라가 보이게 되고,
구매·허용 같은 버튼은 절대 누르지 않는지. Playwright·브라우저가 없으면 건너뜀."""

from __future__ import annotations

import pytest

from syncnote.alfred import popups as P

sync = pytest.importorskip("playwright.sync_api")

CAMERA = '<div id="tile" style="position:absolute;left:50px;top:60px;width:600px;height:1100px"><canvas id="cam" width="600" height="1100" style="width:100%;height:100%;background:#123"></canvas></div>'
CLICKS = "<script>window.clicked=[];document.addEventListener('click',e=>{const b=e.target.closest('button');if(b)clicked.push(b.dataset.k||b.textContent.trim())},true)</script>"


def paywall(n=1, decoy=True):
    """실측한 할인 팝업과 같은 꼴: fixed z=70 > role=dialog aria-modal, 오른쪽 위 Close, 옆에 구매 버튼."""
    return (f'<div class="fixed-layer" style="position:fixed;inset:0;z-index:70;background:#300;color:#fff" id="pw{n}">'
            f'<div role="dialog" aria-modal="true" aria-label="Premium" style="position:relative;width:100%;height:100%">SAVE UP TO 65% #{n}'
            f'<button data-k="close{n}" aria-label="Close" style="position:absolute;right:8px;top:8px;width:44px;height:44px" '
            f'onclick="document.getElementById(\'pw{n}\').remove();document.body.style.overflow=\'\'">x</button>'
            + ('<button data-k="buy" style="position:absolute;left:20px;bottom:40px;width:680px;height:60px">Grab my deal</button>' if decoy else "")
            + "</div></div>")


TUTORIAL = ('<div id="tut" style="position:fixed;inset:0;z-index:150;pointer-events:none;color:#fff">STEP 1 / 2 Interact with Cameras</div>'
            '<div id="catch" style="position:absolute;inset:0;z-index:155;pointer-events:all"></div>')


@pytest.fixture(scope="module")
def browser():
    with sync.sync_playwright() as pw:
        b = None
        for kw in ({"channel": "chrome"}, {}):
            try:
                b = pw.chromium.launch(headless=True, **kw)
                break
            except Exception:  # noqa: BLE001
                continue
        if b is None:
            pytest.skip("브라우저 없음")
        yield b
        b.close()


@pytest.fixture
def page(browser):
    p = browser.new_page(viewport={"width": 720, "height": 1280})
    yield p
    p.close()


def show(page, *layers, body_lock=True):
    page.set_content(f"<html><body style='margin:0;{'overflow:hidden' if body_lock else ''}'>{CLICKS}{CAMERA}{''.join(layers)}</body></html>")


def camera_on_top(page):
    return page.evaluate("()=>{const r=document.getElementById('cam').getBoundingClientRect();"
                         "return [[.2,.2],[.5,.5],[.8,.8]].every(([a,b])=>document.elementFromPoint(r.left+r.width*a,r.top+r.height*b).id==='cam')"
                         "&&![...document.querySelectorAll('body>*')].some(e=>getComputedStyle(e).position==='fixed'&&e.offsetParent!==undefined"
                         "&&getComputedStyle(e).display!=='none'&&e.innerText.trim())}")


def clicked(page):
    return page.evaluate("()=>window.clicked")


def test_the_paywall_is_closed_with_its_close_button_and_the_deal_is_never_pressed(page):
    show(page, paywall())
    c = P.Closer(page)
    assert c.clear(within=10)
    assert camera_on_top(page) and clicked(page) == ["close1"]
    assert [a["what"] for a in c.actions] == ["닫기 누름"]


def test_any_number_of_popups_one_after_another(page):
    show(page, paywall(1))
    page.evaluate("()=>{let n=1;new MutationObserver(()=>{if(!document.querySelector('.fixed-layer')&&n<4){n++;"
                  "document.body.insertAdjacentHTML('beforeend',`" + paywall(9).replace("`", "") + "`.replaceAll('pw9','pw'+n).replaceAll('close9','close'+n))}})"
                  ".observe(document.body,{childList:true})}")
    c = P.Closer(page)
    assert c.clear(within=20, settle=1.5)
    # 같은 꼴(#9)이 3번째 다시 뜨면 반복으로 보고 숨김(REPEAT_N) — 그 전까지는 매번 새 팝업의 닫기 버튼을 누름
    assert camera_on_top(page) and clicked(page)[:3] == ["close1", "close2", "close3"]
    assert "buy" not in clicked(page)


def test_a_layer_without_a_close_button_is_hidden_not_clicked(page):
    show(page, TUTORIAL, body_lock=False)
    c = P.Closer(page)
    assert c.clear(within=15)
    assert camera_on_top(page) and clicked(page) == []
    assert {a["what"] for a in c.actions} <= {"Esc", "숨김"} and any(a["what"] == "숨김" for a in c.actions)


def test_only_buy_buttons_means_hide_never_buy(page):
    show(page, '<div style="position:fixed;inset:0;z-index:80;background:#000;color:#fff">Upgrade now'
               '<button data-k="buy" style="position:absolute;right:8px;top:8px;width:44px;height:44px">Start free trial</button>'
               '<button data-k="allow">Allow notifications</button></div>')
    c = P.Closer(page)
    assert c.clear(within=15)
    assert camera_on_top(page) and clicked(page) == []


def test_esc_closes_a_dialog_that_listens_for_it(page):
    show(page, '<div id="d" role="dialog" aria-modal="true" style="position:fixed;inset:0;z-index:90;background:#222;color:#fff">Tip of the day</div>'
               "<script>addEventListener('keydown',e=>{if(e.key==='Escape')document.getElementById('d').remove()})</script>")
    c = P.Closer(page)
    assert c.clear(within=10) and camera_on_top(page)
    assert [a["what"] for a in c.actions] == ["Esc"]


def test_a_popup_that_keeps_coming_back_is_hidden_at_once(page):
    show(page, paywall(1, decoy=False))
    page.evaluate("()=>setInterval(()=>{if(!document.getElementById('pw1')||document.getElementById('pw1').dataset.snHidden)"
                  "{document.querySelectorAll('#pw1').forEach(e=>e.remove());document.body.insertAdjacentHTML('beforeend',`"
                  + paywall(1, decoy=False).replace("`", "") + "`)}},700)")
    c = P.Closer(page)
    c.watch(9, every=0.5)
    whats = [a["what"] for a in c.actions]
    assert whats.count("닫기 누름") <= P.REPEAT_N and "숨김" in whats[P.REPEAT_N - 1:]


def test_the_camera_and_its_parents_are_never_hidden(page):
    """앱 전체가 fixed 층 안에 있어도(카메라를 품음) 가린 것으로 보지 않음."""
    page.set_content("<html><body style='margin:0'>" + CLICKS + "<div id='app' style='position:fixed;inset:0;z-index:20;background:#000;color:#fff'>"
                     "Header text" + CAMERA + "</div></body></html>")
    c = P.Closer(page)
    assert c.clear(within=5) and c.actions == []
    assert page.evaluate("()=>getComputedStyle(document.getElementById('app')).display") != "none"


def test_popups_inside_shadow_dom(page):
    show(page, '<div id="host" style="position:fixed;inset:0;z-index:60"></div>')
    page.evaluate("()=>{const s=document.getElementById('host').attachShadow({mode:'open'});"
                  "s.innerHTML='<div role=dialog aria-modal=true style=\"position:fixed;inset:0;background:#400;color:#fff\">Rate us'"
                  "+'<button data-k=shadow-close aria-label=Close style=\"position:absolute;right:8px;top:8px\" onclick=\"this.getRootNode().host.remove()\">x</button></div>'}")
    c = P.Closer(page)
    assert c.clear(within=10) and camera_on_top(page)


def test_leaving_the_viewer_goes_back(page):
    c = P.Closer(page, home="about:blank#/webapp/viewer/")
    page.set_content("<p>checkout</p>")
    page.evaluate("()=>history.replaceState(null,'','#x')")
    c.sweep()
    assert c.actions and c.actions[0]["what"] == "돌아감"


@pytest.mark.parametrize("label", ["Grab my deal", "Start free trial", "Upgrade", "Go Premium", "Allow", "구독하기", "결제", "Log out", "Delete camera"])
def test_never_words(label):
    assert P.is_never(label)


@pytest.mark.parametrize("label", ["Close", "닫기", "Not now", "×", "Skip", "Got it"])
def test_close_words_are_not_never(label):
    assert not P.is_never(label)
