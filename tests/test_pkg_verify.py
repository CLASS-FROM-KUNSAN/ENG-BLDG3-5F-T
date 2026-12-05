"""requirements.txt 반쪽 설치 검출·복구 — pip 'Requirement already satisfied' 거짓말 대응."""

from __future__ import annotations

from types import SimpleNamespace

from syncnote import pkg_verify as V


def test_verify_returns_empty_when_all_imports_succeed():
    ok = V.verify(critical=(("os", "os-imag"), ("sys", "sys-imag")), import_fn=__import__)
    assert ok == []


def test_verify_captures_import_errors_with_pip_name():
    def imp(name):
        if name == "foo":
            raise ImportError("missing foo module")
        return __import__(name)
    res = V.verify(critical=(("foo", "foo-pkg"),), import_fn=imp)
    assert len(res) == 1 and res[0].import_name == "foo" and res[0].pip_name == "foo-pkg"
    assert "foo" in res[0].reason


def test_heal_calls_force_reinstall_on_failed_packages_only(monkeypatch):
    calls = []
    def runner(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0)
    # heal() 끝에 verify() 한 번 호출 — 복구 성공 흉내.
    monkeypatch.setattr(V, "verify", lambda: [])
    failures = [V.Failure("widget", "widget-pkg", "ImportError: boom")]
    still = V.heal(failures, run=runner)
    assert still == []
    assert len(calls) == 1
    assert "--force-reinstall" in calls[0]
    assert "widget-pkg" in calls[0]


def test_heal_dedupes_pip_names_when_multiple_imports_share_pkg(monkeypatch):
    seen = []
    def runner(cmd, **kw):
        seen.append(cmd)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(V, "verify", lambda: [])
    V.heal([V.Failure("a", "shared", "x"), V.Failure("b", "shared", "y")], run=runner)
    assert seen[0].count("shared") == 1              # pip 인자에 한 번만


def test_main_rc1_when_failure_without_heal(monkeypatch, capsys):
    monkeypatch.setattr(V, "verify",
                        lambda: [V.Failure("xx", "xx-pkg", "ImportError: boom")])
    rc = V.main(argv=[])
    assert rc == 1
    out = capsys.readouterr().out
    assert "xx" in out and "xx-pkg" in out


def test_main_rc0_when_heal_recovers(monkeypatch, capsys):
    results = iter([[V.Failure("xx", "xx-pkg", "ImportError: boom")], []])
    monkeypatch.setattr(V, "verify", lambda: next(results))
    monkeypatch.setattr(V, "heal", lambda f, **kw: [])
    rc = V.main(argv=["--heal"])
    assert rc == 0
    assert "전부 OK" in capsys.readouterr().out
