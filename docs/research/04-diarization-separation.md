# 화자 분리와 음원 분리 — 미적용 연구

"누가 언제 말했는가"(화자 분리)와 "겹친 목소리를 떼어내기"(음원 분리). **이 프로젝트에는
구현되지 않았다.** 왜 미루는지와, 나중에 할 때의 순서를 남긴다.

표기는 [RISKS.md](../RISKS.md) 관례 — `[확인]` / `[출처]` / `[추정]`.

---

## 0. 왜 지금 구현하지 않는가

`[확인]` 세 가지가 걸린다.

1. **새 중량 의존성.** `pyannote.audio` 는 PyTorch 기반이다. 이 프로젝트의
   [requirements.txt](../../requirements.txt) 에는 torch 가 없고, 전사는 `faster-whisper`
   (CTranslate2)로 CPU 에서 돈다. torch 를 들이면 설치 용량과 교실 PC 의 자가복구
   부담이 크게 늘어난다([RESILIENCE.md](../RESILIENCE.md)).
2. **HuggingFace 토큰과 사용 조건 동의.** `speaker-diarization-3.1` 은 모델 접근 권한이
   필요하다. 교실 PC 가 무인으로 돌아가는 구조에서 토큰 관리가 하나 더 늘어난다.
3. **CPU 부담.** 교실 PC 는 CPU 전용이고 이미 전사에 수업 길이의 몇 배를 쓴다.

`[추정]` 강의 녹음은 대부분 **교수 한 명의 연속 발화**다. 화자 분리의 이득이 가장 큰
구간은 학생 질문이고, 그 비중이 작다면 투자 대비 효과가 낮다. 측정하지 않았다.

## 1. pyannote.audio — 구현한다면

`[출처]` 3단계다: **화자 분할 → 화자 임베딩 추출 → 클러스터링.**

```text
입력 오디오 → 음성 구간·화자 변화 검출 → 임베딩 → 클러스터링
           → 화자 라벨이 붙은 시간 구간 → Whisper 전사 결과와 시간으로 결합
```

```python
from pyannote.audio import Pipeline
pipeline = Pipeline.from_pretrained(
    "pyannote/speaker-diarization-3.1", use_auth_token=os.environ["HF_TOKEN"])
diarization = pipeline("lecture.wav")
```

`[출처]` 토큰은 코드에 적지 말고 환경 변수로 관리한다.
`[확인]` 이 프로젝트의 관례라면 `python -m syncnote secrets set`(DPAPI)에 넣는 쪽이 맞다.

### 전사 결과와 붙이는 방법

`[출처]` Whisper 로 단어/문장별 시간 구간을 만든 뒤, 화자 구간과 **겹치는 양이 가장 큰**
화자를 고른다. 교육 환경 음성 인식 연구에서 이 구성으로 137개 녹음을 평가했다.

`[확인]` 이 프로젝트는 이미 단어 타임스탬프를 만들 수 있다 —
`transcribe.formats` 에 `json` 이 있으면 `word_timestamps` 가 켜진다
([batch.py](../../src/syncnote/transcribe/batch.py)). 즉 결합에 필요한 입력은 이미 있다.

`[확인]` `formats.Segment` 에 `speaker` 필드는 없다. 추가한다면 `status`·`no_speech_prob`
와 같은 선택 필드로 들어가는 자리가 이미 열려 있다
([formats.py](../../src/syncnote/transcribe/formats.py)).

### 라벨은 신원이 아니다

`[출처]` 결과는 `SPEAKER_00` 같은 **임시 라벨**이다. 교수/학생 같은 실제 인물로 바꾸려면
별도의 음성 등록(화자 식별) 단계가 필요하다. 클러스터 라벨만으로 신원을 확정하지 않는다.

`[확인]` 이것이 개인정보 측면에서 중요하다 — 실제 이름을 붙이는 순간 수집물의 성격이
바뀐다. [RISKS.md](../RISKS.md) 와 저장소 공개 여부를 같이 봐야 한다.

### 실시간이 필요하면

`[출처]` 파일 전체를 녹음한 뒤 처리하는 쪽이 구현이 단순하다. 실시간이면 `Diart` 를
검토한다 — 화자 분할·임베딩 모델을 결합하고 대화가 진행되는 동안 클러스터를 점진적으로
갱신한다.

## 2. 음원 분리 — 더 멀다

`[출처]` 후보: SpeechBrain 의 **SepFormer**, 실험용 대안으로 **Asteroid**.

핵심 경고들:
- **출력 음원 수와 동시 발화 수가 다를 수 있다.** 화자 수를 고정값으로 두지 말고,
  예상 화자 수가 달라지는 구간을 따로 다룬다.
- **화자 분리 평가와 음원 분리 평가를 분리**한다. 섞으면 어느 단계의 오류인지 모른다.
- **신호 품질과 전사 품질의 상관이 약하다.** 분리 결과가 깨끗하게 들려도 전사에는
  불리할 수 있다. 분리 결과를 음질만으로 고르지 말고 **전사기에 넣었을 때 단어가 얼마나
  보존되는지**로 함께 평가한다.
- 이진 마스크보다 **소프트 마스크**가 개별 화자 향상에서 일관되게 낫다고 보고됐다.
- 처리 강도를 하나로 고정하지 말고 약/중/강 후보를 만들어 **후보별 전사 결과가 크게
  다르면 자동 확정하지 않는다.**

