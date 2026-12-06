"""``scalp_it.regular_session`` 의 DB 없는(또는 sqlite 메모리) 보조 함수 — 경계·형식·I/O 실패.

기존 ``test_regular_session.py`` 는 정문 함수의 대표 경로를 본다. 여기서는 기준가 역산의
0/음수/분모 0 경계, % 단위 위임, ``_fetch`` 의 실패 처리(롤백·stderr 한 줄), ``next_session``·
``previous_session`` 의 빈/단일 출처 경우를 고정한다.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from unittest import mock

import pytest

from scalp_it.regular_session import (
    _codes,
    _day,
    _fetch,
    base_price_from_pct,
    base_price_from_supply,
    next_session,
    previous_session,
)

# ------------------------------------------------------------ base_price_from_supply


@pytest.mark.parametrize(
    "close,flu_rt,expected",
    [
        (13_000, 3000.0, 10_000),   # +30.00% → 13,000/1.3 = 10,000
        (2_600, 3000.0, 2_000),     # 2,000 은 5원 틱 밴드 경계 — 그대로
        (1_999, 0.0, 1_999),        # 등락 0 → 종가 그대로(1원 틱)
        (7_000, -3000.0, 10_000),   # −30.00% → 7,000/0.7 = 10,000
    ],
)
def test_base_price_from_supply_exact(close, flu_rt, expected):
    got = base_price_from_supply(close, flu_rt)
    assert got == expected
    assert type(got) is int


@pytest.mark.parametrize("close", [0, -100, None])
def test_base_price_from_supply_nonpositive_or_missing_close_is_none(close):
    assert base_price_from_supply(close, 100.0) is None


@pytest.mark.parametrize("flu_rt", [-10_000.0, -20_000.0])
def test_base_price_from_supply_nonpositive_denominator_is_none(flu_rt):
    # denom = 1 + flu_rt/1e4 → 0 또는 음수 → None
    assert base_price_from_supply(10_000, flu_rt) is None


def test_base_price_from_supply_wrong_close_type_raises():
    # "abc" 는 truthy 라 ``close <= 0`` 비교까지 가서 TypeError.
    with pytest.raises(TypeError):
        base_price_from_supply("abc", 100.0)


# ------------------------------------------------------------ base_price_from_pct


def test_base_price_from_pct_converts_percent_units():
    # % 단위(30.0) → supply 단위(×100 = 3000) 로 바꿔 위임한다.
    assert base_price_from_pct(13_000, 30.0) == base_price_from_supply(13_000, 3000.0) == 10_000


def test_base_price_from_pct_none_pct_is_none():
    assert base_price_from_pct(13_000, None) is None


def test_base_price_from_pct_zero_price_is_none():
    assert base_price_from_pct(0, 5.0) is None


def test_base_price_from_pct_unparseable_pct_raises_value_error():
    with pytest.raises(ValueError):
        base_price_from_pct(13_000, "x")


# ------------------------------------------------------------ _day · _codes


def test_day_parses_iso_prefix_and_passes_dates_through():
    d = date(2026, 10, 8)
    assert _day(d) is d
    assert _day("2026-10-08") == d
    assert _day("2026-10-08 15:30:00") == d


def test_day_rejects_garbage():
    with pytest.raises(ValueError):
        _day("not-a-date")


def test_codes_dedupes_drops_empty_and_keeps_order():
    assert _codes(None) is None
    assert _codes([]) == []
    assert _codes(["005930", "", None, "000660", "005930"]) == ["005930", "000660"]


# ------------------------------------------------------------ _fetch 실패 처리


def test_fetch_returns_rows_and_closes_cursor():
    conn = mock.MagicMock()
    cur = conn.cursor.return_value
    cur.fetchall.return_value = [("a", 1)]
    assert _fetch(conn, "select * from daily_bars where date = ?", ["2026-10-08"]) == [("a", 1)]
    cur.execute.assert_called_once_with("select * from daily_bars where date = ?", ("2026-10-08",))
    cur.close.assert_called_once()
    conn.rollback.assert_not_called()


def test_fetch_failure_returns_none_rolls_back_and_logs_first_line(capsys):
    conn = mock.MagicMock()
    conn.cursor.return_value.execute.side_effect = RuntimeError("boom\nsecret dsn line")
    assert _fetch(conn, "select max(ts) from minute_bars", []) is None
    conn.rollback.assert_called_once()
    err = capsys.readouterr().err
    assert "[regular_session] minute_bars 조회 실패" in err
    assert "RuntimeError: boom" in err
    assert "secret dsn line" not in err          # 첫 줄만 찍는다


def test_fetch_survives_a_failing_rollback(capsys):
    conn = mock.MagicMock()
    conn.cursor.side_effect = OSError("")
    conn.rollback.side_effect = Exception("rollback also failed")
    assert _fetch(conn, "select 1 from somewhere", []) is None
    err = capsys.readouterr().err
    assert "[regular_session] ? 조회 실패" in err   # 알려진 표 이름이 없으면 '?'
    assert "OSError: " in err


# ------------------------------------------------------------ 세션 날짜 (sqlite 메모리)


def _conn(daily: list[str] | None = None, minute: list[str] | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    if daily is not None:
        conn.execute("create table daily_bars (code text, date text)")
        conn.executemany("insert into daily_bars values ('111111', ?)", [(d,) for d in daily])
    if minute is not None:
        conn.execute("create table minute_bars (code text, ts text)")
        conn.executemany("insert into minute_bars values ('111111', ?)", [(t,) for t in minute])
    conn.commit()
    return conn


def test_next_session_is_strictly_after():
    conn = _conn(daily=["2026-10-07", "2026-10-08", "2026-10-12"])
    assert next_session(conn, "2026-10-08") == date(2026, 10, 12)
    assert next_session(conn, "2026-10-08 09:00:00") == date(2026, 10, 12)
    assert next_session(conn, date(2026, 10, 7)) == date(2026, 10, 8)


def test_next_session_after_last_day_is_none():
    conn = _conn(daily=["2026-10-07"])
    assert next_session(conn, "2026-10-07") is None


def test_next_session_without_table_is_none_and_logged(capsys):
    assert next_session(sqlite3.connect(":memory:"), "2026-10-07") is None
    assert "daily_bars 조회 실패" in capsys.readouterr().err


def test_previous_session_uses_minutes_when_daily_table_is_missing():
    conn = _conn(minute=["2026-10-07 15:30:00", "2026-10-08 15:30:00"])
    assert previous_session(conn, "2026-10-09") == date(2026, 10, 8)


def test_previous_session_uses_daily_when_minute_table_is_missing():
    conn = _conn(daily=["2026-10-07", "2026-10-08"])
    assert previous_session(conn, "2026-10-09") == date(2026, 10, 8)
    assert previous_session(conn, "2026-10-08") == date(2026, 10, 7)   # 당일 미포함


def test_previous_session_with_no_data_is_none():
    assert previous_session(_conn(daily=[], minute=[]), "2026-10-09") is None


def test_previous_session_ignores_minutes_older_than_lookback():
    # 분봉 최신일 탐색은 day − 14 달력일까지만 본다.
    conn = _conn(daily=[], minute=["2026-09-20 15:30:00"])
    assert previous_session(conn, "2026-10-09") is None
