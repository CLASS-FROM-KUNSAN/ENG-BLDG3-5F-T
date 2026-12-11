# Whisper 한국어 — 모델 선택과 환각 억제

한국어 강의 전사에서 Whisper 계열 엔진을 쓸 때의 모델 선택 근거와, 무음 구간에서
문장을 지어내는 **환각**을 줄이는 방법. 이 프로젝트는 `faster-whisper` 를 쓴다
(`src/syncnote/transcribe/engine.py`).

표기는 [RISKS.md](../RISKS.md) 의 관례를 따른다 — `[확인]` 코드·실행으로 직접 확인함 /
`[출처]` 논문·문서를 인용했고 원문 수치를 그대로 옮김 / `[추정]` 근거 있는 판단이지만
측정하지 않음.

---

## 1. 지표는 WER 이 아니라 CER

`[출처]` 한국어는 띄어쓰기 기준이 일정하지 않아, 모델 간 비교에는 WER 보다 **CER**
(글자 단위 오류율)이 적합하다. KMSAV 연구도 띄어쓰기 모호성 때문에 CER 을 주 지표로 썼다.

같은 평가에서 WER 과 CER 이 얼마나 벌어지는지:

| 모델 | CER | WER |
|---|---|---|
| tiny | 32.67% | 53.69% |
| small | 16.75% | 32.57% |
| medium | 14.33% | 29.73% |
| large-v2 | 14.66% | 29.97% |

`[출처]` 한국어 기상 질의 평가, zero-shot.

## 2. 모델 크기별 한국어 CER

`[출처]` 서로 다른 두 평가의 zero-shot CER:

| 모델 | 기상 질의 평가 | KMSAV(다중화자·자유발화) |
|---|---|---|
| tiny | 32.67% | 32.22% |
| base | — | 24.30% |
| small | 16.75% | 18.83% |
| medium | **14.33%** | 16.02% |
| large-v2 | 14.66% | **15.31%** |

**모델이 크면 항상 좋아지는 것은 아니다.** 기상 질의 평가에서는 medium 이 large-v2 보다
0.33%p 낮았고, KMSAV 에서는 반대였다. 두 평가의 데이터셋·화자 구성·발화 유형·전처리·
디코딩 조건이 다르기 때문이다. **절대 수치보다 같은 조건에서의 순위**를 봐야 한다.

`[출처]` 파인튜닝이 모델 크기보다 효과가 컸다 — 한국어 특화 데이터로 추가 학습한
large-v2 는 CER 10.48%(일반)·10.64%(기상)까지 내려갔다. 한국어 자유발화 77.5시간으로
파인튜닝한 연구에서는 모든 크기에서 CER 이 줄었고 상대 오류 감소율이 약 25% 였다.

`[출처]` large-v3 는 음절 말음 오류 연구에서 2.67%(small 은 4.53%)를 기록했지만, 그
연구는 특정 음운 오류만 측정했으므로 전체 CER 과 직접 비교할 수 없다.

### 이 프로젝트의 선택

`[확인]` 기본값은 `transcribe.batch.model = "small"` 이다
([config.example.toml](../../config.example.toml) `[transcribe.batch]`). 교실 PC 가
CPU 전용이고 수업 길이가 길어, 정확도보다 처리 시간이 먼저 걸리는 쪽을 택했다.

`[추정]` 위 표만 보면 medium 이 한 단계 나은 선택이지만, 같은 녹음으로 비교하지 않았다.
`transcribe.batch.model` 을 바꿔 같은 수업 파일로 CER 을 재 보는 것이 순서다.

## 3. 환각은 무음에서 생긴다

`[출처]` 비음성 구간이 긴 파일일수록 환각이 더 자주 나타났고, 환각이 발생한 파일의
평균 비음성 시간이 그렇지 않은 파일보다 길었다. Whisper 는 음성이 거의 없는 구간에도
텍스트를 출력하며, 유튜브 자막으로 학습된 탓에 자막 상투어("시청해주셔서 감사합니다")를
지어낸다.

강의 녹화는 판서 시간·질문 대기·쉬는 시간처럼 무음이 길어 이 조건에 정확히 들어맞는다.

### 억제책 네 층

`[출처]` 자료가 제시한 순서. 앞 단계가 더 효과가 크다.

