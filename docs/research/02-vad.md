# VAD — 음성 구간만 전사기에 넘기기

긴 무음이 섞인 강의 녹음에서 **음성 구간만 골라내는** 전처리. 자료가 환각 억제의
1순위로 꼽은 단계다([03-whisper-korean.md](03-whisper-korean.md) 3절).

표기는 [RISKS.md](../RISKS.md) 관례 — `[확인]` / `[출처]` / `[추정]`.

---

## 1. 라이브러리 선택

`[출처]` 자료의 목적별 추천:

| 목적 | 추천 | 근거 |
|---|---|---|
| 강의 녹음의 무음 제거 | **Silero VAD** | 비교 실험에서 WebRTC VAD·RMS 방식보다 높은 성능. 30ms 조각을 1ms 미만에 처리 |
| CPU 부담이 작은 기준선 | WebRTC VAD | 가볍고 빠름. 민감도 0~3 |
| 화자별 음성 구간 분리 | pyannote.audio | VAD 를 넘어 화자 분리까지. 무음 제거만이면 과함 |
| 자체 데이터로 VAD 학습 | SpeechBrain | 직접 학습 구조 제공. 설정·모델 관리가 복잡 |

`[출처]` WebRTC VAD 는 프레임마다 음성/비음성만 돌려주므로, Silero 처럼 **연속 확률**을
쓰는 쪽보다 세밀한 조정이 어렵다. 강의 전사에서는 말의 시작·끝을 잘라낼 가능성을 따로
확인해야 한다.

`[출처]` 권장 순서는 **1차 Silero 단독 → 2차 같은 파일에 WebRTC 를 적용해 비교**다.
평가는 음성 누락률·무음 환각률·문장 잘림 횟수·전사 오류율을 **따로** 기록한다.

### 이 프로젝트의 구성

`[확인]` Silero VAD 가 **두 곳에서 서로 다른 목적으로** 쓰인다. 혼동하기 쉬우니 구분한다.

| 어디 | 무엇을 하나 | 코드 |
|---|---|---|
| 녹음 중 | 무음 경고 판정. 진폭이 큰데 말소리가 아닌 것(빔프로젝터 팬·에어컨)을 무음으로 분류 | [recorder/vad.py](../../src/syncnote/recorder/vad.py), [recorder/audio.py](../../src/syncnote/recorder/audio.py) |
| 녹음 중 | 말소리가 들릴 때만 녹음하는 링버퍼(선행 480ms 보존) | [recorder/terminal.py](../../src/syncnote/recorder/terminal.py) `record_vad_ring_buffer` |
| 전사 전 | 무음을 Whisper 에 넘기지 않음 | faster-whisper **내부** Silero. `transcribe.batch.vad_filter` + `[transcribe.vad]` |

`[확인]` 전사 전 분할은 이 프로젝트가 직접 구현하지 않고 faster-whisper 내부 Silero 를
**설정으로 조정**한다. 새 의존성이 없고, 이미 검증된 구현을 쓴다
([batch.py](../../src/syncnote/transcribe/batch.py) `VadOptions`).

`[확인]` `recorder/vad.py` 는 `onnxruntime` 과 모델 파일이 없으면 `available = False` 로
조용히 폴백한다(진폭 판정만 씀). `recording.audio.use_vad` 기본값은 `false` 다.

### 2026-12-15 교차검증 — 녹음 중 VAD·마이크 증폭

`[측정]` 실제 Silero 모델(공식 v5 · faster-whisper 동봉 v6)과 TTS 말소리 18초로 잰 결과와 고친 것.

| 문제 | 고치기 전 | 고친 뒤 |
|---|---|---|
| 85ms 녹음 블록마다 상태를 지우고 '청크 5개' 요구(블록엔 2개뿐) | 말소리 블록 **0%** 를 말소리로 판정 → `use_vad=true` 면 수업 내내 '무음' | 블록 사이로 상태를 잇는 스트리밍 `feed` + 1초 hangover: **99%**, 팬 소음 0% |
| 감지기 하나를 시스템·마이크·스테레오 믹스 스레드가 공유 | RNN 상태가 트랙끼리 섞임 | `fork()` 로 트랙마다 상태. VAD 는 마이크 쪽에만(루프백의 음악은 '살아 있음') |
| faster-whisper 동봉 모델(`input[576]/h/c`) 형식 미지원 | 추론이 매번 실패 → 0 | 두 형식 모두. 경로를 비우면 동봉 모델을 찾아 씀 |
| `[::3]` 추출(에일리어싱), 44.1k 를 `[::3]` 로 | 15kHz 가 1kHz 로 되접힘 | 평균/이동평균 + 보간. 48k·44.1k·32k·16k 모두 99% |
| -79 dBFS 마이크(강의실 실측 하한) | Silero 가 말소리 0% | 판정 전에만 최대치 -30 dBFS 까지(+40 dB 상한) 키움: 90~99%, 팬·험·백색잡음 0%. -6 dBFS 까지 키우면 공식 v5 가 팬을 69% 말소리로 오판해 쓰지 않음 |
| 정밀 전사가 증폭 전 WAV 를 읽음 | -79 dBFS 말소리 18초 중 **0초** 남김 | 마이크 쪽 트랙은 녹화 영상과 같은 dynaudnorm 을 거쳐(메모리로만, 시간 어긋남 0ms) 17.8초 |
| 실시간 전사 `source_track = "both"` | 두 트랙 블록을 한 버퍼에 번갈아 붙여 전사 | 트랙마다 버퍼, 줄 앞에 `[mic]`/`[system]` |

