"""마이크를 WASAPI RAW 모드로 엽니다(장치 제조사 처리 끔).

Windows 는 마이크마다 제조사 '오디오 처리 모듈(APO)' 을 끼워 둡니다(잡음 억제·에코 제거·빔포밍 등).
장치마다 하는 일이 달라 같은 프로그램이 PC 마다 다른 소리를 녹음합니다 — 2026-12-15 개발 PC 의 Realtek
모듈은 방 소음을 2초 만에 지워 12초 뒤 비트 0 을 만들었습니다. RAW 모드는 이 처리를 건너뛰고 마이크가
받은 그대로를 줍니다. 같은 처리는 micdsp.py 가 모든 장치에 똑같이 합니다.

soundcard 는 RAW 모드를 고르는 방법을 주지 않아, 장치를 여는 자리(_Device._audio_client) 바로 뒤에서
IAudioClient2::SetClientProperties(Options = AUDCLNT_STREAMOPTIONS_RAW) 를 부릅니다. 녹음 시작
(Initialize) 전에 불러야 효과가 있고, soundcard 는 Activate 와 Initialize 사이에 이 함수를 지납니다.
장치가 RAW 를 지원하지 않거나 무엇이든 실패하면 **조용히 원래대로(기본 모드)** 엽니다 — 녹음이 우선입니다.
결과는 status() 로 볼 수 있습니다(로그에 남김).
"""

from __future__ import annotations

import ctypes
import sys
import threading
import uuid

from ..logging_setup import get as get_logger

log = get_logger("recorder.wasapi_mode")

_IID_IAudioClient2 = uuid.UUID("{726778CD-F60A-4eda-82DE-E47610CD78AA}")
_AUDCLNT_STREAMOPTIONS_RAW = 0x1
_AudioCategory_Other = 0
_VT_SET_CLIENT_PROPERTIES = 16          # IUnknown(3) + IAudioClient(12) + IsOffloadCapable(1)
_VT_RELEASE = 2

_lock = threading.Lock()
_enabled = False
_installed = False
_status: dict[str, str] = {}            # 장치 이름 → "raw" / "기본(이유)"


class _GUID(ctypes.Structure):
    _fields_ = [("b", ctypes.c_byte * 16)]


class _Props(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("bIsOffload", ctypes.c_int32),
                ("eCategory", ctypes.c_int32), ("Options", ctypes.c_int32)]


def _set_raw(audio_client_ptr: int) -> int:
    """IAudioClient 포인터에 RAW 를 요청합니다. HRESULT(0 = 성공)."""
    fn = ctypes.WINFUNCTYPE
    vt = ctypes.cast(audio_client_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    iid = _GUID()
    ctypes.memmove(iid.b, _IID_IAudioClient2.bytes_le, 16)
    p2 = ctypes.c_void_p()
    hr = fn(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p))(vt[0])(audio_client_ptr, ctypes.byref(iid), ctypes.byref(p2))
    if hr != 0 or not p2.value:
        return hr & 0xFFFFFFFF
    v2 = ctypes.cast(p2.value, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    try:
        props = _Props(ctypes.sizeof(_Props), 0, _AudioCategory_Other, _AUDCLNT_STREAMOPTIONS_RAW)
        hr = fn(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_Props))(v2[_VT_SET_CLIENT_PROPERTIES])(
            p2.value, ctypes.byref(props))
    finally:
        fn(ctypes.c_ulong, ctypes.c_void_p)(v2[_VT_RELEASE])(p2.value)
    return hr & 0xFFFFFFFF


def _install() -> bool:
    """soundcard 의 장치 열기에 RAW 요청을 끼웁니다(한 번만). Windows 가 아니면 아무것도 안 함."""
    global _installed
    if _installed:
        return True
    if sys.platform != "win32":
        return False
    try:
        import soundcard.mediafoundation as mf
    except Exception as exc:  # noqa: BLE001 — soundcard 가 없거나 구조가 바뀜
        log.debug("soundcard 를 불러오지 못해 RAW 모드를 쓰지 않습니다: %s", exc)
        return False
    orig = getattr(getattr(mf, "_Device", None), "_audio_client", None)
    if orig is None or not hasattr(mf, "_ffi"):
        log.warning("soundcard 내부 구조가 달라 RAW 모드를 쓰지 않습니다(장치 처리 그대로 녹음).")
        return False

    def _audio_client(self):
        pp = orig(self)
        if not _enabled or getattr(self, "isloopback", True):    # 마이크만(루프백·스피커 제외)
            return pp
        name = str(getattr(self, "name", "") or "")
        try:
            hr = _set_raw(int(mf._ffi.cast("uintptr_t", pp[0])))
        except Exception as exc:  # noqa: BLE001 — 실패하면 기본 모드 그대로
            hr = None
            _note(name, f"기본(오류: {exc})")
        else:
            _note(name, "raw" if hr == 0 else f"기본(장치가 RAW 미지원, 0x{hr:08X})")
        return pp

    mf._Device._audio_client = _audio_client
    _installed = True
    return True


def _note(name: str, what: str) -> None:
    with _lock:
        before = _status.get(name)
        _status[name] = what
    if before != what:
        if what == "raw":
            log.info("마이크 '%s': 장치 처리 끔(RAW) — 소리 처리는 프로그램이 똑같이 합니다.", name)
        else:
            log.warning("마이크 '%s': RAW 모드를 못 써 장치 처리를 그대로 녹음합니다 — %s", name, what)


def set_raw(enabled: bool) -> bool:
    """마이크를 RAW 로 열지 정합니다. 실제로 켤 수 있으면 True."""
    global _enabled
    ok = _install() if enabled else _installed
    _enabled = bool(enabled) and ok
    return _enabled


def status() -> dict[str, str]:
    with _lock:
        return dict(_status)
