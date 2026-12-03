"""Alfred 관리 창(PySide6) — Alfred 클라우드 녹화 운영 루프를 버튼으로.

scripts/alfred_admin.bat 로 실행합니다(관리자 권한 원칙, best-effort). 모든 동작은 이미 있는
`python -m syncnote.alfred <명령>` 을 **하위프로세스**로 돌리고 출력은 로그창에 실시간 표시합니다
(login=Chrome/Playwright, record=ffmpeg 처럼 장시간·취소 가능해야 하므로 인프로세스가 아님).

PySide6 는 run() 안에서만 import 합니다 — 아래 순수 헬퍼(명령 조립·환경)는 Qt 없이 테스트됩니다.
시크릿 값은 창에 뜨지 않습니다(session-secret/gh 가 stdin 처리). 신원 ID 는 verify-session 이 마스킹.

UX: 운영 순서를 따르는 단계(Step) 카드 + 시각적 계층(주요/보조/위험) + 실시간 상태·타임스탬프
로그 + 위험 동작 확인창 + 툴팁.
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


PRIMARY_QSS = """
QPushButton#primary {
    background:#2563eb; color:white; border:none; border-radius:6px;
    padding:9px 14px; font-weight:bold;
}
QPushButton#primary:hover { background:#1d4ed8; }
QPushButton#primary:disabled { background:#334155; color:#94a3b8; }
QPushButton#danger {
    background:#7c2d12; color:#fed7aa; border:1px solid #c2410c; border-radius:6px;
    padding:9px 14px; font-weight:bold;
}
QPushButton#danger:hover { background:#9a3412; }
QPushButton#danger:disabled { background:#334155; color:#94a3b8; border-color:#475569; }
QPushButton#ghost {
    background:transparent; color:#cbd5e1; border:1px solid #475569; border-radius:6px;
    padding:7px 10px;
}
QPushButton#ghost:hover { background:#1e293b; }
QGroupBox { border:1px solid #334155; border-radius:8px; margin-top:10px; padding:8px; }
QGroupBox::title { subcontrol-origin:margin; left:10px; padding:0 4px; color:#93c5fd; }
#pill { border-radius:10px; padding:3px 10px; font-weight:bold; }
#hint { color:#94a3b8; }
"""


def run(config_path: str | None = None, *, _exec: bool = True) -> int:  # noqa: C901, PLR0915
    # 단일 창 조립(_exec=False 는 테스트 스모크 — 창만 만들고 반환)
    import time

    from PySide6.QtCore import QProcess, Qt
    from PySide6.QtGui import QFont, QGuiApplication
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QGridLayout,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMainWindow,
        QMessageBox,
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
            self.setMinimumSize(760, 640)
            self.resize(900, 780)
            self.setStyleSheet(PRIMARY_QSS)
            self.proc: QProcess | None = None
            self.started_at = 0.0
            self.action_buttons: list[QPushButton] = []
            central = QWidget()
            self.setCentralWidget(central)
            root = QVBoxLayout(central)
            root.setContentsMargins(14, 12, 14, 10)
            root.setSpacing(9)

            # --- 헤더: 제목 + 상태 pill ---
            head = QHBoxLayout()
            title = QLabel("Alfred 관리 도구")
            tf = title.font()
            tf.setPointSize(tf.pointSize() + 4)
            tf.setBold(True)
            title.setFont(tf)
            head.addWidget(title)
            head.addStretch(1)
            self.pill = QLabel()
            self.pill.setObjectName("pill")
            head.addWidget(self.pill)
            root.addLayout(head)

            # --- 정보 / 세션 상태 ---
            exists = session_path.exists()
            info = QLabel(f"레포 {repo or '(미설정)'}   ·   설정 {cfg_display}   ·   데이터 {data_dir}")
            info.setObjectName("hint")
            info.setWordWrap(True)
            root.addWidget(info)
            sess = QLabel(f"세션 파일  {session_path}")
            sess.setObjectName("hint")
            sess.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            root.addWidget(sess)
            state = QLabel("● 세션 있음 — 바로 점검 · 업로드 가능" if exists
                           else "● 세션 없음 — 먼저 1단계 ‘로그인 · 세션 저장’")
            state.setStyleSheet("color:%s; font-weight:bold;"
                                % ("#86efac" if exists else "#fca5a5"))
            root.addWidget(state)

            miss = required_missing(ac)
            if miss:
                banner = QLabel("⚠ 필수 Alfred 설정이 비어 있습니다: alfred."
                                + ", alfred.".join(miss)
                                + "   →   아래 ‘설정 편집기’로 채우세요(엉뚱한 카메라 수집 방지).")
                banner.setStyleSheet("background:#7f1d1d; color:#fecaca; "
                                     "border-radius:6px; padding:8px;")
                banner.setWordWrap(True)
                root.addWidget(banner)

            # --- 1단계: 로그인 · 세션 저장 ---
            s1 = QGroupBox("1단계 · 로그인 · 세션 저장")
            g1 = QGridLayout(s1)
            self.copy_cb = QCheckBox("Chrome 안 닫고(프로필 복사)")
            self.copy_cb.setChecked(True)
            self.copy_cb.setToolTip("켜짐: 실행 중인 Chrome 을 닫지 않고 프로필을 복사해 세션을 가져옵니다.\n"
                                    "꺼짐: Chrome 을 완전히 닫고 실제 프로필을 직접 엽니다(가장 확실).")
            self.profile_edit = QLineEdit("Default")
            self.profile_edit.setToolTip("Chrome 서브프로필 이름(보통 Default).")
            self.wait_spin = QSpinBox()
            self.wait_spin.setRange(10, 600)
            self.wait_spin.setValue(45)
            self.wait_spin.setSuffix(" 초")
            self.wait_spin.setToolTip("브라우저를 띄우고 이 시간 뒤 세션을 자동 저장합니다.\n"
                                      "그 안에 카메라 라이브뷰가 보이게 하세요.")
            g1.addWidget(self.copy_cb, 0, 0, 1, 2)
            g1.addWidget(QLabel("Chrome 프로필"), 1, 0)
            g1.addWidget(self.profile_edit, 1, 1)
            g1.addWidget(QLabel("로그인 대기"), 2, 0)
            g1.addWidget(self.wait_spin, 2, 1)
            g1.addWidget(self._primary("▶  로그인 · 세션 저장", self.on_login,
                         "창 브라우저로 alfred.camera 를 열고, 지정 대기시간 뒤 세션을 저장합니다."),
                         0, 2, 3, 1)
            g1.setColumnStretch(1, 1)
            root.addWidget(s1)

            # --- 2단계: 세션 점검(신원 게이트) ---
            s2 = QGroupBox("2단계 · 세션 점검(신원 게이트)")
            g2 = QGridLayout(s2)
            self.acc_edit = QLineEdit(ac.expect_account)
            self.acc_edit.setPlaceholderText("비우면 설정/환경변수 값 사용")
            self.acc_edit.setToolTip("기대 Alfred 계정: 로그인 email 또는 appUserId. 세션과 정확히 같아야 통과.")
            self.dev_edit = QLineEdit(ac.expect_device)
            self.dev_edit.setPlaceholderText("비우면 설정/환경변수 값 사용")
            self.dev_edit.setToolTip("기대 기기 리소스 ID(ac.viewer.device.resource). 정확히 같아야 통과.")
            g2.addWidget(QLabel("expect-account"), 0, 0)
            g2.addWidget(self.acc_edit, 0, 1)
            g2.addWidget(QLabel("expect-device"), 1, 0)
            g2.addWidget(self.dev_edit, 1, 1)
            g2.addWidget(self._primary("▶  세션 점검", self.on_verify,
                         "저장된 세션이 지정한 계정/기기인지 정확 일치로 검증합니다(ID 는 마스킹)."),
                         0, 2, 2, 1)
            g2.setColumnStretch(1, 1)
            root.addWidget(s2)

            # --- 3단계: 시크릿 업로드(외부 전송 — 위험색) ---
            s3 = QGroupBox("3단계 · 세션을 GitHub 시크릿으로")
            h3 = QHBoxLayout(s3)
            t3 = QLabel("저장한 세션을 base64 로 ALFRED_SESSION_B64 시크릿에 올립니다(값은 창에 안 보임).")
            t3.setObjectName("hint")
            t3.setWordWrap(True)
            h3.addWidget(t3, 1)
            h3.addWidget(self._danger("↥  시크릿 업로드", self.on_secret,
                         "gh 로 세션 시크릿을 설정합니다(외부 전송 — 확인 후 실행)."))
            root.addWidget(s3)

            # --- 4단계: 클라우드 녹화 실행(외부 — 위험색) ---
            s4 = QGroupBox("4단계 · 클라우드 녹화 실행(gh workflow)")
            g4 = QGridLayout(s4)
            self.min_spin = QSpinBox()
            self.min_spin.setRange(1, 350)
            self.min_spin.setValue(2)
            self.min_spin.setSuffix(" 분")
            self.dry_cb = QCheckBox("dry-run(업로드 안 함)")
            self.dry_cb.setChecked(True)
            self.dry_cb.setToolTip("켜짐: 녹화만(릴리스 업로드 안 함).  꺼짐: 실제 업로드.")
            g4.addWidget(QLabel("녹화 길이"), 0, 0)
            g4.addWidget(self.min_spin, 0, 1)
            g4.addWidget(self.dry_cb, 0, 2)
            g4.addWidget(self._danger("☁  클라우드 녹화 실행", self.on_cloud,
                         "GitHub Actions 워크플로를 수동 실행합니다."), 0, 3)
            g4.setColumnStretch(1, 1)
            root.addWidget(s4)

            # --- 보조 동작 ---
            util = QHBoxLayout()
            for label, slot, tip in (
                ("점검(doctor)", self.on_doctor, "Alfred 설정·전제조건을 점검합니다."),
                ("라이브뷰", self.on_view, "저장된 세션으로 라이브뷰를 잠깐 엽니다(로컬 확인)."),
                ("조각 업로드", self.on_upload, "쌓인 녹화 조각을 릴리스로 올립니다(dry-run 반영)."),
                ("설정 편집기", self.on_settings, "config.toml 설정 편집기(필수 Alfred 설정 포함)를 엽니다."),
                ("세션 폴더", self.on_folder, "세션 파일이 있는 폴더를 탐색기로 엽니다."),
            ):
                util.addWidget(self._ghost(label, slot, tip))
            root.addLayout(util)

            # --- 로그 툴바 + 로그창 ---
            bar = QHBoxLayout()
            bar.addWidget(QLabel("실행 로그"))
            bar.addStretch(1)
            self.stop_btn = self._ghost("■ 중지", self.on_stop, "실행 중인 작업을 멈춥니다.", track=False)
            self.stop_btn.setEnabled(False)
            bar.addWidget(self.stop_btn)
            bar.addWidget(self._ghost("지우기", lambda: self.log.clear(), "로그를 비웁니다.", track=False))
            bar.addWidget(self._ghost("복사", self._copy_log, "로그를 클립보드에 복사합니다.", track=False))
            root.addLayout(bar)
            self.log = QPlainTextEdit()
            self.log.setReadOnly(True)
            self.log.setFont(QFont("Consolas"))
            self.log.setPlaceholderText(
                "여기에 실행 로그가 실시간으로 표시됩니다. 위 단계 버튼을 눌러 시작하세요.")
            root.addWidget(self.log, 1)

            self._set_running(False)

        # -- 위젯 생성 보조 ----------------------------------------------
        def _mk(self, label: str, slot, tip: str, kind: str, *, track: bool = True):
            b = QPushButton(label)
            b.setObjectName(kind)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(slot)
            if track:
                self.action_buttons.append(b)
            return b

        def _primary(self, label, slot, tip):
            return self._mk(label, slot, tip, "primary")

        def _danger(self, label, slot, tip):
            return self._mk(label, slot, tip, "danger")

        def _ghost(self, label, slot, tip, *, track=True):
            return self._mk(label, slot, tip, "ghost", track=track)

        # -- 상태/로그 ----------------------------------------------------
        def append(self, text: str) -> None:
            self.log.appendPlainText(text.rstrip("\n"))

        def _copy_log(self) -> None:
            QGuiApplication.clipboard().setText(self.log.toPlainText())

        def _set_running(self, running: bool) -> None:
            for b in self.action_buttons:
                b.setEnabled(not running)
            self.stop_btn.setEnabled(running)
            if running:
                self.pill.setText("● 실행 중…")
                self.pill.setStyleSheet("background:#78350f; color:#fcd34d;")
            else:
                self.pill.setText("● 대기 중")
                self.pill.setStyleSheet("background:#14532d; color:#86efac;")

        def _confirm(self, text: str) -> bool:
            btn = QMessageBox.question(self, "확인", text,
                                       QMessageBox.StandardButton.Yes
                                       | QMessageBox.StandardButton.No)
            return btn == QMessageBox.StandardButton.Yes

        # -- 실행 ---------------------------------------------------------
        def _start(self, argv: list[str], title: str) -> None:
            if self.proc is not None:
                self.append("[관리] 이미 실행 중입니다. 중지 후 다시 시도하세요.")
                return
            self.started_at = time.monotonic()
            self.append(f"\n──[{time.strftime('%H:%M:%S')}] {title}")
            self.append("    $ " + " ".join(argv))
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
            self._set_running(True)
            proc.start(argv[0], argv[1:])

        def _finished(self, code: int, _status) -> None:
            dt = time.monotonic() - self.started_at
            self.append(f"  → {'완료' if code == 0 else '실패'} (코드 {code}, {dt:.1f}s)")
            self.proc = None
            self._set_running(False)

        def _errored(self, _err) -> None:
            p = self.proc
            if p is not None:
                self.append("  → 실행 실패: " + p.errorString() + " (gh/도구 설치 확인)")
            self.proc = None
            self._set_running(False)

        def on_stop(self) -> None:
            if self.proc is not None:
                self.append("  → 중지 요청…")
                self.proc.kill()

        # -- 버튼 핸들러 -------------------------------------------------
        def _av(self, action: str, **kw) -> list[str]:
            return alfred_argv(action, config=config_path, state=str(session_path), **kw)

        def on_doctor(self) -> None:
            self._start(self._av("doctor"), "점검(doctor)")

        def on_login(self) -> None:
            self._start(self._av("login", copy_profile=self.copy_cb.isChecked(),
                                  chrome_profile=self.profile_edit.text().strip() or "Default",
                                  wait=self.wait_spin.value()), "로그인 · 세션 저장")

        def on_verify(self) -> None:
            self._start(self._av("verify-session",
                                  expect_account=self.acc_edit.text().strip(),
                                  expect_device=self.dev_edit.text().strip()), "세션 점검")

        def on_view(self) -> None:
            self._start(self._av("view", minutes=1,
                                  expect_account=self.acc_edit.text().strip(),
                                  expect_device=self.dev_edit.text().strip()), "라이브뷰 열기")

        def on_secret(self) -> None:
            if not repo:
                self.append("[관리] 레포가 설정되지 않았습니다(alfred.owner/repo 또는 github).")
                return
            if not self._confirm(f"세션을 GitHub 시크릿(ALFRED_SESSION_B64)으로 올립니다.\n"
                                 f"레포: {repo}\n계속할까요?"):
                return
            self._start(self._av("session-secret", repo=repo), "시크릿 업로드")

        def on_upload(self) -> None:
            self._start(self._av("upload", dry_run=self.dry_cb.isChecked()), "조각 업로드")

        def on_cloud(self) -> None:
            if not repo:
                self.append("[관리] 레포가 설정되지 않아 워크플로를 실행할 수 없습니다.")
                return
            dry = self.dry_cb.isChecked()
            if not dry and not self._confirm(
                    f"실제 업로드로 클라우드 녹화를 실행합니다(릴리스 쓰기).\n레포: {repo}\n계속할까요?"):
                return
            self._start(gh_workflow_argv(repo, self.min_spin.value(), dry), "클라우드 녹화 실행")

        def on_settings(self) -> None:
            self._start(timetable_edit_argv(), "설정 편집기 열기")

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
