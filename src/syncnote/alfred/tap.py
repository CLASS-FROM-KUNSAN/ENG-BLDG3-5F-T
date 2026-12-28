"""창 없이 녹화: 뷰어가 받은 카메라 영상·소리를 브라우저 안에서 바로 파일로(`alfred auto`, 서버 PC).

화면을 찍지 않으므로 창·모니터·가상 소리 장치가 필요 없고, 뷰어의 버튼·글자가 안 찍히고, PC 의 다른 소리도 안 섞임.
브라우저의 MediaRecorder 가 만든 조각을 `.work/*.part` 에 이어 적고, 다 되면 ffmpeg 로 정리해(다시 압축 안 함)
alfred_<시각>.mkv 로 옮김. 그래서 쓰는 중인 파일이 업로드에 걸리지 않음.

뷰어가 카메라에 다시 붙으면 영상 흐름이 새것으로 바뀜 → tick() 이 알아채고 새 파일로 이어 적음.
파일을 나눌 때는 새 녹화를 먼저 켜고 옛것을 끔(빈틈 대신 1초쯤 겹침).
"""

from __future__ import annotations

import base64
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

from ..logging_setup import get as get_logger

log = get_logger("alfred.tap")

WORK = ".work"
BIND = "__snChunk"
JS = r"""
(() => { if (window.__snTap) return;
  const TYPES = ['video/x-matroska;codecs=avc1,opus', 'video/webm;codecs=h264,opus', 'video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus'];
  const recs = new Map(); let cur = '';
  const video = () => [...document.querySelectorAll('[data-tour="camera-tile"] video')].filter(v => v.srcObject && v.videoWidth)
      .sort((a, b) => b.videoWidth - a.videoWidth)[0];
  const key = s => s.getTracks().filter(t => t.readyState === 'live').map(t => t.id).sort().join();
  const b64 = b => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result.slice(r.result.indexOf(';base64,') + 8)); r.onerror = no; r.readAsDataURL(b); });
  window.__snTap = {
    status() { const v = video(), r = recs.get(cur); return {src: v ? key(v.srcObject) : '', cur: r && r.rec.state === 'recording' ? r.src : ''}; },
    start(id, vbps, abps) { const v = video(); if (!v) return ''; const s = v.srcObject, src = key(s); if (!src) return '';
      const type = TYPES.find(t => MediaRecorder.isTypeSupported(t));
      const rec = new MediaRecorder(new MediaStream(s.getTracks().filter(t => t.readyState === 'live')), {mimeType: type, videoBitsPerSecond: vbps, audioBitsPerSecond: abps});
      const o = {rec, src, q: Promise.resolve()};
      rec.ondataavailable = e => { if (e.data.size) o.q = o.q.then(async () => window.@BIND@({id, data: await b64(e.data)})).catch(() => {}); };
      rec.onstop = () => { o.q = o.q.then(() => window.@BIND@({id, end: true})).catch(() => {}); recs.delete(id); };
      rec.start(2000); recs.set(id, o); cur = id; return type; },
    stop(id) { const o = recs.get(id); if (o && o.rec.state !== 'inactive') { o.rec.stop(); return true; } return false; } };
})();
""".replace("@BIND@", BIND)


def finish(part: Path, folder: Path, started: float, exe: str) -> Path | None:
    """조각 파일 → alfred_<시각>.mkv. 길이·찾아가기 정보를 새로 적음. 정리가 안 되면 받은 그대로 둠."""
    if not part.exists() or part.stat().st_size < 1024:
        part.unlink(missing_ok=True)
        return None
    out = folder / f"alfred_{datetime.fromtimestamp(started):%Y%m%d_%H%M%S}.mkv"
    n = 1
    while out.exists():
        out, n = out.with_name(f"{out.stem.split('-')[0]}-{n}.mkv"), n + 1
    tmp = part.with_suffix(".tmp")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        ok = subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(part), "-map", "0", "-c", "copy",
                             "-f", "matroska", str(tmp)], capture_output=True, check=False, creationflags=flags).returncode == 0
    except OSError:
        ok = False
    if ok and tmp.exists() and tmp.stat().st_size > 1024:
        tmp.replace(out)
        part.unlink(missing_ok=True)
    else:
        tmp.unlink(missing_ok=True)
        part.replace(out)
    return out