`[측정]` dynaudnorm(녹화 영상) 자체는 맞게 동작했다: -58 dBFS 말소리 → -20, 박수·큰 소리
찢어짐 0. 다만 상한이 +40 dB(ffmpeg `m` ≤ 100)라 -79 dBFS 말소리는 -41 dBFS 까지만 올라간다.
앞에 고정 배율(`volume=20dB`)을 붙이면 그 경우는 -21 이 되지만, 정상 마이크(-30 dBFS)에서
말 사이 방 소음이 -31 → -15 dBFS 로 말소리(-13)와 거의 같아져 쓰지 않았다.

`[확인]` 장치 쪽: soundcard 는 WASAPI 공유 모드를 `AUTOCONVERTPCM | SRC_DEFAULT_QUALITY`
로 열어 모노·44.1k·블루투스 16k 장치도 48k/2ch 로 받는다. 실패하면 ffmpeg DirectShow 가
`-ar/-ac` 로 맞춘다. 이 PC 에서 자동 선택은 정상 마이크를 골랐다(가상 장치 peak 0 = 제외,
빈 Focusrite 단자 6e-5 = 순위 강등).

## 2. 설정은 '보수적으로'

`[출처]` 자료가 반복하는 원칙 — **삭제보다 완화**. 입력을 지우면 누락을 직접 만든다.

- 음성 **시작** 임계값을 높이 두지 않는다. 작은 첫 음절이 잘리면 임계값을 낮추고, 대신
  짧은 잡음이 통과하는지 따로 확인한다.
- 음성 **종료** 조건을 짧게 두지 않는다. 한국어 강의에서는 조사나 어미가 다음 호흡에
  이어질 수 있어, 종료 지연이 짧으면 **문장 끝이 날아간다.**
- 구간 앞뒤에 **보호 구간**을 둔다. 앞은 첫 자음, 뒤는 마지막 음절과 어미를 지킨다.
- VAD 결과 하나만 믿지 않는다. 음성 확률과 에너지 조건을 **함께 기록**한다.
- 원본과 전처리본을 **모두 보존**한다. 단일 채널 전처리는 음성 왜곡을 만들 수 있고,
  그 왜곡이 전사 오류를 늘린다. 향상본보다 원본 혼합 신호가 더 나은 경우도 보고됐다.

`[출처]` 짧은 구간으로 너무 잘게 나누지 않는다. 단어의 앞뒤가 서로 다른 구간에 걸리면
한쪽이 누락된다. 분할 경계에 앞뒤 문맥을 남기고 최종 타임스탬프를 조정한다.

### 이 프로젝트의 파라미터

`[확인]` `[transcribe.vad]` — faster-whisper 내부 Silero 에 그대로 전달된다.

| 키 | 기본값 | 자료의 대응 항목 |
|---|---|---|
| `min_silence_ms` | `800` | 음성 종료 지연 — 짧은 쉼으로 문장을 끊지 않게 |
| `speech_pad_ms` | `300` | 앞뒤 보호 구간 — 첫 자음·끝 어미 보존 |
| `min_speech_ms` | `500` | 최소 음성 길이 — 클릭음·키보드 소리 배제 |
| `threshold` | `0.5` | 음성 시작 임계값 |

`[확인]` 예전에는 `min_silence_duration_ms = 800` 만 코드에 박혀 있어 나머지를 조정할
수 없었다. 자료가 지적한 네 항목 중 세 개가 손댈 수 없는 상태였다.

## 3. VAD 를 믿지 말아야 하는 지점

`[출처]` Silero VAD 도 **소음만 있는 구간을 음성으로 잘못 판단**할 수 있다. 그래서 VAD
결과에 음량 기준과 최소 음성 길이 기준을 함께 적용하는 편이 안전하다.

`[확인]` 이 프로젝트의 녹음 측은 그 순서로 되어 있다 — 진폭(`silence_peak`)을 먼저 보고,
무음이 아닐 때만 VAD 에 묻는다([recorder/audio.py](../../src/syncnote/recorder/audio.py)).

`[확인]` 전사 측에서는 VAD 가 통과시킨 소음이 그대로 Whisper 에 들어가므로, 디코딩
설정과 후처리 필터가 두 번째 방어선이 된다. 2026-12-11 실측에서 **VAD 를 켠 상태에서는
디코딩 설정을 바꿔도 결과가 동일**했다 — 즉 디코딩 설정은 VAD 가 놓친 구간에서만 값을 한다.
(이 측정은 61초 합성 음성이었다. 아래 3.1 의 결함 때문에 긴 실제 녹음에서는 따로 봐야 한다.)