1. **VAD 로 무음을 Whisper 에 넘기지 않는다** — 가장 직접적. 자세히는 [02-vad.md](02-vad.md).
   WhisperX 는 VAD 로 먼저 나눈 뒤 전사해 긴 오디오의 품질과 속도를 함께 개선했다고 보고한다.
2. **디코딩 설정** — 아래 4절.
3. **용어 프롬프트·파인튜닝** — 전공 용어 표기를 맞춘다. 비음성 오디오와 빈 전사문을
   학습에 포함해 비음성 환각을 80% 이상 줄였다는 보고가 있으나, 그 수치는 한국어 강의가
   아닌 평가 조건에서 얻은 값이다.
4. **후처리 필터** — 반복·상투어·저신뢰 구간을 걸러낸다.

## 4. 디코딩 설정

`[출처]` 비음성 오디오 실험에서 **beam size 를 높이면 환각이 늘었고 beam 1 에서
환각률이 가장 낮았다.** 같은 연구에서 `hallucination silence threshold` 로 얻은 개선은
제한적이었다.

`[출처]` 긴 오디오에서 이전 세그먼트의 전사 결과를 문맥으로 계속 쓰면 환각과 반복이
누적된다. `condition_on_previous_text=False` 가 그 비교 대상 설정이다.

`[출처]` temperature 는 **0 을 기준점으로 두고 소수의 후보값을 같은 평가 세트에서
비교**하라고만 했다. "무조건 높여 환각을 해결하려 하면 안 된다"고 경계한다. 한국어 강의에
최적인 값은 자료에 없다.

### 이 프로젝트의 설정과 그 근거

`[확인]` `[transcribe.decode]` 로 전부 노출돼 있다
([batch.py](../../src/syncnote/transcribe/batch.py) `DecodeOptions`).

| 키 | 기본값 | 근거 |
|---|---|---|
| `beam_size` | `1` | 위 환각률 보고 |
| `temperature` | `[0.0, 0.2, …, 1.0]` | 첫 값 0 으로 결정적 시작 + 반복 루프 탈출구 유지 |
| `condition_on_previous_text` | `false` | 반복 누적 차단 |
| `no_speech_threshold` | `1.0` (끔) | 내부 건너뛰기는 흔적을 안 남김 — 아래 4.1 |

**`[확인]` temperature 를 단일 `0.0` 으로 고정하면 안 된다.** 2026-12-11 실측에서 그렇게
했더니 Whisper 의 '온도 올려 재시도' 가 꺼져, VAD 를 끈 61초 오디오가
`"1. 2. 2. 3. 3. 4. 5. 5. 5…"` 로 무너졌다(핵심어 적중 9/11 → 5/11). 그 재시도가 반복
루프의 탈출구다. 자료가 말한 '결정적 디코딩' 은 사다리의 첫 값이 0 이면 이미 만족된다.

`[확인]` 이전 문맥 전달이 반복의 원인이라는 것은 이 코드베이스가 이미 알고 있었다 —
[cleanup.py](../../src/syncnote/transcribe/cleanup.py) 의 주석이 그렇게 적어 두고도
설정은 `True` 로 박혀 있었다. 원인을 알면서 증상만 사후에 걸러 온 상태였다.

### 4.1 실제 강의 녹음으로 비교 (2026-12-11)

