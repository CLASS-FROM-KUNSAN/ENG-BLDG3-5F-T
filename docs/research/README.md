# 조사 자료 (research)

한국어 강의 전사·녹음·화자분리·운율주석에 대한 조사를 주제별로 정리한 것. 원본은
**49개 파일 / 118만 자 / URL 출현 약 3,000건(고유 URL 2,174개)** 의 조사 기록이며, 빈 줄로
나눈 80자 이상 문단 5,727개 중 중복이 74개뿐이어서 중복 제거가 아니라 **재구성**해 담았다.
원본 txt 는 이 리포에 넣지 않았다. 원본 대조 결과는 아래 '교차검증' 절.

> 선례: [transcribe/cleanup.py](../../src/syncnote/transcribe/cleanup.py) 는 이미 자매 리포의
> `codyssey_final docs/research/speak-hallucination.md:116` 을 파일·줄 번호까지 인용한다.
> 같은 방식을 이 리포 안에 만든 것이다.

## 읽는 순서

구현과 직결된 것부터.

| 문서 | 다루는 것 | 구현 상태 |
|---|---|---|
| [03-whisper-korean.md](03-whisper-korean.md) | 모델 크기별 한국어 CER, 환각 메커니즘과 억제 4층 | **적용됨** |
| [02-vad.md](02-vad.md) | Silero/WebRTC 비교, 구간 병합·패딩·최소 길이 | **적용됨** |
| [01-recording-quality.md](01-recording-quality.md) | 마이크 배치·입력 음량·클리핑·감시·원본 불변 | **부분** |
| [06-annotation-evaluation.md](06-annotation-evaluation.md) | 관찰/해석 분리, 결측 의미, 평가 JSON Schema | **부분** |
| [08-reference-implementations.md](08-reference-implementations.md) | 자료의 후보 대신 무엇을 택했고 왜인가 | 기록 |
| [04-diarization-separation.md](04-diarization-separation.md) | pyannote, SepFormer, RTTM·DER, 겹침 | 미적용 |
| [05-prosody-boundaries.md](05-prosody-boundaries.md) | AP/IP 경계, 조사·어미 보존율, 과분할 | 미적용 |
| [07-thresholds-validation.md](07-thresholds-validation.md) | 중첩 교차검증, 그룹 분할, 소량 데이터 | 미적용 |

## 표기 관례

[RISKS.md](../RISKS.md) 의 신뢰도 표기를 그대로 쓴다.

| 표기 | 뜻 |
|---|---|
| `[확인]` | 이 리포의 코드나 실행 결과로 직접 확인함 |
| `[출처]` | 논문·문서를 인용했고 그 수치를 그대로 옮김 |
| `[추정]` | 근거 있는 판단이지만 측정하거나 확인한 값이 아님 |

각 문서 끝에는 **`## 확정하지 못한 것`** 절이 있다. 원본 자료가 반복해서 *"제공된 자료로는
확정할 수 없다"* 고 경계하므로, 그 경계를 지워 버리지 않으려고 둔 절이다.
**그 절의 값을 근거로 쓰지 말 것.**

## 구현 상황표

자료의 권고가 실제로 어디에 들어갔는지. 코드 경로는 클릭해서 확인할 수 있다.

### 적용됨

