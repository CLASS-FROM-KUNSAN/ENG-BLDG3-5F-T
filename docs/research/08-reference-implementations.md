# 참고 구현 — 자료의 후보와 이 프로젝트의 현재

자료 중 `다음을-위해서-참고할-레포지스터리와-오픈소스-라이브러리` 는 사실상 **이 프로젝트의
출발점 조사**다. 네 영역(eClass 수집 / 화면·마이크 녹화 / 실시간 전사 / Releases 업로드)을
다루는데, 그 네 개가 지금 전부 구현돼 있다. 그래서 이 문서는 "무엇을 참고할까"가 아니라
**"자료의 후보 대신 무엇을 선택했고 왜인가"** 의 기록이다.

표기는 [RISKS.md](../RISKS.md) 관례 — `[확인]` / `[출처]` / `[추정]`.

---

## 1. eClass 자료 수집

`[출처]` 후보: `zedsalim/moodle-scraper`, `C0D3D3V/Moodle-DL`, `moosensei/awesome-moodle`
(python-moodle: CAS/SSO 지원), Moodle API 래퍼.

`[출처]` 권장 구조로 `eclass_client.py`(로그인·세션) / `course_parser.py` / `downloader.py`
/ `manifest.py`(파일명·URL·수정시각 또는 해시) / `sync.py`(새 파일만) / 설정 파일을 제시.

`[출처]` **중요한 미확인 사항** — 자료는 군산대 eClass 가 Moodle 기반인지, 로그인에
CAS·SSO·추가 인증이 필요한지 **확인하지 못했다**고 명시한다. 적용 전에 실제 로그인 방식과
HTML/API 구조를 확인해야 한다고 한다.

`[확인]` 이 프로젝트의 선택: **Moodle 도구를 쓰지 않고 Playwright 로 직접 조작**한다
([src/syncnote/eclass/](../../src/syncnote/eclass/)). 구조는 자료의 권장과 거의 같다 —
크롤러·스냅샷·manifest 가 분리돼 있다. Moodle 호환이 아니었기 때문으로 보인다
`[추정]` (eClass 의 `viewStudyContents('LESN_…')` 같은 JavaScript 호출 구조가 자료의
로그에 남아 있다).

`[확인]` 자료의 `manifest.py`(해시로 새 파일만 받기)에 해당하는 것이 구현돼 있고,
`playwright>=1.44,<1.65` 상한이 걸려 있다 — 1.65.x 의 역직렬화기 버그로 수집이 조용히
0건이 되기 때문이다([requirements.txt](../../requirements.txt) 주석).

## 2. 화면 녹화 + 마이크

`[출처]` 후보: `PyShine-Screen-Recorder`(PyQt6 + 네이티브 C++ 엔진, DXGI), OpenCV +
PyAutoGUI 기반 경량 녹화, Windows 용 Python/Qt 프로젝트(시스템 오디오 루프백 + 마이크 혼합).

`[출처]` **미확인 사항** — 각 프로젝트가 장치를 어떻게 선택하는지, 코덱 설정, **장시간
녹화의 안정성**을 확인할 수 없다고 명시한다. 장치 선택·샘플레이트·파일 분할·중단 복구를
따로 검증해야 한다고 한다.

`[확인]` 이 프로젝트의 선택: **순수 Python 녹화를 쓰지 않고 ffmpeg 에 맡겼다.**
[recorder/ffmpeg_util.py](../../src/syncnote/recorder/ffmpeg_util.py) 의 모듈 docstring이
이유를 적는다 — *"순수 파이썬(mss + opencv + sounddevice)으로 장시간 녹화를 하면 프레임
누락이 누적돼 영상과 소리가 점점 어긋납니다. 1시간이면 수십 초까지 벌어집니다."*
자료가 "확인할 수 없다"고 한 **장시간 안정성**이 바로 그 지점이었다.

`[확인]` 오디오는 `soundcard` 로 WASAPI 루프백을 직접 호출한다 — 그래서 VB-Cable 같은
가상 오디오 드라이버가 필요 없다([requirements.txt](../../requirements.txt) 주석).
자료가 말한 "시스템 오디오 루프백 + 마이크 혼합"을 가상 장치 없이 구현한 형태다.

`[확인]` 자료가 검증 대상으로 꼽은 네 항목이 전부 구현돼 있다 — 장치 선택
([recorder/devices.py](../../src/syncnote/recorder/devices.py)의 자동 선택),
파일 분할(`segment_minutes`), 중단 복구
([recorder/recover.py](../../src/syncnote/recorder/recover.py)), 장치가 끊길 때의 전환
([recorder/dshow_mic.py](../../src/syncnote/recorder/dshow_mic.py) `ResilientRecorder`).

## 3. 실시간 전사

