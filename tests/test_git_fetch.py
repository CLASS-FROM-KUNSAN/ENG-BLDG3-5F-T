"""git 복구(자동 업데이트의 필수 도구): 찾기 → 공식 MinGit zip(해시 확인) → 바꿔 끼우기(롤백).

git 프로그램이 지워졌을 때 조용히(관리자·창 없이) 복구하는 로직. 실제 다운로드는 안 하고
가짜 opener/zip 으로 결정 로직만 봅니다(리눅스 CI 에서도 돕니다)."""

from __future__ import annotations

import hashlib
import io
import types
import zipfile

import pytest

from syncnote import git_fetch as G


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _pin(monkeypatch, data: bytes):
    monkeypatch.setattr(G, "GIT_SHA256", hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(G, "GIT_SIZE", len(data))


def _run(ok_paths: set[str]):
    def run(cmd, **k):
        good = any(p in str(cmd[0]) for p in ok_paths)           # 빈 set = 실행 안 됨
        return types.SimpleNamespace(returncode=0 if good else 1,
                                     stdout="git version 2.56.1.windows.2" if good else "",
                                     stderr="")
    return run


# -- 찾기 -------------------------------------------------------------------
def test_candidates_cover_env_tools_datadir_and_winget(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tools" / "git" / "cmd").mkdir(parents=True)
    (repo / "tools" / "git" / "cmd" / "git.exe").write_bytes(b"x")
    data = tmp_path / "data"
    (data / "tools" / "git" / "cmd").mkdir(parents=True)
    (data / "tools" / "git" / "cmd" / "git.exe").write_bytes(b"x")
    env = {"GIT": r"C:\custom\git.exe", "LOCALAPPDATA": str(tmp_path / "LA")}
    cands = [str(p) for p in G.candidates(root=repo, data_dir=data, env=env, which=lambda _n: None)]
    assert cands[0] == r"C:\custom\git.exe"                       # 환경변수 우선
    assert any("repo" in c and c.endswith("git.exe") for c in cands)
    assert any(str(data) in c for c in cands)                    # 데이터 폴더도 봄


def test_existing_git_is_used_without_installing(tmp_path, monkeypatch):
    git_exe = tmp_path / "tools" / "git" / "cmd" / "git.exe"
    git_exe.parent.mkdir(parents=True)
    git_exe.write_bytes(b"x")
    r = G.install(tmp_path / "tools", root=tmp_path, run=_run({"git.exe"}),
                  which=lambda _n: None, env={}, platform="win32", say=lambda _m: None)
    assert r.ok and r.git.endswith("git.exe")
    assert [s for s, _ in r.tried] == ["찾기"]                   # 설치 단계로 안 감


def test_other_os_gets_the_install_command(tmp_path):
    r = G.install(tmp_path / "tools", root=tmp_path, which=lambda _n: None, env={},
                  platform="linux", say=lambda _m: None)
    assert not r.ok and any("apt" in what for _s, what in r.tried)


# -- 복구(MinGit zip) -------------------------------------------------------
def test_missing_git_recovered_from_pinned_mingit(tmp_path, monkeypatch):
    data = _zip({"cmd/git.exe": b"EXE", "mingw64/bin/git.exe": b"EXE2", "etc/x": b"c"})
    _pin(monkeypatch, data)
    tools = tmp_path / "tools"
    r = G.install(tools, root=tmp_path, run=_run({"git.exe"}), which=lambda _n: None,
                  opener=lambda url: Resp(data), env={}, platform="win32", say=lambda _m: None)
    assert r.ok, r.tried
    assert (tools / "git" / "cmd" / "git.exe").exists()          # cmd\git.exe 로 자리잡음
    assert [s for s, _ in r.tried] == ["찾기", "MinGit zip"]


def test_hash_mismatch_is_refused_and_old_git_kept(tmp_path, monkeypatch):
    good = _zip({"cmd/git.exe": b"EXE"})
    _pin(monkeypatch, good)
    tools = tmp_path / "tools"
    (tools / "git").mkdir(parents=True)
    (tools / "git" / "keep.txt").write_text("old", encoding="utf-8")              # 쓰던 git(지키기)
    evil = _zip({"cmd/git.exe": b"EVL"})                         # 같은 크기, 다른 내용 -> SHA 불일치
    with pytest.raises(OSError, match="SHA-256"):
        G.install_zip(tools, opener=lambda url: Resp(evil), run=_run({"git.exe"}),
                      say=lambda _m: None)
    assert (tools / "git" / "keep.txt").exists()                # 롤백 — 그대로


def test_unrunnable_download_rolls_back(tmp_path, monkeypatch):
    data = _zip({"cmd/git.exe": b"EXE"})
    _pin(monkeypatch, data)
    tools = tmp_path / "tools"
    (tools / "git").mkdir(parents=True)
    (tools / "git" / "keep.txt").write_text("old", encoding="utf-8")
    with pytest.raises(OSError, match="실행되지 않습니다"):
        G.install_zip(tools, opener=lambda url: Resp(data), run=_run(set()), say=lambda _m: None)
    assert (tools / "git" / "keep.txt").exists()


def test_extract_prefers_cmd_git(tmp_path):
    z = tmp_path / "a.zip"
    z.write_bytes(_zip({"mingw64/bin/git.exe": b"x", "cmd/git.exe": b"y"}))
    exe = G.extract(z, tmp_path / "new")
    assert exe.parent.name == "cmd"                             # cmd\git.exe 우선


def test_zip_slip_is_refused(tmp_path):
    z = tmp_path / "a.zip"
    z.write_bytes(_zip({"../evil/git.exe": b"x"}))
    with pytest.raises(OSError, match="바깥"):
        G.extract(z, tmp_path / "new")


@pytest.mark.parametrize("url,ok", [
    ("https://github.com/git-for-windows/git/releases/download/v1/MinGit.zip", True),
    ("https://objects.githubusercontent.com/x/MinGit.zip", True),
    ("http://github.com/x/MinGit.zip", False),                  # https 만
    ("https://evil.example/github.com/x.zip", False),
    ("https://github.com.evil.example/x.zip", False),
    ("https://sourceforge.net/x.zip", False),
])
def test_only_github_over_https(url, ok):
    assert G.host_ok(url) is ok


def test_ensure_git_returns_existing_path(tmp_path):
    git_exe = tmp_path / "tools" / "git" / "cmd" / "git.exe"
    git_exe.parent.mkdir(parents=True)
    git_exe.write_bytes(b"x")
    got = G.ensure_git(data_dir=tmp_path, root=tmp_path, run=_run({"git.exe"}),
                       which=lambda _n: None, env={}, platform="win32", say=lambda _m: None)
    assert got and got.endswith("git.exe")


# -- updater 통합: git 이 지워졌으면 resolve_git 이 복구 경로를 심고 git() 이 그걸 씀 ----
def test_updater_resolve_git_uses_recovery(monkeypatch, tmp_path):
    from syncnote import updater
    orig = updater._GIT_EXE
    try:
        monkeypatch.setattr("syncnote.git_fetch.ensure_git",
                            lambda **k: r"C:\mingit\cmd\git.exe")
        exe = updater.resolve_git(tmp_path, data_dir=tmp_path)
        assert exe == r"C:\mingit\cmd\git.exe" and exe == updater._GIT_EXE
        seen = {}
        monkeypatch.setattr(updater.subprocess, "run",
                            lambda cmd, **k: seen.update(cmd=list(cmd))
                            or types.SimpleNamespace(returncode=0, stdout="", stderr=""))
        updater.git(tmp_path, "status")
        assert seen["cmd"][0] == r"C:\mingit\cmd\git.exe"       # 복구한 git 으로 호출
    finally:
        updater._GIT_EXE = orig


# -- 둘째 소스: MinGit zip 이 실패(404/해시 드리프트)하면 winget 으로 폴백 --------
def test_winget_args_carry_force_to_break_through_orphaned_registry():
    """레지스트리 고아 상태(Git.Git 이 '설치됨' 인데 폴더 삭제)에서 재설치를 뚫기 위해 --force
    가 들어가 있어야 한다. ffmpeg_fetch 와 같은 패턴."""
    from syncnote import git_fetch as G
    assert "--force" in G.WINGET_ARGS


def test_mingit_fails_then_winget_second_source(tmp_path):
    _p = _pin  # noqa: F841 (가독성)
    # install_zip 이 실패하도록, opener 가 핀과 다른 크기의 zip 을 돌려줌(크기 불일치 -> download 예외)
    pinned = _zip({"cmd/git.exe": b"EXE"})
    import hashlib as _h
    tools = tmp_path / "tools"
    wglink = tmp_path / "LA" / "Microsoft" / "WinGet" / "Links"

    def fake_run(cmd, **k):
        if "install" in cmd:                                    # winget install -> git 이 '생김'
            wglink.mkdir(parents=True, exist_ok=True)
            (wglink / "git.exe").write_bytes(b"g")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="git version 2.56.1", stderr="")  # works()

    def fake_which(name):
        return str(tmp_path / "winget.exe") if name == "winget" else None

    def bad_opener(url):
        return Resp(_zip({"cmd/git.exe": b"TOTALLY-DIFFERENT-LONGER"}))   # 크기/해시 불일치

    import syncnote.git_fetch as M
    orig_sha, orig_size = M.GIT_SHA256, M.GIT_SIZE
    M.GIT_SHA256, M.GIT_SIZE = _h.sha256(pinned).hexdigest(), len(pinned)
    try:
        r = M.install(tools, root=tmp_path, run=fake_run, which=fake_which, opener=bad_opener,
                      env={"LOCALAPPDATA": str(tmp_path / "LA")}, platform="win32",
                      say=lambda _m: None)
    finally:
        M.GIT_SHA256, M.GIT_SIZE = orig_sha, orig_size
    assert r.ok, r.tried
    assert [s for s, _ in r.tried] == ["찾기", "MinGit zip", "winget"]   # zip 실패 -> winget 성공


# -- git PATH 가시성: 받아 둔 번들 git 을 이 프로세스 PATH 에 올림(다운로드 안 함) ----
def test_on_path_noop_when_system_git_present():
    env = {"PATH": r"C:\sys"}
    got = G.on_path(which=lambda n: r"C:\sys\git.exe" if n == "git" else None, env=env)
    assert got.endswith("git.exe") and env["PATH"] == r"C:\sys"          # 안 건드림


def test_on_path_adds_bundled_git_dir(tmp_path):
    gdir = tmp_path / "tools" / "git" / "cmd"
    gdir.mkdir(parents=True)
    (gdir / "git.exe").write_bytes(b"g")
    env = {"PATH": r"C:\sys"}
    got = G.on_path(data_dir=tmp_path, root=tmp_path, which=lambda _n: None, env=env)
    assert got and got.endswith("git.exe")
    assert str(gdir).lower() in env["PATH"].lower()                      # PATH 앞에 붙음
    before = env["PATH"]
    G.on_path(data_dir=tmp_path, root=tmp_path, which=lambda _n: None, env=env)
    assert env["PATH"] == before                                        # 멱등(중복 안 붙음)