### 3.1 긴 녹음에서 VAD 가 '말소리 없음' 에 고정되는 결함

`[확인]` 2026-12-11, 실제 강의 녹음 2개(42분·61분, AAC 22kHz 모노)로 측정.

faster-whisper 1.2.1 은 파일 전체를 Silero 에 한 번에 넣고 LSTM 상태를 끝까지 이어 간다.
수업 전 소음 구간을 지나며 음성 확률이 0.00 으로 떨어진 뒤 **강의가 시작돼도 회복하지
않았다.** 녹음에 NaN·완전 무음은 없었고, 음량 중앙값도 -29 dBFS 로 작지 않았다.

| 상태 초기화 간격 | 42분 녹음 남김 | 61분 녹음 남김 |
|---|---|---|
| 없음 (faster-whisper 기본) | **0.3분** | **5.6분** |
| 600초 | 24.5분 | 34.2분 |
| 60초 | 26.0분 | 42.5분 |
| 30초 | 26.9분 | 43.0분 |

같은 지점을 1분씩 잘라 VAD 없이 전사해 보면 강의 말소리가 그대로 있었고(12분 지점 VAD
59/60초, 20분 지점 57/60초), 30초 초기화 결과와 분 단위로 맞았다. 60초 간격은 몇몇 분이
다시 0 으로 붙었다. 그래서 `[transcribe.vad] reset_s = 30` 을 기본으로 했다
([transcribe/vadreset.py](../../src/syncnote/transcribe/vadreset.py)).

**교훈:** VAD 는 조용히 실패한다. 오류도 경고도 없이 `VAD filter removed 41:31` 한 줄만
남는다. `meta.audio_seconds` 대비 전사된 길이를 보는 감시가 필요하다(미적용).

## 4. 누락 복구 경로

`[출처]` 자료가 제시한 절차. 이 프로젝트는 아직 구현하지 않았다.

1. 원본 오디오를 별도 보존
2. 구간별 입력 음량·피크·VAD 통과 여부 기록
3. **보수적 VAD 결과와 완화된 VAD 결과를 각각** 생성
4. 두 결과에서 사라진 구간을 비교해 누락 후보 표시
5. 향상본과 원본의 전사 결과가 다르면 자동 확정하지 않음
6. 짧은 구간을 앞뒤 문맥과 함께 다시 처리
7. 원본 시간·처리본 시간·후보 문장을 함께 저장해 사람이 확인

`[확인]` 현재 구현된 것은 7번의 일부다 — 버린 구간을 `<파일>.review.json` 에 시각과
함께 남긴다. 1·2·3·4·5·6 은 미적용이다.

---

## 확정하지 못한 것

**이 목록의 값을 근거로 쓰지 마세요.**

- **한국어 강의용 VAD 임계값.** 자료에 검증된 수치가 없다. 위 기본값은 faster-whisper
  기본값과 자료의 방향(앞뒤 패딩 확보, 최소 길이 확보)을 합친 **출발점**이다.
- **VAD 가 전사 정확도를 얼마나 올리는지.** `[출처]` 잡음 제거와 VAD 의 효과는 데이터셋과
  전사 모델에 따라 달라진다고 보고된다. 같은 녹음으로 켜고/끄고 비교해야 한다.
- **Silero 대 WebRTC 의 우열.** 이 프로젝트에서 비교하지 않았다.
- **`recording.audio.use_vad` 를 켜야 하는지.** 기본값이 `false` 인 채로 두었고, 켠
  상태의 실기 효과를 측정하지 않았다.

## 출처

- https://github.com/snakers4/silero-vad — Silero VAD
- https://github.com/pyannote/pyannote-audio — pyannote.audio
- https://github.com/speechbrain/speechbrain — SpeechBrain
- https://github.com/m-bain/whisperx — VAD 선분할 후 전사
- https://arxiv.org/html/2508.10830v1
- https://arxiv.org/html/2112.09382v2
- https://arxiv.org/pdf/2401.15993
- https://www.isca-archive.org/interspeech_2024/chen24h_interspeech.pdf
- https://www.microsoft.com/en-us/research/wp-content/uploads/2021/08/Fast_and_Accurate_Single_Channel_Speech_Separation_on_LibriCSS_with_history.pdf
- https://ieeexplore.ieee.org/document/9413423/
- https://ieeexplore.ieee.org/document/10218167/
- https://www.mdpi.com/2078-2489/13/10/492
- https://www.jocm.us/2025/JCM-V20N1-48.pdf
- https://ki-it.com/xml/32493/32493.pdf
- https://www.jask.or.kr/articles/pdf/9m09/ask-2026-045-05-13.pdf
- https://github.com/orgs/pyannote/discussions/1157
