"""Alfred 관리 창(PySide6) — Alfred 클라우드 녹화 운영 루프를 버튼으로.

scripts/alfred_admin.bat 로 실행합니다(관리자 권한 원칙, best-effort). 모든 동작은 이미 있는
`python -m syncnote.alfred <명령>` 을 **하위프로세스**로 돌리고 출력은 로그창에 실시간 표시합니다
(login=Chrome/Playwright, record=ffmpeg 처럼 장시간·취소 가능해야 하므로 인프로세스가 아님).

PySide6 는 run() 안에서만 import 합니다 — 아래 순수 헬퍼(명령 조립·환경)는 Qt 없이 테스트됩니다.
시크릿 값은 창에 뜨지 않습니다(session-secret/gh 가 stdin 처리). 신원 ID 는 verify-session 이 마스킹.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

WORKFLOW_FILE = "alfred-cloud-capture.yml"


def repo_root() -> Path:
    """레포 루트 = src/syncnote/alfred/admin_gui.py 에서 3단계 위."""
    return Path(__file__).resolve().parents[3]


def child_env(repo: Path | None = None) -> dict[str, str]:
    """하위프로세스 환경 — PYTHONPATH=src(설치 안 함), UTF-8 강제(cp949 캡처 깨짐 방지)."""
    repo = Path(repo) if repo else repo_root()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo / "src")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def alfred_base(config: str | None = None) -> list[str]:
    argv = [sys.executable, "-m", "syncnote.alfred"]
    if config:
        argv += ["--config", str(config)]
    return argv


def alfred_argv(action: str, *, config: str | None = None, state: str | None = None,
                copy_profile: bool = False, chrome_profile: str = "Default",
                wait: float | int | None = None, expect_account: str = "",
                expect_device: str = "", minutes: float | int | None = None,
                repo: str = "", dry_run: bool = False) -> list[str]:
    """`python -m syncnote.alfred <action>` 인자 목록을 액션별로 조립."""
    argv = alfred_base(config)
    if action == "doctor":
        argv += ["doctor"]
    elif action == "login":
        argv += ["login", "--real-chrome"]
        if copy_profile:
            argv += ["--copy-profile"]
        if chrome_profile and chrome_profile != "Default":
            argv += ["--chrome-profile", chrome_profile]
        if wait:
            argv += ["--wait", str(wait)]
    elif action == "verify-session":
        argv += ["verify-session"]
        if state:
            argv += ["--state", str(state)]
        if expect_account:
            argv += ["--expect-account", expect_account]
        if expect_device:
            argv += ["--expect-device", expect_device]
    elif action == "view":
        argv += ["view", "--headful"]
        if state:
            argv += ["--state", str(state)]
        if minutes:
            argv += ["--minutes", str(minutes)]
        if expect_account:
            argv += ["--expect-account", expect_account]
        if expect_device:
            argv += ["--expect-device", expect_device]
    elif action == "session-secret":
        argv += ["session-secret", "--set"]
        if repo:
            argv += ["--repo", repo]
    elif action == "upload":
        argv += ["upload"]
        if dry_run:
            argv += ["--dry-run"]
    else:
        raise ValueError(f"알 수 없는 액션: {action}")
    return argv


def timetable_edit_argv() -> list[str]:
    """설정 편집기(시간표 편집기) — [alfred] 필수 설정도 여기서 채웁니다."""
    return [sys.executable, "-m", "syncnote", "timetable", "edit"]


def gh_workflow_argv(repo: str, minutes: float | int, dry_run: bool) -> list[str]:
    """클라우드 녹화 워크플로 수동 실행(gh)."""
    return ["gh", "workflow", "run", WORKFLOW_FILE, "--repo", repo,
            "-f", f"minutes={minutes}", "-f", f"dry_run={'true' if dry_run else 'false'}"]


def required_missing(ac) -> list[str]:
    """enabled=true 인데 비어 있는 신원 필수값 이름(경고용). 둘 다 있으면 빈 목록."""
    if not getattr(ac, "enabled", False):
        return []
    return [n for n, v in (("expect_account", getattr(ac, "expect_account", "")),
                           ("expect_device", getattr(ac, "expect_device", ""))) if not v]


def _load_config(config_path: str | None):
    """(ac, session_path, repo, config_display, data_dir) 를 돌려줌 — 관대 로드."""
    from .. import config as _config
    from ..paths import Layout
    from .config import AlfredConfig
    cfg = _config.load(config_path, lenient=True)
    layout = Layout(cfg.data_dir)
    ac = AlfredConfig.from_cfg(cfg)
    session_path = Path(layout.state) / "alfred_session.json"
    repo = f"{ac.owner}/{ac.repo}" if ac.owner and ac.repo else ""
    cfg_display = str(config_path) if config_path else "(기본 config.toml)"
    return ac, session_path, repo, cfg_display, str(cfg.data_dir)


def run(config_path: str | None = None, *, _exec: bool = True) -> int:  # noqa: C901, PLR0915
    # 단일 창 조립(_exec=False 는 테스트 스모크 — 창만 만들고 반환)
    from PySide6.QtCore import QProcess, Qt
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QGridLayout,
        QGroupBox,
        QLabel,
        QLineEdit,
        QMainWindow,
        QPlainTextEdit,
        QPushButton,
        QSpinBox,
        QVBoxLayout,
        QWidget,
    )

    ac, session_path, repo, cfg_display, data_dir = _load_config(config_path)
    env = child_env()

    class Window(QMainWindow):
        def __init__(self) -> None:
            super().__init__()
            self.setWindowTitle("Alfred 관리 도구")
            self.resize(860, 640)
            self.proc: QProcess | None = None
            central = QWidget()
            self.setCentralWidget(central)
            root = QVBoxLayout(central)

            # 상단 정보 + 필수 경고 배너
            info = QLabel(
                f"설정: {cfg_display}\n"
                f"세션: {session_path}  ({'있음' if session_path.exists() else '없음 — 먼저 로그인'})\n"
                f"레포: {repo or '(미설정)'}    데이터: {data_dir}")
            info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            root.addWidget(info)
            miss = required_missing(ac)
            if miss:
                banner = QLabel("필수 Alfred 설정이 비어 있습니다: alfred."
                                + ", alfred.".join(miss)
                                + "\n→ [설정 편집기 열기] 로 채우세요(엉뚱한 카메라 수집 방지 게이트).")
                banner.setStyleSheet("color:#b00; font-weight:bold;")
                banner.setWordWrap(True)
                root.addWidget(banner)

            # 로그인 옵션
            opt = QGroupBox("로그인(세션 저장) 옵션")
            og = QGridLayout(opt)
            self.copy_cb = QCheckBox("Chrome 안 닫고(프로필 복사)")
            self.copy_cb.setChecked(True)
            self.profile_edit = QLineEdit("Default")
            self.wait_spin = QSpinBox()
            self.wait_spin.setRange(10, 600)
            self.wait_spin.setValue(45)
            og.addWidget(self.copy_cb, 0, 0, 1, 2)
            og.addWidget(QLabel("Chrome 프로필"), 1, 0)
            og.addWidget(self.profile_edit, 1, 1)
            og.addWidget(QLabel("로그인 대기(초)"), 2, 0)
            og.addWidget(self.wait_spin, 2, 1)
            root.addWidget(opt)

            # 신원 기대값(선택 입력 — 비우면 config/env 사용)
            idn = QGroupBox("신원(비우면 설정/환경변수 사용)")
            ig = QGridLayout(idn)
            self.acc_edit = QLineEdit(ac.expect_account)
            self.dev_edit = QLineEdit(ac.expect_device)
            ig.addWidget(QLabel("expect-account"), 0, 0)
            ig.addWidget(self.acc_edit, 0, 1)
            ig.addWidget(QLabel("expect-device"), 1, 0)
            ig.addWidget(self.dev_edit, 1, 1)
            root.addWidget(idn)

            # 클라우드 녹화 옵션
            cl = QGroupBox("클라우드 녹화 실행(gh workflow)")
            cg = QGridLayout(cl)
            self.min_spin = QSpinBox()
            self.min_spin.setRange(1, 350)
            self.min_spin.setValue(2)
            self.dry_cb = QCheckBox("dry-run(업로드 안 함)")
            self.dry_cb.setChecked(True)
            cg.addWidget(QLabel("녹화 길이(분)"), 0, 0)
            cg.addWidget(self.min_spin, 0, 1)
            cg.addWidget(self.dry_cb, 0, 2)
            root.addWidget(cl)

            # 액션 버튼
            self.buttons: list[QPushButton] = []
            grid = QGridLayout()
            specs = [
                ("점검(doctor)", self.on_doctor),
                ("로그인·세션 저장", self.on_login),
                ("세션 점검(verify)", self.on_verify),
                ("라이브뷰 열기", self.on_view),
                ("시크릿 업로드", self.on_secret),
                ("조각 업로드", self.on_upload),
                ("클라우드 녹화 실행", self.on_cloud),
                ("설정 편집기 열기", self.on_settings),
                ("세션 폴더 열기", self.on_folder),
            ]
            for i, (label, cb) in enumerate(specs):
                b = QPushButton(label)
                b.clicked.connect(cb)
                grid.addWidget(b, i // 3, i % 3)
                self.buttons.append(b)
            self.stop_btn = QPushButton("중지")
            self.stop_btn.clicked.connect(self.on_stop)
            self.stop_btn.setEnabled(False)
            grid.addWidget(self.stop_btn, (len(specs) + 2) // 3, 2)
            root.addLayout(grid)

            # 로그창
            self.log = QPlainTextEdit()
            self.log.setReadOnly(True)
            self.log.setFont(QFont("Consolas"))
            root.addWidget(self.log, 1)

        # -- 실행 보조 ---------------------------------------------------
        def append(self, text: str) -> None:
            self.log.appendPlainText(text.rstrip("\n"))

        def _start(self, argv: list[str]) -> None:
            if self.proc is not None:
                self.append("[관리] 이미 실행 중입니다. 중지 후 다시.")
                return
            self.append("[관리] 실행: " + " ".join(argv))
            proc = QProcess(self)
            proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
            penv = proc.processEnvironment()
            for k, v in env.items():
                penv.insert(k, v)
            proc.setProcessEnvironment(penv)
            proc.readyReadStandardOutput.connect(
                lambda: self.append(bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")))
            proc.finished.connect(self._finished)
            proc.errorOccurred.connect(self._errored)
            self.proc = proc
            for b in self.buttons:
                b.setEnabled(False)
            self.stop_btn.setEnabled(True)
            proc.start(argv[0], argv[1:])

        def _finished(self, code: int, _status) -> None:
            self.append(f"[관리] 종료 코드 {code}")
            self._reset()

        def _errored(self, _err) -> None:
            p = self.proc
            if p is not None:
                self.append("[관리] 실행 실패: " + p.errorString()
                            + " (gh/도구가 설치돼 있는지 확인)")
            self._reset()

        def _reset(self) -> None:
            self.proc = None
            for b in self.buttons:
                b.setEnabled(True)
            self.stop_btn.setEnabled(False)

        def on_stop(self) -> None:
            if self.proc is not None:
                self.append("[관리] 중지 요청...")
                self.proc.kill()

        # -- 버튼 핸들러 -------------------------------------------------
        def _av(self, action: str, **kw) -> list[str]:
            return alfred_argv(action, config=config_path, state=str(session_path), **kw)

        def on_doctor(self) -> None:
            self._start(self._av("doctor"))

        def on_login(self) -> None:
            self._start(self._av("login", copy_profile=self.copy_cb.isChecked(),
                                  chrome_profile=self.profile_edit.text().strip() or "Default",
                                  wait=self.wait_spin.value()))

        def on_verify(self) -> None:
            self._start(self._av("verify-session",
                                  expect_account=self.acc_edit.text().strip(),
                                  expect_device=self.dev_edit.text().strip()))

        def on_view(self) -> None:
            self._start(self._av("view", minutes=1,
                                  expect_account=self.acc_edit.text().strip(),
                                  expect_device=self.dev_edit.text().strip()))

        def on_secret(self) -> None:
            if not repo:
                self.append("[관리] 레포가 설정되지 않았습니다(alfred.owner/repo 또는 github).")
                return
            self._start(self._av("session-secret", repo=repo))

        def on_upload(self) -> None:
            self._start(self._av("upload", dry_run=self.dry_cb.isChecked()))

        def on_cloud(self) -> None:
            if not repo:
                self.append("[관리] 레포가 설정되지 않아 워크플로를 실행할 수 없습니다.")
                return
            self._start(gh_workflow_argv(repo, self.min_spin.value(), self.dry_cb.isChecked()))

        def on_settings(self) -> None:
            self._start(timetable_edit_argv())

        def on_folder(self) -> None:
            folder = session_path.parent
            folder.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(str(folder))  # noqa: S606 — Windows 탐색기로 폴더 열기
            else:
                self.append(f"[관리] 폴더: {folder}")

    app = QApplication.instance() or QApplication(sys.argv)
    win = Window()
    win.show()
    if not _exec:
        return 0
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run())
