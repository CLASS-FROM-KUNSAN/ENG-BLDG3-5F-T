# 실시간 오디오 송출 — Tailscale + GitHub 이슈

PC 에서 나는 소리(또는 마이크)를 실시간으로 내보내고, **접속 토큰이 담긴
링크를 받은 사람**만 듣게 합니다. 듣는 사람은 **Tailscale 앱이 없어도** 됩니다.
Tailscale 은 송출하는 PC 에만 있으면 되고, `tailscale funnel` 이 그 PC 의
오디오 서버를 HTTPS 링크로 엽니다. 링크가 생길 때마다 저장소 이슈로
올라가므로, 듣는 사람은 이슈 알림만 보고 들어오면 됩니다.

```
소리 ─▶ ffmpeg (mp3/aac) ─▶ 내장 오디오 서버 (127.0.0.1:8765, 토큰 검사)
                               │
                   tailscale funnel (HTTPS, 송출 PC 에서)
                               │
     https://<기기>.<tailnet>.ts.net/live?t=<토큰>  ──▶  GitHub 이슈
```

```sh
python -m syncnote stream link       # 먼저: Tailscale 상태와 만들어질 링크 점검
python -m syncnote stream start      # 송출 시작 (Ctrl+C 로 멈춤)
python -m syncnote stream schedule   # 시간표대로 수업마다 송출
python -m syncnote stream start --dry-run   # 이슈는 만들지 않고 내용만 출력
python -m syncnote stream cleanup    # 강제 종료로 남은 tailscale serve/funnel 끄기
```

Windows 는 `scripts\stream_now.bat`, macOS·Linux 는 `scripts/stream_now.sh`.

---

## 준비

1. **Tailscale** — 송출 PC 에만 필요합니다. pip 패키지가 아니라서
   `requirements.txt` 가 아니라 `scripts\setup.bat` 이 `winget` 으로 설치하고,
   설치·점검 창(setupcheck)이 빠졌는지 확인합니다. 설치 후 한 번 로그인
   (`tailscale up`). **듣는 사람은 설치할 것이 없습니다.**
2. 관리 콘솔(DNS 탭)에서 **MagicDNS** 와 **HTTPS Certificates** 켜기.
   처음 `tailscale funnel` 을 쓰면 Funnel 허용 링크가 한 번 나옵니다 —
   열어서 허용하세요(tailnet 정책의 `funnel` 속성).
3. **GitHub 토큰** (`python -m syncnote secrets set github`). 이슈 쓰기 권한이
   있어야 합니다(classic: `repo`, fine-grained: Issues read/write).
4. `python -m syncnote stream link` 로 점검.

---

## 오디오 서버 고르기 — `[stream] server`