`[확인]` 42분 강의 녹음(AAC 22kHz 모노), small·int8·CPU, VAD 켬(상태 30초 초기화 —
[02-vad.md §3.1](02-vad.md#31-긴-녹음에서-vad-가-말소리-없음-에-고정되는-결함)),
같은 cleanup. VAD 는 셋 다 25분 20초를 남겼다.

| 설정 | 처리 시간 | 남긴 구간 | 덮은 시간 | 반복 루프로 버림 | 흔적 없이 사라진 30초 창 |
|---|---|---|---|---|---|
| 이전: beam 5 + 문맥 유지 | 1467초 | 714 | 18.7분 | **77** | 기준 |
| 신규: beam 1 + 문맥 끊음 | **426초** | 354 | 15.7분 | 3 | **10개** (665자) |
| 신규 + 내부 건너뛰기 끔 | 650초 | 393 | 15.3분 | 0 | **2개** (둘 다 반복 잡음) |

읽는 법:

- 이전 설정의 반복 루프 77개는 문맥 전달이 만든 것이고, 신규 설정에서 사라졌다.
  처리 시간도 1/3 이 됐다.
- **그러나 신규 설정은 실제 강의를 흔적 없이 지웠다.** 사라진 창 10개 중 5개는 진짜
  강의 문장이었다(예: 29:30 "이렇게 보여주고. 그리고 또 하나 더 보여주고."). 문맥을 끊으면
  확신도(`avg_logprob`)가 떨어져 faster-whisper 내부의 '무음 건너뛰기'
  (`no_speech_prob > 0.6` 그리고 `avg_logprob < -1.0`) 에 더 많이 걸리는데, 여기서 건너뛴
  구간은 cleanup 을 거치지 않아 **`review.json` 에도 남지 않는다.**
- 내부 건너뛰기를 끄자(`no_speech_threshold = 1.0`) 흔적 없는 손실은 반복 잡음 2개뿐이었고
  ("콧구를 콧구를…", "이렇게 이렇게…"), 나머지는 모두 `review.json` 으로 갔다. 그래서 이를
  기본값으로 했다.

`[확인]` **남은 문제 — 이 녹음에서 `no_speech_prob` 는 믿을 수 없다.** 위 세 번째 설정에서
`review.json` 으로 간 것 중에는 11문장이 이어진 실제 수업(14:00, 영어 통화 롤플레이:
"전화가 너무 많아졌어요… 제 숫자는 501, 555…")이 있었다. 실제 말소리의 `no_speech_prob` 가
0.70~0.86 이었다. 교실 잡음 속 원거리 마이크에서는 이 값이 높게 나온다. cleanup 의
`no_speech_prob` 규칙(결합 규칙·짧은 구간 규칙)은 **바꾸지 않았다** — 녹음 하나로 임계값을
정하면 과적합이다. 지금은 버린 것이 `review.json` 에 남으므로 사람이 확인할 수 있다.

`[확인]` **혼합 언어 수업.** 이 강의는 영어와 한국어를 섞는데 `language = "ko"` 로
고정돼 있어, 영어 구간이 "하이, 비스, 이슈, 오마, 루퀴나" 처럼 한국어 소리로 적혔다.
시간표의 수업별 `language` 에 `"ko+en"`(한국어 설명 + 영어가 섞이는 수업)을 지정할 수
있으나([config.example.toml](../../config.example.toml) 시간표 절), 그 효과는 측정하지 않았다.

## 5. 후처리 — 지우지 말고 '검토 필요' 로

`[출처]` 자료가 제시한 판정:

```
if 음성 구간이 없음        -> empty
if 반복 비율 > 임계값       -> review
if 환각 문구 패턴에 일치    -> review
if avg_logprob < 임계값     -> review
else                       -> confirmed
```

핵심 원칙 두 개:
- **의심 결과는 삭제하지 말고 검토 상태로 따로 저장한다.** 낮은 신뢰도 구간은 원본
  오디오와 함께 다시 확인해야 한다.
- 일반적인 단어까지 환각 목록에 넣으면 실제 발화가 지워진다. 단순 문자열 삭제로
  확정하면 안 된다.

`[확인]` 이 프로젝트는 `[transcribe.cleanup]` 에서 다음을 적용한다 — 표기형(`[음악]`,
`♪♪♪`), 알려진 상투어 22종 정확 일치, `no_speech_prob` 임계값, Whisper 자체 결합
규칙(`no_speech_prob > 0.6` **그리고** `avg_logprob < -1.0`), 2단어 이하 짧은 구간의
낮은 기준, 연속 반복 횟수.

`[확인]` 버린 구간은 `<파일>.review.json` 으로 남는다(시각·본문·이유·`no_speech_prob`·
`avg_logprob`). 예전에는 DEBUG 로그로만 흘러가, 환각을 지운 것인지 교수의 실제 말을
지운 것인지 뒤에 확인할 길이 없었다. `transcribe.cleanup.review_max` 로 개수를 조절한다.

## 6. 용어 프롬프트

`[출처]` 프롬프트에는 긴 문장을 넣지 말고 **강의에서 반복되는 용어와 표기 규칙만** 넣는다.
도메인 어휘로 문맥 편향을 주어 사용자 지정 어휘의 전사를 개선한 연구가 있다. 다만 그
방식이 한국어 강의의 환각률을 몇 퍼센트 줄였는지는 자료에 없다.

`[확인]` `transcribe.decode.initial_prompt` 와 `term_file`(한 줄에 한 용어)로 넣는다.
400자를 넘으면 자른다 — 프롬프트가 길면 모델이 그 문장을 따라 쓰기 시작하고, 그게 또
환각이 된다.

---

## 확정하지 못한 것

**이 목록의 값을 근거로 쓰지 마세요.**

- **한국어 강의에 최적인 모델 크기.** medium 과 large-v2 의 우열이 평가마다 뒤집힌다.
  같은 강의 녹음으로 직접 비교해야 한다.
- **환각 억제 효과의 크기.** `[확인]` 2026-12-11 실측(분홍잡음 무음 25초 + 한국어 TTS
  11초 + 무음 25초, tiny, CPU)에서 **환각이 아예 발생하지 않아** 비교가 불가능했다.
  자료가 인용한 환각 감소 효과는 이 환경에서 재현되지 않았다. 또 VAD 를 켠 기본 상태에서는
  신·구 디코딩 결과가 **완전히 동일**했다(VAD 가 무음을 먼저 걷어내므로). 즉 디코딩 설정은
  VAD 가 소음을 음성으로 오판한 구간에서만 값을 한다.
- **beam 1 의 정확도 비용.** 같은 오디오를 두 번 돌렸을 때 조합별 핵심어 적중이
  9~10/11 사이에서 흔들려(temperature 사다리가 결정성을 깨므로) 차이를 분리할 수 없었다.
  1차: beam5+문맥유지 9, beam5+문맥끊음 9, beam1+문맥유지 9, beam1+문맥끊음 10.
  2차: 네 조합 모두 9. 다만 beam1+문맥유지는 앞머리에 군더더기 구간을 한 번 만들었다.
- **임계값의 정답.** `no_speech_threshold`, `max_repeats`, `review_max`, VAD 파라미터는
  모두 실제 강의 녹음으로 조정해야 한다. 자료에 검증된 한국어 강의용 수치가 없다.
- **모델별 메모리 요구량과 실제 처리 속도.** 자료에 없다. 이 프로젝트는 실측해서
  `perf_profile.json` 에 쌓는다([perf.py](../../src/syncnote/transcribe/perf.py)).

## 출처

- https://arxiv.org/html/2405.03484v1 — Adapting STT Whisper Models to Real-Time Environments
- https://dl.acm.org/doi/fullHtml/10.1145/3630106.3658996 — Careless Whisper: Speech-to-Text Hallucination Harms
- https://ojs.aaai.org/index.php/AIES/article/download/31618/33785 — 같은 주제(AIES)
- https://arxiv.org/abs/2412.10117 / https://arxiv.org/abs/2603.02252 / https://arxiv.org/abs/2604.01760
- https://arxiv.org/abs/2604.21276 / https://arxiv.org/html/2505.12969v1 / https://arxiv.org/html/2609.04561v1
- https://arxiv.org/html/2509.24613v4
- https://github.com/m-bain/whisperx — VAD 선분할 후 전사
- https://community.openai.com/t/hallucination-on-audio-with-no-speech/324010
- https://www.hyperwhisper.com/docs/hallucinations
- https://superwhisper.com/docs/common-issues/hallucinations
- https://soniox.com/wiki/asr-hallucinations
- https://www.dograh.com/feeds/blog/whisper-hallucination-silence
- https://www.popularai.org/p/whisper-hallucinations-during-silence
- https://www.yaps.ai/blog/whisper-hallucination
- https://dev.to/nareshipme/whisper-hallucination-on-silence-why-your-transcript-loops-the-same-phrase-2pg4
- https://loronote.com/ko/blog/how-accurate-is-whisper
- https://northflank.com/blog/best-open-source-speech-to-text-stt-model-in-2026-benchmarks
- https://medium.com/@enerzai/small-models-big-heat-conquering-korean-asr-with-low-bit-whisper-5836ccd476dd
- https://scienceon.kisti.re.kr/srch/selectPORSrchArticle.do?cn=JAKO202330043250854
- https://www.eksss.org/archive/view_article?pid=pss-15-3-83
- https://doi.org/10.21848/asr.260227
- https://doi.org/10.1109/sped59241.2023.10314867
- http://www.kjorl.org/upload/pdf/kjorl-hns-2026-00052.pdf
- https://hal.science/hal-05720571v1
- https://www.degruyterbrill.com/document/doi/10.1515/comp-2025-0060/html
