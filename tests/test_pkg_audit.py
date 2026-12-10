"""RECORD 대조 손상 탐지 + 핀 버전 복구 — '안쪽 파일만 사라진' 손상 대응."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from syncnote import pkg_audit as A


# --- 테스트용 site-packages 만들기 -------------------------------------------
def mkdist(sp: Path, name: str, ver: str, files: dict[str, bool],
           *, record: bool = True, residue: bool = False) -> Path:
    """files: {상대경로: 실제로 만들까}. record=False 면 RECORD 를 안 만든다."""
    stem = f"{name}-{ver}"
    di = sp / ((("~" + stem[1:]) if residue else stem) + ".dist-info")
    di.mkdir(parents=True)
    lines = []
    for rel, create in files.items():
        lines.append(f"{rel},sha256=x,1")
        if create:
            p = sp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x", encoding="utf-8")
    if record:
        (di / "RECORD").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return di


def test_clean_install_reports_no_damage(tmp_path):
    mkdist(tmp_path, "good", "1.0", {"good/__init__.py": True, "good/core.py": True})
    assert A.audit([tmp_path]) == []


def test_missing_inner_file_is_detected(tmp_path):
    # 핵심: top-level 은 멀쩡한데 안쪽 파일만 사라진 형태(PySide6.QtCore / pygments._mapping).
    mkdist(tmp_path, "pygments", "2.20.0",
           {"pygments/__init__.py": True,
            "pygments/lexers/__init__.py": True,
            "pygments/lexers/_mapping.py": False})
    found = A.audit([tmp_path])
    assert len(found) == 1
    d = found[0]
    assert d.name == "pygments" and d.version == "2.20.0"
    assert d.missing == 1 and d.total == 3 and d.kind == "damaged"


def test_spec_pins_the_installed_version(tmp_path):
    # pkg_verify 와의 결정적 차이: 최신이 아니라 '지금 깔려 있던' 버전으로 되살린다.
    mkdist(tmp_path, "playwright", "1.61.0", {"playwright/_impl.py": False})
    assert A.audit([tmp_path])[0].spec == "playwright==1.61.0"


def test_bytecode_entries_are_not_damage(tmp_path):
    # PYTHONDONTWRITEBYTECODE=1 이면 .pyc 는 아예 안 생긴다 — 이걸 손상으로 세면 전부 오탐.
    mkdist(tmp_path, "quiet", "1.0",
           {"quiet/__init__.py": True,
            "quiet/__pycache__/__init__.cpython-310.pyc": False,
            "quiet/mod.pyc": False})
    assert A.audit([tmp_path]) == []


def test_entries_outside_site_packages_are_ignored(tmp_path):
    # '../../Scripts/foo.exe' 는 site-packages 밖 — 여기서 판정하지 않는다.
    mkdist(tmp_path, "cliish", "2.0",
           {"cliish/__init__.py": True, "../../Scripts/cliish.exe": False})
    assert A.audit([tmp_path]) == []


def test_missing_record_is_unverifiable_not_auto_repaired(tmp_path):
    # editable/특수 설치는 정상적으로 RECORD 가 없을 수 있어 자동 재설치 대상에서 뺀다.
    mkdist(tmp_path, "weird", "0.1", {"weird/__init__.py": True}, record=False)
    found = A.audit([tmp_path])
    assert len(found) == 1
    assert found[0].kind == "unverifiable" and not found[0].repairable


def test_interrupted_uninstall_residue_is_detected_and_name_recovered(tmp_path):
    # pip 가 언인스톨 중 끊기면 dist-info 첫 글자를 '~' 로 바꿔 둔다: ~laywright-1.61.0
    mkdist(tmp_path, "playwright", "1.61.0", {"playwright/__init__.py": True},
           residue=True)
    found = A.audit([tmp_path], known={"playwright"})
    assert len(found) == 1
    d = found[0]
    assert d.kind == "residue" and d.name == "playwright" and d.repairable
    assert d.spec == "playwright==1.61.0"


def test_residue_carries_the_folder_to_clean(tmp_path):
    mkdist(tmp_path, "playwright", "1.61.0", {"playwright/__init__.py": True},
           residue=True)
    d = A.audit([tmp_path], known={"playwright"})[0]
    assert d.path.endswith("~laywright-1.61.0.dist-info")


# --- 잔류 정리 (복구가 수렴하려면 반드시 치워야) ------------------------------
def test_clear_residue_removes_folder_once_package_is_properly_installed(tmp_path):
    mkdist(tmp_path, "playwright", "1.61.0", {"playwright/__init__.py": True},
           residue=True)
    # 재설치가 끝나 정상 dist-info 가 생긴 상태를 흉내.
    mkdist(tmp_path, "playwright", "1.61.0", {"playwright/__init__.py": True})
    found = A.audit([tmp_path], known={"playwright"})
    residues = [d for d in found if d.kind == "residue"]
    removed = A.clear_residues(residues, [tmp_path])
    assert len(removed) == 1
    assert not (tmp_path / "~laywright-1.61.0.dist-info").exists()
    # 치운 뒤에는 탐지가 깨끗해야 한다(= 복구가 수렴한다).
    assert A.audit([tmp_path], known={"playwright"}) == []


def test_clear_residue_keeps_folder_while_package_is_still_missing(tmp_path):
    # 아직 제대로 안 깔렸으면 이름·버전 단서를 잃지 않도록 남겨 둔다.
    mkdist(tmp_path, "playwright", "1.61.0", {"playwright/__init__.py": True},
           residue=True)
    residues = A.audit([tmp_path], known={"playwright"})
    removed = A.clear_residues(residues, [tmp_path])
    assert removed == []
    assert (tmp_path / "~laywright-1.61.0.dist-info").exists()


def test_heal_clears_residue_so_it_does_not_reinstall_twice(monkeypatch):
    # 회귀 방지: 잔류를 안 치우면 같은 배포를 바퀴마다 다시 깔아 수렴하지 않는다
    # (실제로 playwright 를 두 바퀴 연속 재설치했다).
    monkeypatch.setattr(A, "live_capture", lambda sd: "")
    monkeypatch.setattr(A, "ensure_pip", lambda **kw: "ok")
    cleared = []
    monkeypatch.setattr(A, "clear_residues",
                        lambda ds, dirs=None: [cleared.append(d.name) or d.path for d in ds])
    seq = iter([[A.Damage("playwright", "1.61.0", kind="residue",
                          path="X/~laywright-1.61.0.dist-info")], []])
    rep = A.heal(allowed=None, audit_fn=lambda: next(seq),
                 repair_fn=lambda d: ([x.spec for x in d], []), state_dir=Path("."))
    assert cleared == ["playwright"]
    assert rep.attempted == ["playwright==1.61.0"]      # 한 번만
    assert rep.remaining == []


def test_installed_names_ignores_residue_folders(tmp_path):
    mkdist(tmp_path, "real", "1.0", {"real/__init__.py": True})
    mkdist(tmp_path, "ghosted", "2.0", {"ghosted/__init__.py": True}, residue=True)
    assert A.installed_names([tmp_path]) == {"real"}


# --- 범위 ---------------------------------------------------------------------
def test_requirement_names_strips_versions_markers_and_comments(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text(
        "# comment\n"
        "requests>=2.31          # trailing\n"
        'tomli>=2.0 ; python_version < "3.11"\n'
        "playwright>=1.44,<1.65\n"
        "-r other.txt\n"
        "imageio-ffmpeg>=0.5\n",
        encoding="utf-8")
    assert A.requirement_names(req) == {
        "requests", "tomli", "playwright", "imageio-ffmpeg"}


def test_closure_follows_dependencies_but_not_extras():
    graph = {
        "app": ["lib-core>=1", 'extra-only; extra == "dev"'],
        "lib-core": ["deep"],
        "deep": [],
    }
    got = A.closure({"app"}, requires=lambda n: graph.get(n))
    assert "lib-core" in got and "deep" in got
    assert "extra-only" not in got


def test_in_scope_filters_out_of_scope_distributions():
    ds = [A.Damage("numpy", "2.2.6", 3, 10), A.Damage("torch", "2.5.1", 9, 100)]
    assert [d.name for d in A.in_scope(ds, {"numpy"})] == ["numpy"]
    assert len(A.in_scope(ds, None)) == 2          # scope=all


def test_normalization_matches_dist_info_to_requirement_spelling():
    assert A.norm("python_multipart") == A.norm("python-multipart") == "python-multipart"
    assert A.norm("Pygments") == "pygments"


# --- 복구 ---------------------------------------------------------------------
def test_repair_uses_force_reinstall_no_deps_with_pinned_specs():
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    tried, failed = A.repair([A.Damage("numpy", "2.2.6", 3, 10)], run=runner, py="PY")
    assert tried == ["numpy==2.2.6"] and failed == []
    assert "--force-reinstall" in calls[0] and "--no-deps" in calls[0]
    assert "numpy==2.2.6" in calls[0]


def test_repair_retries_individually_so_one_bad_spec_does_not_block_rest():
    # 받을 수 없는 버전 하나가 배치를 깨도 나머지는 복구돼야 한다.
    def runner(cmd, **kw):
        if "gone==9.9" in cmd and len([c for c in cmd if "==" in c]) > 1:
            return SimpleNamespace(returncode=1)   # 배치 실패
        if "gone==9.9" in cmd:
            return SimpleNamespace(returncode=1)   # 개별도 실패
        return SimpleNamespace(returncode=0)

    tried, failed = A.repair(
        [A.Damage("ok", "1.0", 1, 2), A.Damage("gone", "9.9", 1, 2)],
        run=runner, py="PY")
    assert set(tried) == {"ok==1.0", "gone==9.9"}
    assert failed == ["gone==9.9"]


def test_unverifiable_damage_is_never_sent_to_pip():
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    tried, _ = A.repair([A.Damage("weird", "0.1", kind="unverifiable")],
                        run=runner, py="PY")
    assert tried == [] and calls == []


# --- 라이브 녹화 게이트 -------------------------------------------------------
def test_heal_defers_and_changes_nothing_while_recording(monkeypatch):
    monkeypatch.setattr(A, "live_capture", lambda sd: "1교시 녹화")
    called = []
    rep = A.heal(allowed=None, audit_fn=lambda: [A.Damage("numpy", "2.2.6", 3, 10)],
                 repair_fn=lambda d: (called.append(d), ([], []))[1],
                 state_dir=Path("."))
    assert rep.deferred == "1교시 녹화"
    assert called == []                            # 아무것도 바꾸지 않음


def test_heal_runs_when_no_live_capture(monkeypatch):
    monkeypatch.setattr(A, "live_capture", lambda sd: "")
    monkeypatch.setattr(A, "ensure_pip", lambda **kw: "ok")
    rounds = iter([[A.Damage("numpy", "2.2.6", 3, 10)], []])
    rep = A.heal(allowed=None, audit_fn=lambda: next(rounds),
                 repair_fn=lambda d: (["numpy==2.2.6"], []),
                 state_dir=Path("."))
    assert rep.deferred == "" and rep.attempted == ["numpy==2.2.6"]
    assert rep.remaining == []


# --- 연쇄 반복 ----------------------------------------------------------------
def test_heal_iterates_while_cascades_keep_surfacing(monkeypatch):
    # 실제 사고처럼 바퀴마다 새 손상이 드러나는 상황: 3건 -> 2건 -> 0건.
    monkeypatch.setattr(A, "live_capture", lambda sd: "")
    monkeypatch.setattr(A, "ensure_pip", lambda **kw: "ok")
    seq = iter([
        [A.Damage("a", "1", 5, 9), A.Damage("b", "1", 3, 9), A.Damage("c", "1", 1, 9)],
        [A.Damage("d", "1", 2, 9), A.Damage("e", "1", 1, 9)],
        [],
    ])
    rep = A.heal(allowed=None, rounds=4, audit_fn=lambda: next(seq),
                 repair_fn=lambda d: ([x.spec for x in d], []), state_dir=Path("."))
    assert rep.rounds == 2
    assert rep.remaining == []
    assert "a==1" in rep.attempted and "d==1" in rep.attempted


def test_heal_stops_when_a_round_makes_no_progress(monkeypatch):
    # 같은 손상이 그대로면 무한 반복하지 않는다(네트워크 없음 등).
    monkeypatch.setattr(A, "live_capture", lambda sd: "")
    monkeypatch.setattr(A, "ensure_pip", lambda **kw: "ok")
    stuck = [A.Damage("a", "1", 5, 9)]
    n = {"calls": 0}

    def repair_fn(d):
        n["calls"] += 1
        return ([x.spec for x in d], [x.spec for x in d])

    rep = A.heal(allowed=None, rounds=9, audit_fn=lambda: list(stuck),
                 repair_fn=repair_fn, state_dir=Path("."))
    assert n["calls"] == 1                         # 두 번째 바퀴에서 진전 없음 -> 중단
    assert [d.name for d in rep.remaining] == ["a"]


def test_heal_aborts_when_pip_cannot_be_restored(monkeypatch):
    monkeypatch.setattr(A, "live_capture", lambda sd: "")
    monkeypatch.setattr(A, "ensure_pip", lambda **kw: "failed")
    called = []
    rep = A.heal(allowed=None, audit_fn=lambda: [A.Damage("a", "1", 1, 2)],
                 repair_fn=lambda d: (called.append(d), ([], []))[1],
                 state_dir=Path("."))
    assert rep.pip_state == "failed" and called == []


# --- pip 자체 되살리기 --------------------------------------------------------
def test_ensure_pip_is_noop_when_pip_cli_works():
    rep = A.ensure_pip(py="PY", run=lambda cmd, **kw: SimpleNamespace(returncode=0))
    assert rep == "ok"


def test_ensure_pip_restores_from_bundled_wheel_when_cli_is_broken(tmp_path, monkeypatch):
    # pip CLI 가 죽은 상태를 흉내: 첫 확인 실패 -> wheel 추출 -> 재확인 성공.
    import zipfile

    whl = tmp_path / "ensurepip" / "_bundled" / "pip-23.0.1-py3-none-any.whl"
    whl.parent.mkdir(parents=True)
    with zipfile.ZipFile(whl, "w") as z:
        z.writestr("pip/__init__.py", "# restored\n")
        z.writestr("pip-23.0.1.dist-info/RECORD", "pip/__init__.py,,\n")

    target = tmp_path / "site"
    (target / "pip").mkdir(parents=True)
    (target / "pip" / "broken.py").write_text("x", encoding="utf-8")

    class FakeEnsurepip:
        __file__ = str(whl.parent.parent / "__init__.py")

    monkeypatch.setitem(__import__("sys").modules, "ensurepip", FakeEnsurepip)
    calls = {"n": 0}

    def runner(cmd, **kw):
        calls["n"] += 1
        return SimpleNamespace(returncode=1 if calls["n"] == 1 else 0)

    state = A.ensure_pip(py="PY", run=runner, purelib=target)
    assert state == "restored"
    assert (target / "pip" / "__init__.py").read_text(encoding="utf-8").strip() == "# restored"
    assert not (target / "pip" / "broken.py").exists()   # 깨진 pip 를 치웠는지


def test_ensure_pip_reports_no_bundle_when_wheel_is_absent(tmp_path, monkeypatch):
    class FakeEnsurepip:
        __file__ = str(tmp_path / "nowhere" / "__init__.py")

    monkeypatch.setitem(__import__("sys").modules, "ensurepip", FakeEnsurepip)
    state = A.ensure_pip(py="PY", run=lambda cmd, **kw: SimpleNamespace(returncode=1))
    assert state == "no-bundle"


# --- CLI ----------------------------------------------------------------------
def test_main_rc0_and_quiet_when_nothing_damaged(monkeypatch, capsys):
    monkeypatch.setattr(A, "audit", lambda **kw: [])
    monkeypatch.setattr(A, "_resolve_scope", lambda s, r: None)
    assert A.main(argv=[]) == 0
    assert "손상 없음" in capsys.readouterr().out


def test_main_rc1_lists_damage_without_heal(monkeypatch, capsys):
    monkeypatch.setattr(A, "audit", lambda **kw: [A.Damage("numpy", "2.2.6", 3, 1516)])
    monkeypatch.setattr(A, "_resolve_scope", lambda s, r: None)
    assert A.main(argv=[]) == 1
    out = capsys.readouterr().out
    assert "numpy" in out and "2.2.6" in out and "3/1516" in out


def test_main_reports_deferral_during_recording(monkeypatch, capsys):
    monkeypatch.setattr(A, "_resolve_scope", lambda s, r: None)
    monkeypatch.setattr(A, "heal", lambda **kw: A.HealReport(deferred="2교시 녹화"))
    assert A.main(argv=["--heal"]) == 1
    assert "미룹니다" in capsys.readouterr().out


def test_main_hints_ignore_installed_for_record_less_distributions(monkeypatch, capsys):
    # pip 는 RECORD 가 없으면 언인스톨을 못 해 --force-reinstall 이 실패한다
    # ("Cannot uninstall X, RECORD file not found"). 탈출구를 안내해야 한다.
    monkeypatch.setattr(A, "audit",
                        lambda **kw: [A.Damage("pyside6-addons", "6.11.2",
                                               kind="unverifiable", detail="RECORD 없음")])
    monkeypatch.setattr(A, "_resolve_scope", lambda s, r: None)
    A.main(argv=[])
    out = capsys.readouterr().out
    assert "--ignore-installed" in out and "pyside6-addons==6.11.2" in out


def test_main_json_is_machine_readable(monkeypatch, capsys):
    import json
    monkeypatch.setattr(A, "audit", lambda **kw: [A.Damage("numpy", "2.2.6", 3, 10)])
    monkeypatch.setattr(A, "_resolve_scope", lambda s, r: None)
    A.main(argv=["--json"])
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["name"] == "numpy" and rows[0]["missing"] == 3
