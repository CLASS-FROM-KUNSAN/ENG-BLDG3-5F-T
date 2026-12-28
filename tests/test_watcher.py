"""프로그램 감지 트리거.

실제 프로세스 없이 matched() 를 바꿔치기해 시나리오를 만듭니다.
"""

from __future__ import annotations

import threading
import time

from syncnote.recorder.watcher import Watcher


def make(alive_fn, **kw):
    w = Watcher(processes=["zoom.exe"], interval_sec=0.05, stop_grace_sec=0.1, **kw)
    w.matched = lambda: "zoom.exe" if alive_fn() else None  # type: ignore[assignment]
    return w


def _stop_after(sec):
    stop = {"go": False}
    threading.Timer(sec, lambda: stop.__setitem__("go", True)).start()
    return lambda: stop["go"]


def test_keeps_watching_with_growing_backoff():
    """녹화가 곧바로 실패해도 감시를 포기하지 않습니다(사양 변경: 녹화를 막는 구조 제거).
    대신 간격을 두 배씩 늘려 폭주(초당 수백 번 재시작)하지 않습니다.
    예전: 3번이면 그날 감시를 끝냄 → 예약 녹화와 겹친 뒤의 수업을 놓침.
    """
    w = make(lambda: True)
    calls = {"n": 0}
    w.watch(lambda hit: calls.__setitem__("n", calls["n"] + 1),
            stop_check=_stop_after(1.6), cooldown_sec=0.1, min_session_sec=1.0,
            max_fast_failures=3)
    # 0.1 → 0.2 → 0.4 → 0.8초 간격: 1.6초 동안 4~5번. 3번에서 멈추지도, 폭주하지도 않음.
    assert 4 <= calls["n"] <= 6, f"{calls['n']}회"


def test_still_running_after_a_full_session_records_again():
    """최대 녹화 시간에 걸려 끝났는데 대상이 아직 떠 있으면 이어서 녹화합니다.
    예전: 대상이 사라질 때까지 기다려 나머지 수업을 녹화하지 않음."""
    w = make(lambda: True)
    calls = {"n": 0}

    def on_start(hit):
        calls["n"] += 1
        time.sleep(1.1)        # min_session_sec 를 넘긴 정상 세션

    w.watch(on_start, stop_check=_stop_after(3.0), cooldown_sec=0.2, min_session_sec=1.0)
    assert calls["n"] >= 2


def test_one_appearance_one_recording():
    """Zoom 을 한 번 켜면 한 번만 녹화해야 합니다."""
    alive = {"v": True}
    w = make(lambda: alive["v"])
    calls = {"n": 0}

    def on_start(hit):
        calls["n"] += 1
        time.sleep(1.2)       # min_session_sec 를 넘겨 '정상 세션' 으로 인정
        alive["v"] = False    # 수업 종료

    stop = {"go": False}
    threading.Timer(4.0, lambda: stop.__setitem__("go", True)).start()
    w.watch(on_start, stop_check=lambda: stop["go"],
            cooldown_sec=0.2, min_session_sec=1.0)

    assert calls["n"] == 1


def test_second_appearance_records_again():
    alive = {"v": True}
    w = make(lambda: alive["v"])
    calls = {"n": 0}

    def on_start(hit):
        calls["n"] += 1
        time.sleep(1.1)
        alive["v"] = False
        if calls["n"] == 1:
            threading.Timer(0.8, lambda: alive.__setitem__("v", True)).start()

    stop = {"go": False}
    threading.Timer(7.0, lambda: stop.__setitem__("go", True)).start()
    w.watch(on_start, stop_check=lambda: stop["go"],
            cooldown_sec=0.1, min_session_sec=1.0)

    assert calls["n"] == 2


def test_wait_until_gone_has_a_ceiling():
    """감지 조건이 너무 넓으면 영원히 멈춥니다. 상한이 필요합니다."""
    w = make(lambda: True)
    started = time.monotonic()
    w.wait_until_gone(max_wait_sec=0.5)
    assert time.monotonic() - started < 3


def test_wait_until_gone_respects_stop():
    w = make(lambda: True)
    stop = {"go": False}
    threading.Timer(0.3, lambda: stop.__setitem__("go", True)).start()
    started = time.monotonic()
    w.wait_until_gone(stop_check=lambda: stop["go"])
    assert time.monotonic() - started < 3


def test_empty_target_list_returns_immediately():
    """감시 대상이 없으면 조용히 무한 루프를 돌지 말고 바로 끝내야 합니다."""
    w = Watcher(processes=[], window_titles=[], interval_sec=0.05)
    calls = {"n": 0}
    w.watch(lambda hit: calls.__setitem__("n", calls["n"] + 1))
    assert calls["n"] == 0


def test_stop_check_honoured_before_first_match():
    w = make(lambda: False)
    w.watch(lambda hit: None, stop_check=lambda: True)