`[출처]` **발화 순서 보존**이 따로 중요하다. 분리된 화자별 결과를 인식한 뒤 시간축에 다시
배치하는데, 순서가 바뀌면 읽을 수 있는 전사라도 강의 내용의 의미가 달라진다.

## 3. 겹침 발화

`[출처]` 겹침 평가는 **2단계로 나눈다** — 겹침을 검출했는가와, 겹친 구간을 제대로
분리했는가. pyannote 는 겹침 발화 검출 구성 요소를 제공하고, 일부 파이프라인은 여러 화자가
동시에 말하는 구간을 모델링한다.

`[출처]` 학습 자료는 **겹침 비율을 단계적으로 올리며** 구성한다. 낮은 음량 화자를
보호하려면 손실 함수 쪽에서 다뤄야 하고, 발화 시작부·종료부의 복원을 강화해야 한다.

`[출처]` 평가 세트는 LibriCSS 의 조건을 빌려 **겹침 비율 구간을 나눠** 따로 센다
(`한국어-강의-자료에-맞는-단계별-겹침-비율은.txt`).

| 구간 | 정의 | 강의에서의 쓰임 |
|---|---|---|
| 0S | 비겹침, 발화 사이 침묵 0.1~0.5초 | 설명 직후 바로 이어지는 질문 |
| 0L | 비겹침, 침묵 2.9~3.0초 | 긴 정지·자료 전환 뒤 발화 |
| 10% | 짧은 끼어들기 | 교수 문장 끝에 학생 질문이 걸침 |
| 20% | 질문 삽입 | 설명 중간에 질문이 시작됨 |
| 30% | 적극적 동시 발화 | 설명과 질문이 한동안 함께 진행 |
| 40% | 한계 조건(스트레스 테스트) | 두 사람이 긴 구간을 동시에 말함 |

0S 와 0L 을 하나의 '0% 겹침' 으로 합치지 않는다. LibriCSS 에서는 30%·40% 로 갈수록
전사 오류가 늘었다고 보고된다. 40% 는 **실제 강의의 평균 조건으로 쓰면 안 된다.** 이
구간들이 한국어 대학 강의에 맞는다는 직접 검증은 자료에 없다.

## 4. 평가 — RTTM 과 DER

`[출처]` 화자 분리 평가의 표준 형식은 **RTTM** 이다. `diarization.write_rttm(file)` 로
바로 쓸 수 있다.

`[출처]` 출력 형식의 역할을 섞지 않는다:

| 형식 | 역할 |
|---|---|
| RTTM | 화자 구간 평가(DER 계산) |
| JSON | 내부 처리·검수용 전체 정보 |
| SRT | 사람이 보는 자막 |

`[출처]` 재현을 위해 **버전과 실행 환경을 고정**하고, 최소 기능 실험부터 순서대로 간다.
`[확인]` 이 프로젝트는 전사 쪽에 그 원칙을 적용해 두었다 — `meta` 에 모델·디코딩·VAD
설정을 적는다([03-whisper-korean.md](03-whisper-korean.md) 4절).

---

## 확정하지 못한 것

**이 목록의 값을 근거로 쓰지 마세요.** 이 문서 전체가 미적용 연구다.

- **강의 녹음에서 화자 분리가 실제로 얼마나 이득인지.** 측정하지 않았다. 학생 질문의
  비중을 세어 보는 것이 먼저다.
- **교실 PC CPU 에서 pyannote 가 수업 1시간을 몇 분에 처리하는지.** 자료에 없고
  측정하지 않았다. 전사만으로도 이미 오래 걸린다.
- **화자 수를 모르는 강의의 처리 정책.** `[출처]` 고정값으로 두지 말라고만 한다.
- **음원 분리가 전사 정확도를 올리는지.** `[출처]` 상관이 약할 수 있고, 처리 인공물이
  오히려 해로울 수 있다고 보고된다([01-recording-quality.md](01-recording-quality.md) 5절).
- **겹침 비율별 성능.** 자료가 평가 구간(0S/0L/10~40%)은 제시하지만, 한국어 강의에서의
  구간별 오류율 수치는 없다.

## 출처

- https://github.com/pyannote/pyannote-audio — pyannote.audio
- https://huggingface.co/pyannote/speaker-diarization-3.1
- https://huggingface.co/jaman21/pyannote-speaker-diarization-community-1
- https://github.com/orgs/pyannote/discussions/1157
- https://joss.theoj.org/papers/10.21105/joss.05266 — Diart, 실시간 화자 분리(JOSS 2024)
- https://github.com/speechbrain/speechbrain — SepFormer
- https://github.com/asteroid-team/asteroid — Asteroid
- https://ieeexplore.ieee.org/document/9383615/ — ESPnet-SE(SLT 2021)
- https://arxiv.org/html/2508.10830v1
- https://arxiv.org/pdf/2401.15993
- https://www.isca-archive.org/interspeech_2024/chen24h_interspeech.pdf
- https://ieeexplore.ieee.org/document/9413423/
- https://ieeexplore.ieee.org/document/10218167/
- https://www.mdpi.com/2078-2489/13/10/492