| 자료의 권고 | 어디에 |
|---|---|
| VAD 로 무음을 전사기에 넘기지 않기 | `transcribe.batch.vad_filter` + [transcribe/batch.py](../../src/syncnote/transcribe/batch.py) `VadOptions` |
| VAD 앞뒤 패딩·최소 음성 길이 조정 | `[transcribe.vad]` — `speech_pad_ms`, `min_speech_ms`, `threshold` |
| 긴 녹음에서 VAD 상태 고정 방지(실측 결함) | `[transcribe.vad] reset_s` + [transcribe/vadreset.py](../../src/syncnote/transcribe/vadreset.py) — [02-vad.md §3.1](02-vad.md#31-긴-녹음에서-vad-가-말소리-없음-에-고정되는-결함) |
| beam 1 (환각률 최저 보고) | `transcribe.decode.beam_size` |
| 무음 뒤 이전 문맥 끊기 | `transcribe.decode.condition_on_previous_text = false` |
| 결정적 디코딩으로 시작 | `transcribe.decode.temperature` 사다리의 첫 값 0 |
| 용어·표기 규칙만 짧게 프롬프트 | `transcribe.decode.initial_prompt` / `term_file`, 400자 상한 |
| 반복·상투어·저신뢰 후처리 | [transcribe/cleanup.py](../../src/syncnote/transcribe/cleanup.py) `Cleaner` |
| 의심 결과를 삭제하지 말고 검토로 | `<파일>.review.json` (`transcribe.cleanup.review_max`) |
| 관찰값을 판정과 함께 저장 | [transcribe/formats.py](../../src/syncnote/transcribe/formats.py) `Segment.no_speech_prob`/`avg_logprob`/`status` |
| 쓴 설정을 레코드에 적기(재현성) | `<파일>.json` 의 `meta.decode` / `meta.vad` |
| 실시간 결과와 최종 결과 분리 | `<label>_realtime.txt` 대 `<stem>.json` |
| 원자적 중간 저장·다시 실행 가능 | `transcribe_queue.json`, 조각 닫을 때 `fsync` |
| 전역 시간축 보존 | 조각마다 `started_at`, mux 의 `-itsoffset` |
| 마이크가 작을 때 구간별 증폭 | [recorder/autogain.py](../../src/syncnote/recorder/autogain.py) (`dynaudnorm`, 실측 peak +28.5 dB) |
| 장치 끊김 시 전환 + 시간축 유지 | [recorder/dshow_mic.py](../../src/syncnote/recorder/dshow_mic.py) `ResilientRecorder` |
| 신호 0 인 장치 건너뛰기 | [recorder/devices.py](../../src/syncnote/recorder/devices.py) `select_working_mic` |
| 파일 분할 + 중단 복구 | `recording.segment_minutes`, [recorder/recover.py](../../src/syncnote/recorder/recover.py) |
| 장치별 레벨 단계 점검 | `python -m syncnote audio-check` |

### 부분

| 자료의 권고 | 지금 상태 |
|---|---|
| 원본과 처리본을 모두 보존 | 트랙별 원본 WAV 는 남지만, 전처리본 개념이 없다(잡음 제거를 하지 않음) |
| 구간별 `level_status` 기록 | 트랙 전체의 최대레벨만 남고 구간별 기록은 없다 |
| 녹음 중 신호 끊김 이벤트 기록 | 무음 누적 경고는 있으나 `signal_drop` 같은 구조화 이벤트는 없다 |
| 녹음 조건별 프로필 | PC 별 `config.toml` 이 사실상 그 역할. 장소 프로필은 없다 |
| 시험 문장 고정 | `audio-check` 가 안내만 하고 고정 문장은 없다 |
| 평가 JSON Schema | 스키마 전문을 [06](06-annotation-evaluation.md) 에 정리했으나 파일로 넣지 않았다(기준 전사가 없어 빈 구조만 남음) |

### 미적용 — 연구로만

| 항목 | 왜 안 했는지 |
|---|---|
| 화자 분리(pyannote.audio) | torch 새 의존성 + HuggingFace 토큰 + 교실 PC CPU 부담 |
| 음원 분리(SepFormer/Asteroid) | 위와 같고, 신호 품질과 전사 품질의 상관이 약하다고 보고됨 |
| 운율 AP/IP 주석 | 사람 주석자와 음향 분석 도구가 선행 조건 |
| 조사·어미 보존율 측정 | 사람이 만든 기준 전사가 필요 |
| 파인튜닝 | 학습 자료·GPU 가 선행 조건 |
| 중첩 교차검증·능동학습 | 조정할 모델이 없다 |
| 공용 시간 구간 객체 | 화자 분리를 붙일 때 필요해질 자리 |

## 자료 자체에 대한 메모

`[확인]` 49개 파일이 균질하지 않다.

- `과분할과-미분할-발생-시-보정-전략은.txt` 는 **음성이 아니라 이미지 분할**에 대한
  답변이다(Watershed, salt-and-pepper 잡음). 도메인이 어긋났고 인용 0건 —
  [07](07-thresholds-validation.md) 5절에 그대로 적어 두었다.
- `데이터가-적을-때-발생하는-문제점은.txt` 도 인용 0건이고 서술 양식이 다르다(도메인은 맞다).
- 8개 파일은 본문에 헤딩이 없고 `출처` 하나뿐이다 — 제목으로만 내용을 알 수 있다.
  `1이어서-계속-이어서`, `강의-데이터용-평가-JSON-스키마`, `강의-전사-평가용-JSON-스키마-구성해줘`,
  `경계-보호-지표는-어떻게-계산하는-거야`, `빠른-발화에서-운율-경계-단서가-어떻게-변화해`,
  `오류-분석-데이터는-어떤-형식으로-기록해`, `운율-경계-주석을-위한-구체적인-스키마-구성은`,
  `한국어-강의-자료의-문장-경계는`.
- 인용이 있는 47개 파일은 평균 64건(최소 23건)이고 서술 양식이 일정하다.

## 교차검증 (2026-12-11)

원본 49개 파일과 이 폴더 문서를 기계적으로 대조했다. 방법과 결과:

| 검사 | 결과 |
|---|---|
| 문서의 외부 URL 이 원본에 있는가 | 109개 중 100개 정확히 일치. **6개(4종) 불일치, 2개 잘린 주소 → 고침** (아래). 1개는 저장소 루트(원본은 그 저장소의 이슈를 인용) — 정상 |
| `[출처]` 문단의 수치가 원본에 있는가 | 15개 모두 있음 |
| `[출처]` 주장 92개의 어휘가 원본 문단과 맞는가 | 낮은 점수 25개를 원문과 직접 대조. **1건 오귀속 → 고침** |
| 구현 근거가 된 주장 | beam 1 환각률 최저, 이전 문맥 전달의 반복 누적, temperature 0 을 '비교 기준' 으로, VAD 누락 복구 7단계 — 원문과 일치 |
| 원본 파일별 반영 | 인용 0건 파일 중 2개 주제가 빠져 있었음 → **보충** |
| 집계 수치 | 고유 URL 2,174 재현. 나머지 두 값은 정의를 적고 재현값으로 고침 |

고친 것:

- **틀린 URL** — Microsoft 논문 주소의 파일명이 원본과 달랐다(`…Speech_Enhancement.pdf` →
  원본은 `…Speech_Separation_on_LibriCSS_with_history.pdf`). 존재하지 않는 주소였다. 01·02.
- **원본에 없는 주소를 채워 넣은 것** — ESPnet·Diart 의 GitHub 주소. 원본은 논문으로
  인용하므로 그 논문 주소로 바꿨다. 01·04.
- **원본에 없는 출처** — `playwright-python` 은 이 프로젝트의 도구일 뿐 원본에 없다. 08.
- **잘린 주소** — 한양대 사이트의 `Cho_Cambridge_Handbook…` PDF 주소가 `…Korean+Linguistics` 에서 끊겨
  열리지 않았다(`_Chapter+9_2021_updated.pdf` 누락). 05·06.
- **오귀속** — "F-measure·Variation of Information 을 목적 함수로" 는 이미지 분할 파일에만
  있는데, 그 파일을 쓰지 말라는 경고 앞에 일반 `[출처]` 로 적혀 있었다. 07 5절.
- **누락 보충** — 경계 주변 보존율·절단률(05 6절), 오프라인 재검토 경계 병합(06 9절),
  겹침 비율 평가 구간 0S/0L/10~40%(04 3절).
- **절 참조** — 06 의 "4절의 `schema_version`" 은 1절 (4) 를 가리켜야 했다.

남은 한계: 어휘 대조는 **주장이 원본 어딘가에 있는지**만 본다. 원본이 인용한 논문이 실제로
그렇게 말하는지(2차 검증)는 하지 않았다.