| 값 | 무엇 | 설치 | 접속 토큰 |
|---|---|---|---|
| `builtin` (기본) | 파이썬 표준 라이브러리 HTTP 서버. 청취자마다 큐를 따로 두고 느린 청취자만 끊음 | 없음 | 됨 |
| `icecast` | [Icecast](https://icecast.org/) — 오픈소스 스트리밍 서버. ffmpeg 가 `icecast://` 로 밀어 넣음 | Icecast 를 따로 띄움 + `secrets set icecast` | Icecast 쪽 인증 사용 |

청취자가 많거나 Icecast 의 기능(통계, 중계, 대체 마운트)을 쓰고 싶으면
`icecast`, 아니면 `builtin` 으로 충분합니다.

`builtin` 의 주소:

| 경로 | 내용 |
|---|---|
| `/live?t=…` | 오디오 스트림 (`path` 로 바꿀 수 있음) |
| `/?t=…` | 재생 페이지 (`player_page = false` 로 끔) |
| `/status?t=…` | 청취자 수 JSON |

코덱은 `mp3`(기본)와 `aac`(ADTS) 입니다. 둘 다 중간에 들어온 청취자도
바로 재생됩니다. 말소리는 `bitrate_kbps = 64` 로도 충분합니다.

## 소리 받기 — `source`, `capture`

| `source` | 무엇이 들어가나 | 언제 |
|---|---|---|
| `mic` | 교실에서 말하는 소리 | **기본**. 수업을 중계할 때 |
| `system` | PC 가 재생하는 소리(스피커 루프백) | 온라인 강의·영상을 PC 로 틀어 줄 때 |

둘은 **배타적**입니다(합치지 못합니다). 기본이 `mic` 인 이유: `system` 은 PC 가 재생하는
소리만 보내므로 교실에서 하는 말이 **한 마디도** 들어가지 않습니다.

| `capture` | 어떻게 | 언제 |
|---|---|---|
| `soundcard` | 녹화기와 같은 장치 선택. **WASAPI 루프백** 포함 | Windows 에서 스피커 소리(`source = "system"`)를 보낼 때는 이것만 됩니다 |
| `ffmpeg` | ffmpeg 가 장치를 직접 엶 (dshow / avfoundation / pulse) | soundcard 가 없는 맥·리눅스 |
| `auto` | soundcard 가 있으면 soundcard | 기본 |

`device` 는 비우면 기본 장치입니다. 이름은 `python -m syncnote devices` 로 확인.

### 마이크 송출이 조용히 비지 않도록

`source = "mic"` 이고 `device` 를 비웠을 때, OS 기본 마이크를 **그대로 믿지 않습니다**.
`mic_auto_select = true`(기본)면 송출 시작 전에 마이크를 시험해 신호가 없는 장치를 건너뜁니다.

> 2026-12-10 실기 PC 의 OS 기본 마이크는 `마이크 배열 (Audio Share)` 라는 가상 장치로
> 신호가 **비트 단위 0** 이었습니다. 자동 선택이 없으면 매번 그 죽은 장치로 시작해
> `min_uptime_sec` 만큼 버린 뒤에야 대체 마이크를 찾습니다.

레벨 판정은 `silent_peak`(기본 `1e-4`, -80 dBFS)로 합니다. **거부가 아니라 순위 강등**이라,
끝내 더 나은 장치가 없으면 약한 장치로라도 송출을 시작합니다 — 무음 감지로 수업을 통째로
비우지 않기 위해서입니다.

마이크는 대개 작습니다(실측: 강의실 PC -58~-79 dBFS, 노트북 내장 -74.7 dBFS).
그래서 `mic_auto_gain = true`(기본)가 `dynaudnorm` 으로 키웁니다 — 실측 **peak +28.5 dB**
(-74.7 → -46.2 dBFS). `mic_auto_gain_max_db = 40` 이 필터가 낼 수 있는 최대치입니다.

---

## Tailscale 노출 방식 — `[stream.tailscale] mode`

| mode | 링크 | 듣는 사람에게 필요한 것 | 비고 |
|---|---|---|---|
| `funnel` (기본) | `https://기기.tailnet.ts.net/live?t=토큰` | **링크만** (Tailscale 앱 없어도 됨) | 서버는 127.0.0.1 에만 열림. 토큰 필수(`require_token = true`, `server = "builtin"`), `https_port` 는 443/8443/10000 |
| `serve` | `https://기기.tailnet.ts.net/live?t=토큰` | 같은 tailnet + Tailscale 앱 | 서버는 127.0.0.1 에만 열림. HTTPS 인증서 자동 |
| `direct` | `http://기기.tailnet.ts.net:8765/live?t=토큰` | 같은 tailnet + Tailscale 앱 | 서버를 Tailscale IP 에 직접 엶. 평문 HTTP, 방화벽 허용이 필요할 수 있음. IP 가 바뀌면 서버도 새 IP 로 다시 엶 |

`funnel` 에서는 링크의 토큰이 유일한 열쇠라서, 토큰을 끄거나(`require_token = false`)
토큰을 지원하지 않는 Icecast 와 함께 쓰면 시작하지 않습니다.

**같은 포트의 serve/funnel 은 덮어씁니다(`override_existing = true`, 기본).**
강제 종료로 남은 지난 송출의 serve 가 새 송출을 막지 않고, 한 포트에는 송출 하나만
남습니다. 같은 포트를 다른 프로그램이 쓰고 있었다면 그것도 덮어쓰고 끝날 때 끕니다
(`teardown = true`, 기본). 다른 프로그램의 serve 를 지켜야 하면 `override_existing = false`
로 두거나 `https_port = 10000` 처럼 다른 포트를 쓰세요. 끝날 때는 자기가 켠 포트만 끕니다.

`link_check_sec` 마다 tailnet 상태를 다시 읽어, 기기 이름·IP 가 바뀌어
**링크가 바뀌면** 새 링크를 다시 올립니다. Tailscale 이 잠깐 끊기면
경고만 남기고 돌아오면 다시 확인합니다.

---

## 링크 → GitHub 이슈 — `[stream.issue]`

| 언제 | 무엇을 | 설정 |
|---|---|---|
| 송출이 시작돼 `min_uptime_sec` 동안 소리가 실제로 나옴 | 새 이슈 | `title`, `body`, `labels`, `assignees`, `mentions` |
| 링크가 바뀜 | 새 이슈 + 옛 이슈 닫기 / 같은 이슈에 댓글 / 아무것도 안 함 | `on_change = "new" \| "comment" \| "none"`, `close_previous` |
| 같은 링크로 열린 이슈가 이미 있음 (토큰 고정 시) | 새로 만들지 않음 | `dedupe` |
| 송출 끝 | 길이·청취 수 댓글, 닫기 | `comment_on_stop`, `close_on_stop` |

안전장치:

- `require_private_repo = true`(기본) — public 저장소에는 올리지 않습니다.
- `include_token = false` 면 링크의 토큰을 `***` 로 가리고 올립니다.
- 장치가 틀려 바로 죽는 송출은 링크를 올리지 않습니다(`min_uptime_sec`).
- 이슈 올리기가 실패해도 송출은 멈추지 않습니다(로그에 남음).
- 라벨이 없으면 `label_color` 로 만듭니다.

제목·본문 템플릿에 쓸 수 있는 자리:

```
{link} {player} {host} {tailnet} {mode} {label} {machine}
{source} {codec} {bitrate} {started} {until} {reason} {access_note} {token_note}
```

모르는 `{이름}` 은 그대로 남깁니다(오타 하나로 송출이 멈추지 않게).

```toml
[stream.issue]
title    = "[LIVE] {label} ({started})"
body     = """
지금 송출 중입니다: {link}
기기 {host} · {codec} {bitrate}kbps
"""
labels    = ["live-stream", "lecture"]
assignees = ["seongbin45"]
on_change = "comment"
```

---

## 시간표가 최우선

`config.toml` 의 `[[recording.timetable]]` 이 송출의 시작과 끝을 정합니다.

```sh
python -m syncnote stream schedule          # 시간표대로 기다렸다가 수업마다 송출
python -m syncnote stream schedule --show   # 송출할 수업만 보기
```

- 수업 시간 안이면 송출은 **그 수업이 끝나는 시각에 끝납니다.** 그 전에는
  최대 송출 시간, 청취자 없음, 장애 어느 것으로도 멈추지 않습니다.
- `stream start` 를 수업 중에 켜면 그 수업 끝에 맞춰 끝나고, 이름도 수업
  이름이 됩니다. 수업 밖에서 켠 송출이 수업 시간에 들어가면 그 수업을
  넘겨받습니다(이슈에 댓글).
- 수업마다 새 토큰 → 새 링크 → 새 이슈입니다.
- `timetable_slots = ["자료구조"]` 로 송출할 수업만 고르고,
  `pre_roll_minutes` / `post_roll_minutes` 로 앞뒤 여유를 줍니다.
- 작업 스케줄러: `register_tasks.ps1 -Stream` 이면 로그온 시
  `stream_schedule.bat` 이 창 없이 떠서 기다립니다.

### 상시 송출은 기본으로 켜져 있습니다

`[stream] schedule_enabled = true`(기본)면 로그온 때 `StreamSchedule` 작업이 **자동 등록**되고,
지워지거나 꺼져도 다시 등록됩니다. 수업마다 사람이 송출을 시작하는 것을 잊으면 그 수업은
통째로 중계되지 않고 끝나고서야 알기 때문입니다.

`[[recording.timetable]]` 이 비어 있으면 송출할 시간대가 없어 **아무 일도 일어나지 않습니다.**
즉 시간표를 채우는 순간부터 수업마다 자동으로 나갑니다.

> **노출 주의.** 기본 `mode = "funnel"` 은 **링크만 있으면 누구나** 들을 수 있는 공개
> 주소입니다(URL 의 토큰이 유일한 열쇠). 게다가 `[stream.issue] enabled` 가 기본 `true` 라
> 그 링크가 GitHub 이슈로 자동 게시됩니다. 교실 소리가 자동으로 공개된다는 뜻이므로,
> 교실에 그 사실을 알리고 쓰세요.
>
> | 하고 싶은 것 | 설정 |
> |---|---|
> | tailnet 안에서만 듣게 | `[stream.tailscale] mode = "serve"` |
> | 링크 자동 게시 끄기 | `[stream.issue] enabled = false` |
> | 상시 송출 자체를 끄기 | `[stream] schedule_enabled = false` |

## 멈춤 조건 — 기본은 전부 없음

| 설정 | 기본 | 뜻 |
|---|---|---|
| `max_duration_minutes` | `0` (없음) | 닿으면 `on_max_duration` 대로 |
| `on_max_duration` | `"rollback"` | 멈추지 않고 인코더를 새로 띄워 이어 감(아래 롤백). `"stop"` 이면 멈춤 |
| `idle_stop_minutes` (`--idle-stop`) | `0` (없음) | 청취자가 이만큼 없으면 멈춤 |
| `restart_on_failure` | `0` (무제한) | 연속 복구 실패 허용 횟수 |
| `max_listeners` | `0` (무제한) | 동시 청취자 상한 |
| `client_buffer_kb` | `2048` | 이만큼 밀린 청취자 **한 명만** 끊음(송출은 계속) |
| `-m` (명령줄) | — | 직접 준 길이는 '그만큼만' 이라는 뜻이라 멈춤 |

시간표 수업 중에는 `"stop"` 이든 `idle_stop_minutes` 든 무시하고 수업 끝까지 갑니다.

## 롤백 — 멈추지 않고 되돌리기

다음이 생기면 세션을 끝내지 않고 **마지막으로 잘 돌던 상태로 되돌려** 다시 띄웁니다.
토큰·링크·이슈는 그대로라 듣는 사람은 같은 링크로 다시 연결하면 됩니다.

| 무엇이 | 어떻게 되돌리나 |
|---|---|
| 인코더(ffmpeg)가 죽음, 소리가 안 나옴 | 마지막으로 소리가 나온 장치 → 설정한 `device` → 기본 장치(`fallback_default_device`) 순으로 다시 띄움 |
| 최대 송출 시간 도달 (`on_max_duration = "rollback"`) | 새 인코더로 순환. 장시간 송출의 누적 문제를 끊음 |
| `tailscale serve` 설정이 사라짐 | 다시 켬 |
| 오디오 서버 스레드가 멈춤 | 같은 주소로 다시 엶 |
| Tailscale IP 변경 (direct) | 새 IP 로 서버를 다시 엶 + 새 링크 이슈 |
| Tailscale 연결 끊김 | 송출은 계속, 돌아오면 링크 재확인 |
| 시작할 때 Tailscale 미연결 | 송출을 먼저 띄우고, 연결되면 링크를 올림 |

복구가 실패하면 `restart_backoff_sec`(5초)부터 두 배씩
`restart_backoff_max_sec`(120초)까지 늘려 가며 계속 시도합니다.
장치 이름이 틀렸거나 장치가 빠진 경우는 기본 장치로 내려가 이어 갑니다(로그에 경고).
'Windows 에서 ffmpeg 로 스피커 소리' 처럼 **조합 자체가 안 되는 설정**만은 다시
해도 같으니 바로 알려 주고 멈춥니다.

`comment_on_rollback = true` 면 복구할 때마다 이슈에 댓글을 답니다.
끝날 때 댓글에는 복구 횟수가 항상 들어갑니다.

### 실기 확인 (2026-11-16, Windows 11, Tailscale 1.104)

`https_port = 10000`, 시간표 18:38–18:43, `max_duration_minutes = 0.75` 로 실제 이슈를 올렸습니다.

- 18:40:11 이슈 생성, tailnet 주소로 재생 확인
- ffmpeg 를 강제로 죽임 → 5초 뒤 롤백 완료, **같은 링크로 다시 재생**
- 0.75분마다 순환 롤백 2회 (멈추지 않음)
- 18:43:00 시간표 끝에 정확히 종료, serve 10000 끔, 이슈에
  "시간표 종료 · 3분 · 청취 2회 · 롤백 3회" 댓글 후 닫힘

## 접속 토큰

`require_token = true`(기본)면 링크 끝에 `?t=<토큰>` 이 붙고, 토큰이 틀리면
403 입니다. 기본 `funnel` 에서는 끌 수 없습니다. `token` 을 비우면 송출마다 새로 만듭니다(권장) — 지난 이슈의
링크로는 다음 송출을 들을 수 없습니다. 고정하려면 12자 이상을 적으세요.

## 듣는 쪽

- 브라우저: 이슈의 **재생 페이지** 링크
- VLC: 미디어 > 네트워크 스트림 열기 > **듣기** 링크
- 휴대폰: 브라우저에서 링크 (기본 `funnel`). `serve`/`direct` 면 Tailscale 앱으로 tailnet 에 먼저 접속

## 안 될 때

| 증상 | 원인 / 해결 |
|---|---|
| `HTTPS 443 포트를 이미 다른 것이 쓰고 있습니다` | 기존 serve/funnel. `https_port = 10000` 처럼 바꾸기 |
| `serve/funnel 은 MagicDNS 이름이 필요합니다` | 관리 콘솔 DNS 탭에서 MagicDNS·HTTPS 켜기 |
| `tailscale funnel 실패` · Funnel 이 허용되지 않음 | 출력에 나온 링크를 열어 이 기기에 Funnel 허용(tailnet 정책 `funnel` 속성) |
| `tailscale 명령을 찾지 못했습니다` | `scripts\setup.bat` 다시 실행(winget 으로 설치) |
| direct 모드인데 다른 기기에서 안 열림 | Windows 방화벽에서 Python 의 개인/공용 네트워크 허용 |
| 링크는 열리는데 무음 | `source`/`device` 확인 (`python -m syncnote devices`) |
| 강제 종료 뒤 serve 가 남음 | `python -m syncnote stream cleanup` |
| 이슈가 안 올라옴 | 로그 확인: public 저장소, 토큰 권한, 이슈 기능 꺼짐 |