def salvage(folder: Path, exe: str) -> int:
    """지난번에 갑자기 꺼져 남은 조각을 파일로. 녹화 잠금을 쥔 쪽만 부름."""
    done = 0
    for p in sorted((folder / WORK).glob("*.part")):
        try:
            done += finish(p, folder, float(p.stem.split("_")[0]), exe) is not None
        except (OSError, ValueError) as exc:
            log.warning("남은 조각을 되살리지 못함: %s", exc)
    return done


class Tap:
    """녹화 하나. ffmpeg 프로세스처럼 poll() 로 살아 있는지 묻고, tick() 을 자주 불러 줌."""

    def __init__(self, page, folder: Path, exe: str, *, segment_sec: float = 600, vbps: int = 1_500_000, abps: int = 128_000):
        self.page, self.folder, self.exe, self.segment_sec, self.vbps, self.abps = page, folder, exe, segment_sec, vbps, abps
        self.why, self.code, self._cur, self._n, self._bad = "", None, "", 0, 0
        self._open: dict[str, tuple[Path, float]] = {}
        self._ended: set[str] = set()
        (folder / WORK).mkdir(parents=True, exist_ok=True)
        page.expose_binding(BIND, self._chunk)
        page.context.add_init_script(JS)            # 새로 열어도 다시 들어감
        self.tick()

    def _chunk(self, _source, d: dict) -> None:
        got = self._open.get(str(d.get("id")))
        if not got or self.code is not None:
            return
        if d.get("end"):
            self._ended.add(d["id"])
            return
        try:
            with got[0].open("ab") as f:
                f.write(base64.b64decode(d["data"]))
        except OSError as exc:                      # 디스크가 가득 찬 것 등
            self.why, self.code = f"파일에 쓰지 못했습니다: {exc}", 1

    def poll(self):
        return self.code

    def _close(self, i: str) -> None:
        part, started = self._open.pop(i)
        self._ended.discard(i)
        finish(part, self.folder, started, self.exe)

    def tick(self) -> None:
        """영상 흐름이 바뀌었거나 조각 시간이 다 됐으면 새 파일로. 끝난 조각은 정리."""
        for i in [i for i in self._open if i in self._ended]:
            self._close(i)
        if not self.page.evaluate("!!window.__snTap"):          # 화면을 새로 열었음 → 전에 적던 것은 끝난 것
            self.page.evaluate(JS)
            for i in list(self._open):
                self._close(i)
            self._cur = ""
        st = self.page.evaluate("window.__snTap.status()")
        old, now = self._cur, time.time()
        due = old in self._open and now - self._open[old][1] >= self.segment_sec
        if not st["src"] or (st["cur"] == st["src"] and not due):
            return
        self._n += 1
        i = f"{now:.0f}_{self._n}"
        self._open[i] = (self.folder / WORK / f"{i}.part", now)
        try:
            ok = self.page.evaluate("a => window.__snTap.start(...a)", [i, self.vbps, self.abps])
        except Exception as exc:  # noqa: BLE001
            ok, self.why = "", str(exc).splitlines()[0][:200]
        if not ok:
            self._open.pop(i)
            self._bad += 1
            if self._bad >= 5:
                self.why, self.code = self.why or "브라우저가 녹화를 시작하지 못했습니다.", 1
            return
        self._bad, self._cur = 0, i
        if old:
            self.page.wait_for_timeout(700)                     # 겹치게
            self.page.evaluate("i => window.__snTap.stop(i)", old)

    def stop(self) -> None:
        """멈추고 마지막 조각까지 정리."""
        if self.code is None:
            self.code = 0
            code0 = True
        else:
            code0 = False
        try:
            if code0 and self._cur in self._open:
                self.code = None                                # 마지막 조각을 받는 동안
                self.page.evaluate("i => window.__snTap.stop(i)", self._cur)
                end = time.monotonic() + 10
                while self._cur not in self._ended and time.monotonic() < end:
                    self.page.wait_for_timeout(100)
        except Exception as exc:  # noqa: BLE001 — 화면이 이미 닫혔어도 받은 것까지는 살림
            log.debug("마지막 조각 받기 실패: %s", exc)
        finally:
            if code0:
                self.code = 0
            for i in list(self._open):
                self._close(i)
