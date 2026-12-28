"""클라우드 녹화(alfred/capture.py): 영상이 실제로 보일 때만 녹화하고, 못 했으면 실패로 끝나는지. 값은 모두 가짜."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from syncnote.alfred import cameras, capture

ORDER = "ac.viewer.ui.dashboard_tile_order.u-1"
LIST = {"devices": [{"jid": "u-1/A", "label": "앞문"}, {"jid": "u-1/B", "label": "뒷문"}]}
# 진짜 뷰어와 같은 꼴: 칸(data-tour=camera-tile, aria-label=이름) 안에 숨은 <video> 와 그것을 그린 canvas
PAGE = """<!doctype html><meta charset=utf-8><style>body{margin:0;background:#101828;color:#fff;font:20px sans-serif}
div{position:absolute;inset:56px 0 40px}canvas{width:100%;height:100%}video{position:absolute;width:0;height:0}</style>
<header>TOP</header><div data-tour="camera-tile"><canvas id=c width=480 height=640></canvas><video id=v playsinline></video><p id=t></p></div><script>
const M=new URLSearchParams(location.search).get('m')||'', T=document.querySelector('div'), opens=+(sessionStorage.n||0)+1; sessionStorage.n=opens;
fetch('/v2.5/device/camera?ctype=3').then(r=>r.json()).then(async d=>{
  const o=JSON.parse(localStorage.getItem('ac.viewer.ui.dashboard_tile_order.u-1')||'{}'), id=(o.customIds||[])[0];
  let cam=d.devices.find(x=>x.jid===id)||d.devices[0]; if(M==='wrong') cam=d.devices.find(x=>x.jid!==id);
  T.setAttribute('aria-label',cam.label);
  if(M==='offline'){document.getElementById('t').textContent=cam.label+' Offline';return}
  if(M==='offline-real'){T.removeAttribute('data-tour');T.setAttribute('role','button');T.setAttribute('aria-label',cam.label+' – Offline');return}
  const s=document.createElement('canvas'); s.width=480; s.height=640; const g=s.getContext('2d'); let n=0;
  const stop=M==='stall'&&opens===1?120:1e9;
  setInterval(()=>{if(n>stop)return; n++; g.fillStyle='hsl('+n%360+',80%,50%)'; g.fillRect(0,0,480,640)},50);
  const a=new AudioContext(), q=a.createOscillator(), w=a.createMediaStreamDestination(); q.connect(w); q.start(); await a.resume();
  const st=s.captureStream(20); w.stream.getAudioTracks().forEach(x=>st.addTrack(x));
  const v=document.getElementById('v'); v.srcObject=st; await v.play();
  const c=document.getElementById('c').getContext('2d'); setInterval(()=>c.drawImage(v,0,0),50);
});</script>"""


@pytest.fixture
def site():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            js = self.path.startswith("/v2.5/")
            body = (json.dumps(LIST) if js else PAGE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json" if js else "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://alfred.camera.localhost:{srv.server_address[1]}"
    srv.shutdown()


class Proc:
    """ffmpeg 대신. dies 면 시작하자마자 끝남."""

    def __init__(self, folder: Path, dies: bool = False):
        self.code = 1 if dies else None
        (folder / "alfred_20990101_090000.mkv").write_bytes(b"x")

    def poll(self):
        return self.code


def go(site, tmp_path, monkeypatch, mode="", minutes=0.05, ready=16.0, dies=False):
    pytest.importorskip("playwright.sync_api")
    s, folder, calls = tmp_path / "alfred_session.json", tmp_path / "alfred", []
    folder.mkdir()
    auth = {"auth": {"uid": "u-1", "email": "tester@example.com", "refreshToken": "r-1"}}
    s.write_text(json.dumps({"cookies": [], "origins": [{"origin": site, "localStorage": [
        {"name": "ALFRED_WEB_VIEWER_SETTINGS", "value": json.dumps(auth)}]}]}), encoding="utf-8")
    cameras.put_in_session(s, "u-1/B")
    monkeypatch.setattr(capture, "inspect", lambda files, rep, exe: setattr(rep, "files", len(files)))

    def start(_page):
        calls.append("start")
        return Proc(folder, dies)

    def stop(p):
        if p is not None and p.poll() is None:
            p.code = 0
            calls.append("stop")
    (tmp_path / "ffmpeg.log").write_text("alfred.monitor: No such device\n", encoding="utf-8")
    code = capture.run(url=f"{site}/webapp/viewer/?m={mode}", state_path=s, minutes=minutes, folder=folder, start=start, stop=stop,
                       exe="", errlog=tmp_path / "ffmpeg.log", headless=True, ready=ready)
    return code, calls, folder


def said(capsys) -> str:
    out = capsys.readouterr().out
    if "Executable doesn't exist" in out:
        pytest.skip("브라우저 없음")
    assert "뒷문" not in out and "앞문" not in out and "tester@" not in out        # 공개되는 기록에 카메라 이름·계정이 없음
    return out


def test_records_only_after_the_picture_arrives(site, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "sum.md"))
    code, calls, folder = go(site, tmp_path, monkeypatch)
    out = said(capsys)
    assert code == 0 and calls == ["start", "stop"], out
    assert "100%" in out and "480x640" in out and "이름으로 확인하지" not in out
    assert "녹화했습니다" in (tmp_path / "sum.md").read_text(encoding="utf-8")


def test_no_picture_means_no_recording_and_a_failed_run(site, tmp_path, monkeypatch, capsys):
    code, calls, _f = go(site, tmp_path, monkeypatch, "offline", ready=6)
    out = said(capsys)
    assert code == 1 and calls == [] and "Offline" in out


def test_another_camera_is_never_uploaded(site, tmp_path, monkeypatch, capsys):
    code, calls, _f = go(site, tmp_path, monkeypatch, "wrong")
    assert code == 3 and calls == [] and "고른 카메라가 아닌" in said(capsys)


def test_ffmpeg_dying_is_a_failure_with_its_reason(site, tmp_path, monkeypatch, capsys):
    code, _c, _f = go(site, tmp_path, monkeypatch, dies=True)
    assert code == 1 and "No such device" in said(capsys)


def test_a_frozen_picture_is_reopened(site, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(capture, "STALL_SEC", 3.0)
    code, calls, _f = go(site, tmp_path, monkeypatch, "stall", minutes=0.5)
    out = said(capsys)
    assert code == 0 and calls == ["start", "stop"] and "새로 연 횟수 1" in out, out


def test_stops_when_the_pc_starts_recording(site, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(capture, "HALT_EVERY", 2.0)
    real, asked = capture.run, []
    monkeypatch.setattr(capture, "run", lambda **k: real(**k, halt=lambda: asked.append(1) or ("PC 가 시작" if len(asked) > 1 else "")))
    code, calls, _f = go(site, tmp_path, monkeypatch, minutes=1)
    out = said(capsys)
    assert code == 0 and calls == ["start", "stop"] and "일찍 멈춤: PC 가 시작" in out and len(asked) == 2


def test_switching_to_another_camera_midway_moves_the_files_away(tmp_path):
    class Page:
        def __init__(self):
            self.name = "뒷문"

        def evaluate(self, _js):
            return {"tiles": 1, "name": self.name, "w": 1, "h": 1, "frames": 1, "muted": False, "audio": 1, "text": ""}

    class Ear:
        def read(self):
            return cameras.parse(LIST)
    page = Page()
    live = capture.Live(page, None, Ear(), url="", chosen="u-1/B")
    assert live.look() and live.named
    page.name = "앞문"
    live.look()
    live.look()
    with pytest.raises(capture.WrongCamera):                # 잠깐은 넘기고 이어지면 멈춤
        live.look()
    live.chosen = "u-1/gone"
    with pytest.raises(capture.WrongCamera, match="계정에 없습니다"):
        live.look()


def test_warnings_say_what_to_check():
    r = capture.Report(minutes=5, recorded=300, live=150, audio_track=True, peak_db=-91.0, checked_name=True)
    w = " ".join(r.warnings())
    assert "50%" in w and "소리가 녹음되지" in w and "이름으로" not in w
    assert capture.Report(minutes=5, recorded=300, live=300, audio_track=True, peak_db=-20, checked_name=True).warnings() == []


def test_the_workflow_runs_the_checked_command():
    wf = (Path(__file__).resolve().parents[1] / ".github/workflows/alfred-cloud-capture.yml").read_text(encoding="utf-8")
    assert "alfred capture --state alfred_session.json" in wf and "--require" in wf and "TZ: Asia/Seoul" in wf
    rec = wf[wf.index("id: rec"):wf.index("Upload captured segments")]
    assert "|| true" not in rec and "${{ github.event.inputs.minutes }}" not in rec.split("run: |")[1]


def test_a_real_offline_tile_says_offline_not_missing(site, tmp_path, monkeypatch, capsys):
    """실제 뷰어의 꺼진 카메라 칸: data-tour 없음, aria-label='이름 – Offline'(2026-12-28 실측). 예전에는 '칸이 없음' 으로 잘못 알렸음."""
    code, calls, _f = go(site, tmp_path, monkeypatch, "offline-real", ready=6)
    out = said(capsys)
    assert code == 1 and calls == [] and "카메라 상태: Offline" in out and "칸이 없음" not in out, out
