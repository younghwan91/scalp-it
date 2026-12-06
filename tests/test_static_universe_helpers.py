"""``scalp_it.universe`` 순수 보조 함수의 경계값 — 기존 ``test_universe.py`` 가 안 보는 끝.

가중치(``MATERIAL_WEIGHTS``): 공급계약 1.0 · 기술_인허가 1.0 · 시설투자 0.7 · 실적 0.6 ·
정기보고 0.0 · 악재 −1.0. 상한 ``_MATERIAL_CAP`` = 3.0 (최강 가중치 × 3).
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from scalp_it.universe import (
    _median,
    breaking_materials,
    fetch_recent_materials,
    group_materials,
    ipo_day_avoid,
    material_score,
    pick_recent_listings,
    stale_sectors,
)

# ------------------------------------------------------------------ _median


@pytest.mark.parametrize(
    "values,expected",
    [
        ([], 0.0),
        ([5.0], 5.0),
        ([3.0, 1.0, 2.0], 2.0),
        ([4.0, 1.0, 3.0, 2.0], 2.5),
    ],
)
def test_median(values, expected):
    assert _median(values) == expected


# ------------------------------------------------------------------ material_score


def test_material_score_caps_at_three_times_best_weight():
    # 공급계약 5건: 합 5.0, 최강 1.0 × 3 = 3.0 → 3.0
    assert material_score(["공급계약"] * 5) == 3.0


def test_material_score_below_cap_is_the_sum():
    # 시설투자 0.7 + 실적 0.6 = 1.3 < 0.7 × 3 = 2.1
    assert material_score(["시설투자", "실적"]) == pytest.approx(1.3)


def test_material_score_bad_news_offsets_good():
    # 합 1.0 − 1.0 = 0.0, 최강 1.0 → min(0.0, 3.0) = 0.0
    assert material_score(["공급계약", "악재"]) == 0.0


def test_material_score_only_non_positive_returns_raw_sum():
    assert material_score(["악재", "악재"]) == -2.0
    assert material_score(["정기보고", "악재"]) == -1.0   # 최강 0.0 ≤ 0 → 합 그대로


def test_material_score_unknown_types_are_zero():
    assert material_score(["존재하지않는유형"]) == 0.0


# ------------------------------------------------------------------ group_materials


def test_group_materials_skips_blank_and_stringifies():
    rows = [("005930", "실적"), ("005930", "실적"), ("", "공급계약"), ("000660", ""),
            (None, "악재"), (5930, "시설투자")]
    assert group_materials(rows) == {"005930": ["실적", "실적"], "5930": ["시설투자"]}


def test_group_materials_empty():
    assert group_materials([]) == {}


# ------------------------------------------------------------------ breaking_materials


def test_breaking_materials_threshold_is_inclusive_and_ties_sort_by_code():
    rows = [("300000", "시설투자"), ("200000", "공급계약"), ("100000", "기술_인허가"),
            ("400000", "실적"), ("500000", "악재"), ("", "공급계약"), ("600000", None)]
    # 0.7 이상만: 1.0 동률(100000, 200000)은 코드순, 그다음 0.7(300000). 실적 0.6·악재 탈락.
    assert breaking_materials(rows, min_weight=0.7) == ["100000", "200000", "300000"]


def test_breaking_materials_keeps_best_weight_per_code():
    rows = [("100000", "실적"), ("100000", "공급계약"), ("200000", "시설투자")]
    assert breaking_materials(rows, min_weight=0.5) == ["100000", "200000"]


def test_breaking_materials_empty():
    assert breaking_materials([]) == []


# ------------------------------------------------------------------ stale_sectors · listings


def test_stale_sectors_is_strictly_greater_than_max():
    counts = {"A": 3, "B": 4}
    assert stale_sectors(counts, max_limitups=3) == {"B"}     # 3 == 3 은 아직 신선
    assert stale_sectors(counts, max_limitups=-1) == set()    # 0 이하 = 끔
    assert stale_sectors({}, max_limitups=1) == set()


def test_pick_recent_listings_excludes_future_and_missing_days():
    asof = date(2026, 12, 1)
    first = {"111111": date(2026, 12, 2),    # asof 이후 — 제외
             "222222": None,                  # 상장일 미상 — 제외
             "333333": date(2026, 12, 1),    # 당일 — 포함
             "444444": date(2026, 11, 28)}   # 3일 전 — 포함(within 3)
    assert pick_recent_listings(first, asof=asof, within_days=3) == ["333333", "444444"]
    assert pick_recent_listings(first, asof=asof, within_days=-5) == []
    assert pick_recent_listings({}, asof=asof, within_days=3) == []


# ------------------------------------------------------------------ ipo_day_avoid


def test_ipo_day_avoid_boundaries():
    listings = {"999999": "전기/전자"}
    cands = {
        "999999": {"sector": "전기/전자", "pre_run_pct": 50, "today_pct": -5},   # 상장 당사자 — 제외
        "100000": {"sector": "전기/전자", "pre_run_pct": 15.0, "today_pct": -0.1},  # 경계 포함
        "200000": {"sector": "전기/전자", "pre_run_pct": 14.99, "today_pct": -3},  # 사전 상승 부족
        "300000": {"sector": "전기/전자", "pre_run_pct": 30, "today_pct": 0.0},   # 0.0 < 0.0 아님
        "400000": {"sector": "제약", "pre_run_pct": 30, "today_pct": -3},         # 다른 섹터
        "500000": {"sector": "전기/전자", "pre_run_pct": "abc", "today_pct": -3},  # 파싱 실패 → 건너뜀
        "600000": {"sector": "전기/전자"},                                         # 값 없음 → 0.0
    }
    assert ipo_day_avoid(listings, cands, min_pre_run_pct=15.0) == {"100000"}


def test_ipo_day_avoid_listing_without_sector_is_off():
    cands = {"100000": {"sector": "", "pre_run_pct": 30, "today_pct": -3}}
    assert ipo_day_avoid({"999999": ""}, cands) == set()


# ------------------------------------------------------------------ fetch_recent_materials (I/O)


def test_fetch_recent_materials_missing_file_is_empty(tmp_path):
    assert fetch_recent_materials(str(tmp_path / "none.db"), since="2026-12-01",
                                  until="2026-12-03") == {}


def test_fetch_recent_materials_corrupt_file_is_empty(tmp_path):
    p = tmp_path / "bad.db"
    p.write_bytes(b"this is definitely not an sqlite database file" * 4)
    assert fetch_recent_materials(str(p), since="2026-12-01", until="2026-12-03") == {}


def test_fetch_recent_materials_missing_table_is_empty(tmp_path):
    p = tmp_path / "empty.db"
    sqlite3.connect(p).close()
    assert fetch_recent_materials(str(p), since="2026-12-01", until="2026-12-03") == {}


def test_fetch_recent_materials_inclusive_range_and_null_code(tmp_path):
    p = tmp_path / "dart.db"
    conn = sqlite3.connect(p)
    conn.execute("create table disclosures (code text, material_type text, rcept_dt text)")
    conn.executemany("insert into disclosures values (?, ?, ?)", [
        ("005930", "공급계약", "20261201"),   # since 당일 — 포함
        ("005930", "실적", "20261203"),       # until 당일 — 포함
        ("000660", "실적", "20261130"),       # 이전 — 제외
        ("035720", "악재", "20261204"),       # 이후 — 제외
        (None, "실적", "20261202"),           # 코드 없음 — 제외
    ])
    conn.commit()
    conn.close()
    got = fetch_recent_materials(str(p), since=date(2026, 12, 1), until=date(2026, 12, 3))
    assert set(got) == {"005930"}
    assert sorted(got["005930"]) == ["공급계약", "실적"]
