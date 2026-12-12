"""PC 워치독 — PC 밖에서 '조용해진 PC' 를 알리는 판단 로직."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from syncnote import watchdog as wd
from syncnote.release import machine_prefix

KST = wd.KST
ROOT = Path(__file__).resolve().parents[1]


def kst(y, mo, d, h=12, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=KST)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
#  무엇을 '흔적' 으로 보나
# ---------------------------------------------------------------------------

def test_machines_come_from_pc_labels_and_extra():
    labels = ["incident", "pc:PC-1", "sev:critical", "pc:", "pc:PC-2"]
    assert wd.machines_from_labels(labels, " NEW-PC , ") == ["NEW-PC", "PC-1", "PC-2"]


def test_assets_are_matched_by_the_same_prefix_the_pc_uses():
    """PC 는 release.machine_prefix 로 이름을 붙인다 — 같은 함수로 맞춰야 한국어 이름도 맞는다."""
    releases = [
        {"tag_name": "recordings-2026-12-09", "assets": [
            {"name": "PC-1_recording_x.mkv", "created_at": "2026-12-09T06:37:56Z"},
            {"name": "PC-2_recording_y.mkv", "created_at": "2026-12-10T01:00:00Z"},
        ]},
        {"tag_name": "eclass-2026-12-11", "assets": [
            {"name": "actions_INDEX.md", "created_at": "2026-12-11T04:00:00Z"},  # Actions 가 올린 것
        ]},
        {"tag_name": "recordings-2026-12-01", "assets": [
            {"name": machine_prefix("가동-101호") + "lecture.mkv", "created_at": "2026-12-01T00:00:00Z"},
        ]},
    ]
    seen = wd.last_seen_from_assets(["PC-1", "가동-101호", "나동-101호"], releases)
    assert iso(seen["PC-1"].at) == "2026-12-09T06:37:56Z"
    assert "recordings-2026-12-09" in seen["PC-1"].what
    assert seen["가동-101호"].at is not None
    assert seen["나동-101호"].at is None, "글자가 깎여 같은 '-101' 이 되면 안 된다"


def test_only_pc_filed_incident_issues_count():
    base = {"labels": [{"name": "incident"}, {"name": "pc:A"}], "user": {"login": "pc-bot"}}
    assert wd.is_pc_issue(base)
    assert not wd.is_pc_issue({**base, "user": {"login": "github-actions[bot]"}})
    assert not wd.is_pc_issue({**base, "labels": [{"name": "watchdog"}, {"name": "incident"}]})
    assert not wd.is_pc_issue({**base, "labels": [{"name": "pc:A"}]})
    assert not wd.is_pc_issue({**base, "pull_request": {}})


# ---------------------------------------------------------------------------
#  얼마나 조용했나 — 평일만(KST), 오늘은 빼고
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("last, now, expected", [
    (kst(2026, 12, 9, 17), kst(2026, 12, 11, 7, 41), 1),   # 수 → 금 아침: 목 하루
    (kst(2026, 12, 11, 17), kst(2026, 12, 14, 7, 41), 0),  # 금 → 월 아침: 주말은 안 센다
    (kst(2026, 12, 11, 17), kst(2026, 12, 16, 7, 41), 2),  # 금 → 수 아침: 월·화
    (kst(2026, 12, 11, 9), kst(2026, 12, 11, 23), 0),      # 같은 날
])
def test_silent_weekdays(last, now, expected):
    assert wd.silent_weekdays(last, now) == expected


def test_utc_timestamps_are_counted_in_kst():
    """UTC 목 23시 = KST 금 08시. 날짜를 UTC 로 세면 하루가 어긋난다."""
    last = datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc)
    assert wd.silent_weekdays(last, kst(2026, 12, 15, 7)) == 1  # 월만


def test_no_trace_at_all_is_unknown_not_zero():
    assert wd.silent_weekdays(None, kst(2026, 12, 11)) is None


# ---------------------------------------------------------------------------
#  무엇을 하나 — 알리기만
# ---------------------------------------------------------------------------

NOW = kst(2026, 12, 16, 7, 41)  # 수요일 아침


def seen_at(dt, what="업로드 x"):
    s = wd.Seen()
    s.offer(dt, what)
    return s


def test_recent_activity_does_nothing():
    act = wd.decide("A", seen_at(kst(2026, 12, 15, 10)), NOW, 2, None)
    assert act.kind == "none"


def test_silence_past_threshold_opens_an_issue():
    act = wd.decide("A", seen_at(kst(2026, 12, 11, 17)), NOW, 2, None)
    assert act.kind == "create" and act.weekdays == 2
    assert "토큰" in act.body and "doctor" in act.body
    assert wd.read_marker(act.body) == (2, "2026-12-11T08:00:00Z")


def test_never_seen_pc_is_reported():
    act = wd.decide("A", wd.Seen(), NOW, 2, None)
    assert act.kind == "create" and act.weekdays is None


def test_open_issue_gets_one_comment_per_new_day():
    seen = seen_at(kst(2026, 12, 11, 17))
    open_issue = {"number": 7, "body": wd.issue_body("A", seen, 1, 2)}
    act = wd.decide("A", seen, NOW, 2, open_issue)
    assert act.kind == "comment" and act.issue == 7
    assert wd.read_marker(act.extra["new_body"])[0] == 2
    # 같은 날 다시 돌면 조용히
    open_issue["body"] = act.extra["new_body"]
    assert wd.decide("A", seen, NOW, 2, open_issue).kind == "none"


def test_activity_again_closes_the_issue():
    open_issue = {"number": 7, "body": "<!-- watchdog:weekdays=3 seen=2026-12-08T00:00:00Z -->"}
    act = wd.decide("A", seen_at(kst(2026, 12, 15, 10), "incident #400"), NOW, 2, open_issue)
    assert act.kind == "close" and "incident #400" in act.body


def test_issue_closed_by_a_person_is_not_reopened_for_the_same_silence():
    """휴강이라 사람이 닫았는데 다음 날 또 열면 방학 내내 이슈가 쌓인다."""
    seen = seen_at(kst(2026, 12, 11, 17))
    closed = [{"number": 7, "body": wd.issue_body("A", seen, 2, 2)}]
    act = wd.decide("A", seen, NOW, 2, None, closed)
    assert act.kind == "none" and act.extra.get("acknowledged")


def test_new_silence_after_new_activity_opens_again():
    old = seen_at(kst(2026, 12, 1, 17))
    closed = [{"number": 7, "body": wd.issue_body("A", old, 2, 2)}]
    act = wd.decide("A", seen_at(kst(2026, 12, 11, 17)), NOW, 2, None, closed)
    assert act.kind == "create"


# ---------------------------------------------------------------------------
#  GitHub 에서 모으기 — 가짜 API
# ---------------------------------------------------------------------------

class FakeGitHub:
    def __init__(self, data):
        self.data, self.calls, self.writes = data, [], []

    def pages(self, path, *, limit=10):
        self.calls.append(path)
        key = path.split("?")[0]
        return self.data.get(key, [])

    def post(self, path, payload):
        self.writes.append(("POST", path, payload))
        return {"number": 99}

    def patch(self, path, payload):
        self.writes.append(("PATCH", path, payload))


def test_collect_counts_pc_comments_but_not_human_ones():
    issue = {"number": 5, "labels": [{"name": "incident"}, {"name": "pc:A"}],
             "user": {"login": "pc-bot"}, "created_at": "2026-12-01T00:00:00Z",
             "updated_at": "2026-12-12T00:00:00Z", "comments": 2}
    gh = FakeGitHub({
        "releases": [],
        "issues": [issue],
        "issues/5/comments": [
            {"user": {"login": "pc-bot"}, "created_at": "2026-12-10T00:00:00Z"},
            {"user": {"login": "someone"}, "created_at": "2026-12-12T00:00:00Z"},
        ],
    })
    seen = wd.collect(gh, ["A"])
    assert iso(seen["A"].at) == "2026-12-10T00:00:00Z"
    assert "댓글" in seen["A"].what


def test_collect_skips_comment_fetch_when_it_cannot_be_newer():
    issue = {"number": 5, "labels": [{"name": "incident"}, {"name": "pc:A"}],
             "user": {"login": "pc-bot"}, "created_at": "2026-12-01T00:00:00Z",
             "updated_at": "2026-12-02T00:00:00Z", "comments": 3}
    releases = [{"tag_name": "r", "assets": [{"name": "A_x.mkv", "created_at": "2026-12-09T00:00:00Z"}]}]
    gh = FakeGitHub({"releases": releases, "issues": [issue]})
    wd.collect(gh, ["A"])
    assert not any("comments" in c for c in gh.calls)


def test_dry_run_writes_nothing():
    gh = FakeGitHub({})
    act = wd.decide("A", wd.Seen(), NOW, 2, None)
    wd.apply(gh, act, dry_run=True)
    assert gh.writes == []


def test_create_labels_the_issue_for_the_pc_but_not_as_an_incident():
    """incident 라벨을 달면 다음 실행에서 자기 이슈를 PC 의 흔적으로 센다."""
    gh = FakeGitHub({})
    wd.apply(gh, wd.decide("A", wd.Seen(), NOW, 2, None), dry_run=False)
    (method, path, payload), = gh.writes
    assert path == "issues" and set(payload["labels"]) == {"watchdog", "pc:A"}


def test_main_needs_token_and_repo(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert wd.main() == 2


# ---------------------------------------------------------------------------
#  워크플로 — 알리기만 하므로 권한도 거기까지
# ---------------------------------------------------------------------------

def test_workflow_runs_the_module_with_least_privilege():
    text = (ROOT / ".github/workflows/pc-watchdog.yml").read_text(encoding="utf-8")
    assert "python -m syncnote.watchdog" in text
    assert "issues: write" in text and "contents: read" in text
    assert "contents: write" not in text, "릴리스·코드를 바꿀 권한이 필요 없다"
    assert "secrets.GITHUB_TOKEN" in text, "PC 토큰이 아니라 저장소 자체 토큰으로 돌아야 한다"
    assert "PYTHONPATH: src" in text


# ---------------------------------------------------------------------------
#  PC·강의실 이름을 코드에 박지 않는다 — 다른 강의실 저장소로 복사해도 그대로 돌아야 한다
# ---------------------------------------------------------------------------

def test_watchdog_learns_pcs_only_from_the_repository():
    """PC 목록은 pc:* 라벨·저장소 변수에서만 — 소스에 PC 이름 문자열이 없어야 한다."""
    import re

    src = (ROOT / "src/syncnote/watchdog.py").read_text(encoding="utf-8")
    assert not re.search(r"""["']pc:[^"'{]""", src), "pc:<이름> 을 소스에 적지 말 것"
    wf = (ROOT / ".github/workflows/pc-watchdog.yml").read_text(encoding="utf-8")
    assert "WATCHDOG_MACHINES: ${{ vars.WATCHDOG_MACHINES }}" in wf


def test_workflows_do_not_hardcode_the_upload_repository():
    """워크플로가 만드는 config 의 [github] owner/repo 는 실행 중인 저장소에서 와야 한다."""
    import re

    for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
        text = wf.read_text(encoding="utf-8")
        for line in text.splitlines():
            m = re.match(r"""\s*(owner|repo)\s*=\s*["']([^"']*)["']""", line)
            if m:
                assert m.group(2).startswith("@") or "${" in m.group(2), f"{wf.name}: {line.strip()}"


# ---------------------------------------------------------------------------
#  모든 스크립트는 config 의 [github] 저장소 기준(사용자 결정) — repo_target
# ---------------------------------------------------------------------------

def test_repo_target_prefers_config_toml_then_the_example(tmp_path, monkeypatch):
    from syncnote import repo_target as rt

    monkeypatch.delenv("SYNCNOTE_CONFIG", raising=False)
    (tmp_path / "config.example.toml").write_text('[github]\nowner = "ex"\nrepo = "room"\n', encoding="utf-8")
    assert rt.slug(tmp_path) == "ex/room", "config.toml 이 없는 곳(GitHub Actions)은 예시 파일"
    (tmp_path / "config.toml").write_text('[github]\nowner = "pc-owner"\nrepo = "room"\n', encoding="utf-8")
    assert rt.slug(tmp_path) == "pc-owner/room", "PC 는 실제로 올리는 config.toml"


def test_repo_target_refuses_an_empty_repository(tmp_path, monkeypatch):
    import pytest

    from syncnote import repo_target as rt

    monkeypatch.delenv("SYNCNOTE_CONFIG", raising=False)
    (tmp_path / "config.example.toml").write_text('[github]\nowner = ""\nrepo = "x"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        rt.slug(tmp_path)


def test_no_workflow_or_script_picks_the_repository_on_its_own():
    """워크플로가 도는 저장소(github.repository)나 적어 둔 이름이 아니라 config 기준이어야 한다."""
    import re

    for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
        text = wf.read_text(encoding="utf-8")
        assert "github.repository" not in text, wf.name
        assert "event.repository" not in text, wf.name
    # 외부 내려받기 주소(python-build-standalone 등)는 괜찮고, '올릴 저장소' 를 적는 것만 막습니다.
    from syncnote import repo_target as rt

    target = re.escape(rt.slug(ROOT).lower())
    for script in sorted((ROOT / "scripts").glob("*.*")):
        if script.suffix.lower() in {".bat", ".ps1", ".sh", ".cmd"}:
            text = script.read_text(encoding="utf-8", errors="replace").lower()
            assert not re.search(target, text), f"{script.name}: 올릴 저장소가 적혀 있음"