`[출처]` 후보: `KoljaB/RealtimeSTT`(VAD + 빠른 전사 + 실시간 텍스트 갱신),
`Uberi/speech_recognition`(엔진 교체 추상화 참고).

`[출처]` 자료의 1순위 구성은 **Silero VAD 전처리 + RealtimeSTT**. RealtimeSTT 가 WebRTC
VAD 와 Silero VAD 를 함께 쓰는 구성으로 소개돼, 빠른 1차 + 정밀 2차 조합도 검토 대상으로 든다.

`[확인]` 이 프로젝트의 선택: **RealtimeSTT 를 쓰지 않고 `faster-whisper` 를 직접 호출**한다.
배치([transcribe/batch.py](../../src/syncnote/transcribe/batch.py))와
실시간([transcribe/realtime.py](../../src/syncnote/transcribe/realtime.py))이 같은 엔진을
공유하고, VAD 는 faster-whisper 내부 Silero 를 설정으로 조정한다
([02-vad.md](02-vad.md) 1절).

`[추정]` 의존성이 하나 적고, 배치와 실시간이 같은 모델 캐시를 쓴다는 점이 이유로 보인다.
RealtimeSTT 를 비교해 보지는 않았다.

`[확인]` 자료의 "3가지로 나눠 저장" 권고(`transcript_live.txt` / `transcript_segments.json`
/ `transcript_review.txt`)와 현재 구현의 대응:

| 자료의 제안 | 이 프로젝트 |
|---|---|
| `transcript_live.txt` | `<label>_realtime.txt` (`[MM:SS] 텍스트` 추가 모드) |
| `transcript_segments.json` | `<stem>.json` (`meta` + `segments`, 신뢰도 포함) |
| `transcript_review.txt` | `<stem>.review.json` (버린 구간 + 이유) |

## 4. GitHub Releases 업로드

`[확인]` 구현돼 있다([release.py](../../src/syncnote/release.py), `upload_many`).
용량 상한 때문에 분할 업로드(`github.split_size_mb`)를 한다. 자료에 이 영역의 후보 조사는
많지 않다.

## 5. 자료가 제시한 엔지니어링 규율

`[출처]` `더더더-써줘` / `계속-해줘` 묶음이 다루는 공통 원칙들. 모델과 무관하게 적용된다.

- **샘플 기준과 시간 기준을 분리**하고, 파일 시작점과 전역 시간축을 모두 보존한다.
- **시간 구간 객체**를 내부 자료구조의 중심에 두고, 구간 연산 계층을 분리한다.
- 중간 결과를 **원자적으로 저장**하고, 작업을 다시 실행 가능하게 설계한다.
- 변환 단계의 **추적성**을 남긴다.
- 배치 처리와 단일 파일 처리를 구분한다.
- 실시간 결과와 최종 결과를 분리한다.

`[확인]` 이 프로젝트에 이미 들어간 것들 —
전역 시간축 보존(조각마다 `started_at`, mux 에서 `-itsoffset`),
원자적 저장(`_atomic_write`, 조각 닫을 때 `fsync`),
다시 실행 가능(전사 대기열 `transcribe_queue.json`, 실패 시 큐에 남김),
추적성(`meta` 에 모델·설정·소요 시간),
배치/단일 구분(`run_queue` 대 `transcribe_file`),
실시간/최종 분리(`_realtime.txt` 대 `<stem>.json`).

`[확인]` 아직 없는 것 — 구간 연산을 담당하는 **공용 시간 구간 객체**가 없다. 각 모듈이
`(start, end)` 튜플이나 dict 로 다룬다. 화자 분리를 붙이면 구간 병합·교집합 연산이
필요해지므로 그때 생길 자리다([04-diarization-separation.md](04-diarization-separation.md) 1절).

---

## 확정하지 못한 것

**이 목록의 값을 근거로 쓰지 마세요.**

- **RealtimeSTT 대 직접 호출의 우열.** 비교하지 않았다.
- **Moodle 도구가 eClass 에 쓸 수 있었는지.** 자료도 확인하지 못했고, 이 프로젝트는
  Playwright 로 갔다. 되돌아가 비교하지 않았다.
- **자료가 꼽은 녹화 프로젝트들의 장시간 안정성.** 자료가 "확인할 수 없다"고 한 그대로다.
  이 프로젝트는 ffmpeg 로 우회했으므로 측정할 일이 없었다.

## 출처

- https://github.com/zedsalim/moodle-scraper
- https://github.com/C0D3D3V/Moodle-DL
- https://github.com/moosensei/awesome-moodle
- https://github.com/KoljaB/RealtimeSTT
- https://github.com/Uberi/speech_recognition
- https://github.com/snakers4/silero-vad
- https://github.com/SYSTRAN/faster-whisper
- https://github.com/m-bain/whisperx

(Playwright 는 이 프로젝트가 고른 도구일 뿐 원본 자료에는 나오지 않아 출처에 넣지 않는다.)
