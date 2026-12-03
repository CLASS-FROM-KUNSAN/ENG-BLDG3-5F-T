"""분할(.partNNN) 업로드의 '완료 확인' 이름 매핑 — 과거 재업로드 루프 버그 회귀 방지.

버그: 지킴이 remote 훅이 `.part000`(0-기반)으로 분할 여부를 판정했으나, 실제 분할은
1-기반 `.part001`(release.split_file) 이라 분기에 영영 못 들어가, 큰 파일은 조각크기 vs
전체크기 비교로 항상 불일치 → CONFIRMED 못 받고 매일 전체 재업로드/격리됨.
"""

from __future__ import annotations

import pytest

from syncnote.cli import _split_manifest_name


@pytest.mark.parametrize("asset,expected", [
    ("PC_lecture_강의.mkv.part001", "PC_lecture_강의.mkv.parts.json"),   # 첫 파트(1-기반)
    ("PC_lecture_강의.mkv.part017", "PC_lecture_강의.mkv.parts.json"),   # 임의 파트
    ("PC_lecture_강의.mkv.part000", "PC_lecture_강의.mkv.parts.json"),   # 0-기반도 안전하게 인식
])
def test_part_name_maps_to_manifest(asset, expected):
    assert _split_manifest_name(asset) == expected


@pytest.mark.parametrize("asset", [
    "PC_lecture_강의.mkv",            # 분할 아님(단일 파일) → 크기 비교 경로
    "PC_lecture_강의.mkv.parts.json",  # 매니페스트 자체는 파트가 아님
    "foo.part12",                     # 자리수 부족(3자리 아님)
    "foo.part12ab",                   # 숫자 아님
    "foo.partabc",
])
def test_non_split_names_return_none(asset):
    assert _split_manifest_name(asset) is None


def test_this_is_the_bug_the_old_code_missed():
    # 과거 코드는 ".part000" endswith 로만 봤다 → 실제 ".part001" 을 분할로 못 봄.
    # 이제는 .part001 이 매니페스트로 매핑되어, 지킴이가 매니페스트 존재로 완료를 확정한다.
    assert _split_manifest_name("rec.mkv.part001") == "rec.mkv.parts.json"
    assert "rec.mkv.part001".endswith(".part000") is False  # 옛 분기 조건이 거짓이었음을 명시