def test_exception_in_on_start_does_not_kill_watcher():
    """녹화가 예외로 죽어도 감시는 계속됩니다(간격을 늘려 가며 다시 시도)."""
    w = make(lambda: True)
    calls = {"n": 0}

    def boom(hit):
        calls["n"] += 1
        raise RuntimeError("ffmpeg 폭발")

    w.watch(boom, stop_check=_stop_after(1.0), cooldown_sec=0.05, min_session_sec=1.0,
            max_fast_failures=2)
    assert calls["n"] >= 3


def test_keyboard_interrupt_propagates():
    """Ctrl+C 는 감시를 즉시 끝내야 합니다."""
    import pytest

    w = make(lambda: True)

    def interrupt(hit):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        w.watch(interrupt)


def test_window_title_matching():
    w = Watcher(processes=[], window_titles=["회의 중"], interval_sec=0.05)
    import syncnote.recorder.watcher as mod

    original = mod._window_titles
    try:
        mod._window_titles = lambda: ["Zoom 회의 중 - 자료구조"]
        assert w.matched() == "Zoom 회의 중 - 자료구조"
        mod._window_titles = lambda: ["메모장"]
        assert w.matched() is None
    finally:
        mod._window_titles = original


# ── 차단 스위치(recorder/detect.py) ─────────────────────────────────────────
def test_the_block_switch_is_followed_without_a_restart(tmp_path):
    """차단 중에는 시작하지 않고, 풀면 같은 감시가 곧바로 다시 녹화합니다."""
    from syncnote.recorder import detect

    detect.set_off(tmp_path, True)
    w = make(lambda: True, blocked=lambda: detect.is_off(tmp_path))
    calls = []
    threading.Timer(0.6, lambda: (calls.append("풂"), detect.set_off(tmp_path, False))).start()
    w.watch(lambda hit: calls.append(hit), stop_check=_stop_after(1.2), cooldown_sec=5, min_session_sec=1)
    assert calls == ["풂", "zoom.exe"]


def test_blocking_ends_the_recording_that_detection_started(tmp_path):
    from syncnote.recorder import detect

    w = make(lambda: True, blocked=lambda: detect.is_off(tmp_path))
    threading.Timer(0.3, lambda: detect.set_off(tmp_path, True)).start()
    t0, n = time.monotonic(), []
    w.watch(lambda hit: (n.append(hit), w.wait_until_gone()), stop_check=_stop_after(1.0), cooldown_sec=30)
    assert n == ["zoom.exe"] and time.monotonic() - t0 < 3        # 끝났고, 다시 시작하지도 않음


def test_the_switch_file(tmp_path):
    from syncnote.recorder import detect

    s = tmp_path / "state"
    assert not detect.is_off(s) and detect.since(s) is None and detect.line(s) == "켜짐"
    detect.set_off(s, False)                                      # 없는 것을 풀어도 오류가 아님
    detect.set_off(s, True)
    at = detect.since(s)
    detect.set_off(s, True)
    assert at and detect.since(s) == at and "차단 중" in detect.line(s)
    (s / detect.FILE).write_text("{깨짐", encoding="utf-8")
    assert detect.is_off(s) and "차단 중" in detect.line(s)          # 깨져도 몰래 녹화하지 않음
    detect.set_off(s, False)
    assert not detect.is_off(s) and not list(s.iterdir())
    assert "watch = false" in detect.line(s, False)


def test_config_toml_can_block_too_and_is_read_without_a_restart(tmp_path):
    """[recording.triggers] watch_blocked = true 도 차단(관리 화면 스위치와 OR). 파일이 바뀌면 다시 읽음."""
    import os

    from syncnote.recorder import detect

    cfg, state = tmp_path / "config.toml", tmp_path / "state"
    assert not detect.config_blocked(cfg) and not detect.blocked(state, cfg)       # 파일이 없으면 막지 않음
    cfg.write_text("[recording.triggers]\nwatch_blocked = true\n", encoding="utf-8")
    assert detect.blocked(state, cfg) and "watch_blocked" in detect.line(state, True, cfg)
    cfg.write_text("[recording.triggers]\nwatch_blocked = false\n", encoding="utf-8")
    os.utime(cfg, ns=(cfg.stat().st_atime_ns, cfg.stat().st_mtime_ns + 10**9))
    assert not detect.blocked(state, cfg)
    detect.set_off(state, True)
    assert detect.blocked(state, cfg)                                               # 스위치만으로도
    detect.set_off(state, False)
    cfg.write_text("[recording.triggers]\nwatch_blocked = true\n", encoding="utf-8")
    os.utime(cfg, ns=(cfg.stat().st_atime_ns, cfg.stat().st_mtime_ns + 2 * 10**9))
    assert detect.config_blocked(cfg)
    cfg.write_text("[recording.triggers\nbroken", encoding="utf-8")               # 깨지면 마지막 값 그대로
    os.utime(cfg, ns=(cfg.stat().st_atime_ns, cfg.stat().st_mtime_ns + 3 * 10**9))
    assert detect.config_blocked(cfg)
    w = make(lambda: True, blocked=lambda: detect.blocked(state, cfg))
    assert w._blocked()
