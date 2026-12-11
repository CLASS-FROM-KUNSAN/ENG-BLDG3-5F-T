# 주석과 평가 — 자료 설계 원칙

전사·운율 주석 자료를 **나중에 비교할 수 있게** 저장하는 방법. 자료에서 가장 구체적이고
가장 재사용 가치가 높은 부분이다 — 여기 적힌 원칙 몇 개는 운율 주석을 하지 않아도
이 프로젝트의 전사 결과 저장에 바로 쓰인다.

표기는 [RISKS.md](../RISKS.md) 관례 — `[확인]` / `[출처]` / `[추정]`.

---

## 1. 지금 바로 쓰이는 원칙 네 개

이 네 개는 운율 주석과 무관하게 적용된다. `[확인]` 표시된 것은 이미 코드에 들어갔다.

### (1) 관찰과 해석을 분리한다

`[출처]` 음향값을 바로 라벨로 바꾸지 않는다. `observation`(측정값) / `interpretation`(판정)
/ `adjudication`(합의)을 **따로** 저장한다. 그러면 "측정하지 못했다"와 "단서가 없었다"를
구분할 수 있다.

`[확인]` 전사에 적용한 형태 — 세그먼트에 판정(`status`)만 남기지 않고 **관찰값**
(`no_speech_prob`, `avg_logprob`)을 같이 적는다
([formats.py](../../src/syncnote/transcribe/formats.py)). 예전에는 판정만 남고 관찰값은
로그로 흘러가, 임계값이 맞았는지 뒤에 따질 수 없었다.

### (2) 결측과 관찰 불가능성을 같은 `null` 로 묶지 않는다

`[출처]` **F0 를 추출하지 못한 것**과 **F0 변화가 관찰되지 않은 것**은 다른 상태다.

```json
{ "f0_value": null, "f0_status": "UNMEASURABLE",
  "pause_duration_ms": 0, "pause_status": "OBSERVED_NONE" }
```

`[확인]` 같은 구분이 이 프로젝트의 무음 판정에도 필요했다 — `[system]` 트랙의 전 구간
무음은 "재생 중인 것이 없음"(정상)이고, 마이크의 비트 단위 0 은 "신호 경로 없음"(고장)이다.
레벨만 보면 둘이 같다([01-recording-quality.md](01-recording-quality.md) 6절).

### (3) 정답 주석과 모델 예측을 같은 필드에 덮어쓰지 않는다

`[출처]` 모델이 다시 학습되면 예측은 바뀌지만 **원본 주석과 주석 정책은 보존**돼야 한다.

```json
{ "gold_annotation": { "boundary_level": "AP" },
  "model_prediction": { "model_id": "...", "probability": 0.62 } }
```

### (4) 쓴 설정과 버전을 레코드에 적는다

`[출처]` `schema_version` 과 `annotation_policy_version` 을 각 레코드에 저장한다. 같은
`AP` 값이라도 판정 규칙이 달라지면 이전 결과와 직접 비교할 수 없다.

`[확인]` 전사에 적용한 형태 — `meta` 에 모델·언어·디코딩·VAD 설정을 적는다
([batch.py](../../src/syncnote/transcribe/batch.py)). 설정을 바꿔 비교하려면 결과 파일에
설정이 있어야 한다.

## 2. 낮은 확률은 지우지 말고 검토로 보낸다

`[출처]` 확률이 낮거나 두 등급이 비슷하면 `review_flag` 를 자동으로 세운다.

```json
{ "label": "AP", "probability": 0.57,
  "alternative_probabilities": { "NONE": 0.34, "IP": 0.09 }, "review_flag": true }
```

`[출처]` 모델이 무엇을 예측했는지보다 **그 확률이 실제 정답 비율과 맞는지**(확률 보정)도
확인해야 한다.

`[확인]` 이 프로젝트의 `<파일>.review.json` 이 같은 원칙이다
([03-whisper-korean.md](03-whisper-korean.md) 5절). 다만 확률 보정은 하지 않는다 —
그러려면 사람이 만든 기준 전사가 필요하다.

## 3. 평가 지표를 하나로 합치지 않는다

`[출처]` 단일 F1 로는 부족하다. 층위별로 나눈다.

| 평가 층위 | 측정값 | 목적 |
|---|---|---|
| 경계 존재 | 있음/없음 F1 | 후보 검출 성능 |
| 경계 등급 | AP·IP macro-F1 | 운율 단위 구분 성능 |
| 경계 위치 | 평균 절대 오차 | 시간 정렬 정확도 |
| 형태소 보존 | 조사·어미 보존율 | 문법 단위 손상 여부 |

