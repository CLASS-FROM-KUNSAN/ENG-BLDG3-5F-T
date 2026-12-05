"""doctor Step 0 진단 — pip/winget·TLS·프록시 상태를 짧게 찔러보는 비파괴 점검.

모킹으로 각 실패 패턴을 재현해 (mark, detail) 이 운영자가 읽을 수 있게 분기되는지 확인.
네트워크·외부 명령 없이 돈다.
"""

from __future__ import annotations

from types import SimpleNamespace

from syncnote import pkg_diag as D


def _fake_run(rc: int, out: str = "", err: str = ""):
    def runner(args, **kw):
        return SimpleNamespace(returncode=rc, stdout=out.encode(), stderr=err.encode())
    return runner


# --- pip_runs --------------------------------------------------------------
def test_pip_runs_ok():
    p = D.pip_runs(run=_fake_run(0, out="pip 24.0 from ...\n"))
    assert p.mark == "O" and "pip 24.0" in p.detail


def test_pip_runs_no_ensurepip():
    p = D.pip_runs(run=_fake_run(1, err="/usr/bin/python: No module named pip\n"))
    assert p.mark == "X" and "ensurepip" in p.detail


def test_pip_runs_crash_other():
    p = D.pip_runs(run=_fake_run(2, err="boom\n"))
    assert p.mark == "X"


# --- pip_reaches_pypi -------------------------------------------------------
def test_pip_reaches_pypi_ok():
    p = D.pip_reaches_pypi(run=_fake_run(0))
    assert p.mark == "O"


def test_pip_reaches_pypi_ssl():
    p = D.pip_reaches_pypi(run=_fake_run(1, err="ssl.SSLError: CERTIFICATE_VERIFY_FAILED"))
    assert p.mark == "X" and "SSL" in p.detail


def test_pip_reaches_pypi_timeout():
    p = D.pip_reaches_pypi(run=_fake_run(1, err="urllib3 read timed out"))
    assert p.mark == "X" and "타임아웃" in p.detail


def test_pip_reaches_pypi_proxy():
    p = D.pip_reaches_pypi(run=_fake_run(1, err="Cannot connect to proxy"))
    assert p.mark == "X" and "프록시" in p.detail


# --- winget ----------------------------------------------------------------
def test_winget_runs_missing():
    p = D.winget_runs(which=lambda _: None)
    assert p.mark == "-" and "미설치" in p.detail


def test_winget_runs_ok():
    p = D.winget_runs(which=lambda _: r"C:\winget.exe", run=_fake_run(0, out="v1.6.3"))
    assert p.mark == "O" and "1.6" in p.detail


def test_winget_sources_both_present():
    out = "Name     Argument\nmsstore  https://...\nwinget   https://..."
    p = D.winget_sources(which=lambda _: r"C:\winget.exe", run=_fake_run(0, out=out))
    assert p.mark == "O"


def test_winget_sources_msstore_blocked():
    out = "Name     Argument\nwinget   https://..."
    p = D.winget_sources(which=lambda _: r"C:\winget.exe", run=_fake_run(0, out=out))
    assert p.mark == "-"            # winget 는 있지만 msstore 없음(IT 가 차단한 흔한 패턴)


# --- urllib ---------------------------------------------------------------
def test_urllib_reaches_pypi_ok():
    class R:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def getcode(self): return 200
    p = D.urllib_reaches_pypi(opener=lambda req, timeout=None: R())
    assert p.mark == "O"


def test_urllib_reaches_pypi_ssl_error():
    import urllib.error
    def boom(req, timeout=None):
        raise urllib.error.URLError("certificate verify failed")
    p = D.urllib_reaches_pypi(opener=boom)
    assert p.mark == "X" and "TLS" in p.detail


# --- proxy_env -------------------------------------------------------------
def test_proxy_env_none(monkeypatch):
    for n in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(n, raising=False)
    p = D.proxy_env()
    assert p.mark == "-"


def test_proxy_env_masks_credentials(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.school.ac.kr:3128/")
    p = D.proxy_env()
    assert p.mark == "!"
    assert "secret" not in p.detail            # 자격증명 가려야 함
    assert "proxy.school.ac.kr" in p.detail


# --- run_all 통합 -----------------------------------------------------------
def test_run_all_returns_probes():
    probes = D.run_all()
    assert all(isinstance(p, D.Probe) for p in probes)
    assert all(p.mark in {"O", "-", "X", "!"} for p in probes)
