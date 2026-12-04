"""시스템(루프백) 오디오 장치 해석 — 설정한 이름이 사라지면 폴백(교차검증 저위험 묶음).

녹화는 fallback=True 로 불러, 설정 장치가 교체/이름변경돼도 기본 스피커 루프백으로 물러나
시스템 오디오를 계속 잡는다. doctor/검증은 strict(ValueError) 그대로.
"""

from __future__ import annotations

import pytest

from syncnote.recorder import devices


class _Mic:
    def __init__(self, name, loop=False):
        self.name = name
        self.isloopback = loop


class _Spk:
    def __init__(self, name):
        self.name = name


class _SC:
    def __init__(self, mics, spks, default):
        self._mics, self._spks, self._default = mics, spks, default

    def all_microphones(self, include_loopback=False):
        return self._mics

    def all_speakers(self):
        return self._spks

    def default_speaker(self):
        return self._default

    def get_microphone(self, id, include_loopback=False):   # noqa: A002 — soundcard API 이름
        return ("loopback", id)


def _fake(monkeypatch, *, mics=(), spks=(), default="기본 스피커"):
    monkeypatch.setattr(devices, "_sc", lambda: _SC(list(mics), list(spks), _Spk(default)))


def test_strict_raises_when_name_not_found(monkeypatch):
    _fake(monkeypatch)
    with pytest.raises(ValueError):
        devices.resolve_system_source("없는 장치")


def test_fallback_uses_default_loopback_when_name_gone(monkeypatch):
    _fake(monkeypatch, default="기본 스피커")
    got = devices.resolve_system_source("없는 장치", fallback=True)
    assert got == ("loopback", "기본 스피커"), "사라진 이름이면 기본 스피커 루프백으로 폴백"


def test_found_name_is_used_even_with_fallback(monkeypatch):
    loop = _Mic("스테레오 믹스(루프백)", loop=True)
    _fake(monkeypatch, mics=[loop])
    assert devices.resolve_system_source("스테레오 믹스", fallback=True) is loop


def test_no_name_returns_default_loopback(monkeypatch):
    _fake(monkeypatch, default="스피커 X")
    assert devices.resolve_system_source("") == ("loopback", "스피커 X")