`[출처]` 오류 유형도 세분한다 — **경계를 놓친 것**과 **경계는 찾았지만 등급을 틀린 것**
(`LEVEL_CONFUSION`)은 의미가 다르다.

## 4. 계층 주석 — 층을 통합하지 않는다

`[출처]` 운율·문장·절·어절 단위를 한 계층으로 합치지 말고 **서로 연결된 층**으로 저장한다.
AP 는 IP 보다 작은 단위이고, 운율 층위와 문법 층위는 어긋날 수 있다.

```json
{ "annotation_layers": {
    "prosodic":  [{ "unit_id": "P001", "level": "AP", "start_time": 2.410 }],
    "syntactic": [{ "unit_id": "C001", "level": "CLAUSE", "start_time": 2.410 }] } }
```

`[출처]` 겹침·비음성 활동(학생 질문·웃음·기침·박수·판서)도 **경계 등급과 별도 층**에
기록한다. 강의 녹음을 균질한 음성 자료로 취급하면 안 된다.

`[출처]` 경계 위치를 한 점으로만 저장하지 않는다. **후보 영역**(`candidate_interval`)과
최종 시점(`boundary_time`)을 따로 둬야 짧은 음절·연음·겹침에서 판정 근거가 남는다.

## 5. 형태소와 경계의 연결

`[출처]` 운율 경계가 형태소 경계를 **잘못 가르는지** 확인해야 한다. 조사나 어미가 어간과
분리되면 음성적으로는 약한 경계처럼 보여도 전사 단위가 문법적으로 손상된다.

```json
{ "morpheme_alignment": { "left": ["개념", "을"], "right": ["설명", "하", "면"],
    "boundary_splits_morpheme": false, "boundary_splits_eojeol": true } }
```

## 6. 주석자 절차와 합의

`[출처]` 순서가 중요하다 — 단서 관찰과 최종 등급을 **한 번에** 결정하면 주석자가 자기
초기 해석에 고정된다.

1. 발화자와 비음성 활동을 **먼저** 표시
2. 후보 영역과 관찰 단서를 기록
3. 문장·절·어절 경계를 별도로 주석
4. `NONE` / `AP` / `IP` / `UNCERTAIN` 중 최종 등급 선택
5. 불일치는 사례군으로 묶어 합의, 제3 주석자 투입

`[출처]` 불일치를 **최종 라벨 하나로 눌러 담지 말고 해석 집합으로 보존**하는 선택지도 있다.
카파 통계량은 신뢰구간과 함께 보고하고, 라벨 빈도와 카파 해석을 분리한다(희귀 라벨은
카파를 왜곡한다).

`[출처]` 주석 출처를 기록한다 — 누가·언제·어떤 도구로, 검토자는 누구인지, 수정 이력까지.

## 7. 배포용과 내부용 스키마를 나눈다

`[출처]` 외부 배포용에는 개인정보와 원본 음성 식별 정보를 **제외**하고, 내부 분석용에는
변경 이력과 검토 메모를 보존하는 2중 구조.

```json
{ "release_record": { "speaker_id": "SPK_ANON_03", "audio_reference": "restricted" } }
```

`[확인]` 이 프로젝트에 직접 걸리는 항목이다. 저장소가 공개이고 incident 이슈가 자동
게시되므로, 무엇을 남기는지 따로 봐야 한다([RISKS.md](../RISKS.md),
[incidents.py](../../src/syncnote/incidents.py) 의 가리기 규칙).

## 8. 평가용 JSON Schema

`[출처]` 자료에 **완전한 JSON Schema 두 벌**이 있다.

**(가) 강의 전사 평가용** — 최상위 필수: `evaluation_metadata`, `utterance_segments`,
`boundary_metrics`, `morpheme_preservation_details`.
`evaluation_metadata` 필수: `evaluation_id`, `audio_id`, `reference_transcription_id`,
`system_transcription_id`, `language`(const `"ko"`), `evaluation_unit`
(`utterance`/`sentence`/`morpheme`), `created_at`. 선택: `lecture_type`
(`explanation`/`question_answer`/`board_writing`/`mixed`/`unknown`), `annotation_version`.
`boundary_metrics` 필수: `sentence_boundary_metrics`, `boundary_cutting_metrics`,
`particle_preservation_metrics`, `ending_preservation_metrics`,
`particle_ending_complete_preservation_f1`.

**(나) 오류 분석용** — 최상위 필수: `schema_version`(const `"1.0.0"`), `evaluation_id`,
`lecture_metadata`, `annotation_policy`, `reference`, `prediction`, `errors`, `metrics`.
`lecture_metadata` 필수: `lecture_id`, `language`(const `"ko-KR"`), `course_domain`,
`segment_type`(`lecture_explanation`/`student_question`/`instructor_answer`/
`board_writing`/`slide_transition`/`discussion`/`mixed`), `recording_condition`.

`[확인]` 이 스키마를 파일로 넣지 않았다. 쓸 데가 아직 없다 — 기준 전사(reference)가
없으면 평가 레코드를 만들 수 없고, 기준 전사를 만드는 것이 사람의 일이다. 필요해지면
위 필수 필드 목록에서 시작하면 된다.

`[추정]` 두 스키마는 `additionalProperties: false` 를 쓴다. 엄격해서 좋지만, 필드를
늘릴 때마다 버전을 올려야 한다 — 그래서 1절 (4)의 `schema_version` 이 짝으로 필요하다.

## 9. 사람이 다시 본 경계를 자동 결과와 합치기

`[출처]` 오프라인 재검토 결과는 **기존 자동 경계를 덮어쓰지 않는다**
(`오프라인-재검토-시-기존-경계와-어떻게-병합해.txt`). 자동 분할 `auto_v1`, 재검토
`review_v1`, 병합 결과 `merged_v1` 처럼 버전을 나눠 저장하고, 자동 결과는 후보로 남긴 채
사람이 확인한 경계만 현재 유효 버전으로 올린다. 1절 (3) '정답과 예측을 같은 필드에
덮어쓰지 않는다' 를 경계 단위에 적용한 것이다.

병합 우선순위:

1. **사람이 확정한 경계** — 자동 경계보다 우선. 이후 모델 재실행이 덮어쓰지 못하게 한다.
2. **사람이 보류한 경계** — 자동 경계를 지우지 않고 `review` 상태로 둔다.
3. **자동 경계** — 사람이 아직 보지 않은 구간에서만 유효.
4. **사라진 경계** — 실제로 지우지 않고 `superseded`/`rejected` 와 사유·수정 주체를 남긴다.

| 충돌 | 처리 |
|---|---|
| 시점만 다름 | 사람의 시점을 채택하고 기존 시점은 이력으로 보존. **평균 내지 않는다** |
| 경계 추가 | 오프라인 경계를 새 경계로 추가 |
| 경계 삭제 | 기존 경계를 `superseded` 로 바꾸고 사유 기록 |
| 유형 불일치 | 문장 경계와 화자 전환 경계를 별도 객체로 유지 |

병합 뒤 검사: 모든 경계가 같은 전역 시간축인가, `start < end` 위반이 없는가, 한 화자의
경계가 다른 화자 경계를 지우지 않았는가, 겹침 구간이 사라지지 않았는가, 경계 주변 첫·끝
음절이 전사에 남았는가, 변경 목록(추가·이동·삭제·유형 변경 수), 그리고 **사람 확정 결과가
다음 자동 실행에서도 유지되는지 회귀 검사.**

`[확인]` 이 프로젝트에는 경계를 사람이 고치는 단계가 없다. 가장 가까운 것은
`<파일>.review.json` 인데, 지금은 사람이 읽기만 하고 되먹임 경로가 없다.

---

## 확정하지 못한 것

**이 목록의 값을 근거로 쓰지 마세요.**

- **카파 목표값.** 자료는 신뢰구간과 함께 보고하라고만 한다. 합격선이 없다.
- **주석자 수와 합의 횟수.** 자료가 제3 주석자를 권하지만 몇 명이 필요한지는 없다.
- **스키마를 이 프로젝트에 넣어야 하는지.** `[추정]` 기준 전사가 생기기 전에는 빈 구조만
  남는다. 넣는 시점은 "사람이 한 수업을 정확히 전사해 둔 뒤"가 맞다고 본다.
- **능동 학습의 효과.** 자료가 불확실 구간 우선 선택을 권하지만 측정값은 없다. 누적 편향
  문제도 함께 지적한다.

## 출처

- https://json-schema.org/ — JSON Schema
- https://site.hanyang.ac.kr/documents/11105253/13205893/Cho_Cambridge_Handbook_Korean+Linguistics_Chapter+9_2021_updated.pdf
- http://journal.kasell.or.kr/xml/42334/42334.pdf
- https://www.eksss.org/archive/view_article?pid=pss-18-1-65
- https://doi.org/10.5334/labphon.48
- https://www.isca-archive.org/speechprosody_2002/chung02_speechprosody.pdf
- https://www.isca-archive.org/speechprosody_2012/you12_speechprosody.html
- https://www.mdpi.com/2079-9292/10/19/2371
- https://hdl.handle.net/10371/227889
- https://www.frontiersin.org/journals/psychology/articles/10.3389/fpsyg.2024.1352280/full
