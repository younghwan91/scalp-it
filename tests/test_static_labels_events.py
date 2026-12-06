"""``labels``·``events``·``dataset`` 의 경계 — 진입 오프셋 0, 종목 분리, 정렬, 문턱 정확히, 빈 결과.

기존 ``test_labels.py``·``test_events.py``·``test_dataset.py`` 의 대표 경로를 되풀이하지 않는다.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from scalp_it.dataset import FEATURE_COLUMNS, build_dataset
from scalp_it.events import add_liquidity_stats, extract_events
from scalp_it.labels import excess_return, forward_return


def _px(code: str, opens: list[float], closes: list[float], start: str = "2026-01-01") -> pd.DataFrame:
    n = len(opens)
    return pd.DataFrame({
        "code": [code] * n,
        "date": pd.date_range(start, periods=n, freq="D"),
        "open": opens,
        "close": closes,
    })


def _tv(code: str, values: list[float]) -> pd.DataFrame:
    n = len(values)
    return pd.DataFrame({
        "code": [code] * n,
        "date": pd.date_range("2026-01-01", periods=n, freq="D"),
        "open": [100.0] * n,
        "close": [100.0] * n,
        "trade_value": values,
    })


# ------------------------------------------------------------------ forward_return


def test_entry_offset_zero_enters_same_day_open():
    fwd = forward_return(_px("A", [100.0, 110.0, 120.0], [101.0, 111.0, 121.0]),
                         entry_offset=0, hold_start=1, hold_end=2)
    row = fwd.iloc[0]
    assert row["entry_price"] == 100.0
    assert row["exit_price"] == 121.0
    assert row["fwd_return"] == pytest.approx(0.21)


def test_forward_return_does_not_leak_across_codes():
    # A 의 마지막 행이 B 의 첫 행 가격을 빌려오면 안 된다.
    df = pd.concat([_px("A", [10.0, 11.0], [10.0, 11.0]),
                    _px("B", [500.0, 600.0], [500.0, 600.0])], ignore_index=True)
    fwd = forward_return(df, entry_offset=1, hold_start=1, hold_end=1)
    a_last = fwd[(fwd["code"] == "A")].iloc[-1]
    assert np.isnan(a_last["entry_price"])
    assert np.isnan(a_last["fwd_return"])
    b_first = fwd[(fwd["code"] == "B")].iloc[0]
    assert b_first["fwd_return"] == pytest.approx((600.0 - 600.0) / 600.0)


def test_forward_return_sorts_unsorted_input():
    df = _px("A", [100.0, 110.0, 120.0], [100.0, 110.0, 120.0]).iloc[::-1]
    fwd = forward_return(df, entry_offset=1, hold_start=1, hold_end=2)
    assert list(fwd["date"]) == sorted(fwd["date"])
    assert fwd.iloc[0]["entry_price"] == 110.0
    assert fwd.iloc[0]["exit_price"] == 120.0


def test_forward_return_hold_start_beyond_hold_end_drops_label():
    # hold_end=1 이어도 hold_start=3 거래일 뒤 종가가 없으면 라벨을 만들지 않는다.
    df = _px("A", [100.0] * 4, [100.0, 110.0, 120.0, 130.0])
    fwd = forward_return(df, entry_offset=1, hold_start=3, hold_end=1)
    assert fwd.iloc[0]["exit_price"] == 110.0       # 0행: 3일 뒤(3행) 존재 → 1일 뒤 종가
    assert np.isnan(fwd.iloc[1]["exit_price"])      # 1행: 3일 뒤 없음 → 라벨 없음


def test_forward_return_zero_entry_price_is_infinite():
    fwd = forward_return(_px("A", [100.0, 0.0, 5.0], [1.0, 1.0, 1.0]),
                         entry_offset=1, hold_start=1, hold_end=1)
    assert np.isinf(fwd.iloc[0]["fwd_return"])


def test_forward_return_missing_column_raises_key_error():
    df = _px("A", [1.0, 2.0], [1.0, 2.0]).drop(columns=["open"])
    with pytest.raises(KeyError):
        forward_return(df)


def test_forward_return_output_columns():
    fwd = forward_return(_px("A", [1.0, 2.0, 3.0], [1.0, 2.0, 3.0]), hold_start=1, hold_end=1)
    assert list(fwd.columns) == ["code", "date", "entry_price", "exit_price", "fwd_return"]


# ------------------------------------------------------------------ excess_return


def test_excess_return_single_name_per_date_is_zero():
    fwd = pd.DataFrame({"code": ["A", "B"],
                        "date": pd.to_datetime(["2026-01-01", "2026-01-02"]),
                        "fwd_return": [0.10, -0.30]})
    assert excess_return(fwd)["excess_return"].tolist() == [0.0, 0.0]


def test_excess_return_does_not_mutate_input():
    fwd = pd.DataFrame({"code": ["A"], "date": pd.to_datetime(["2026-01-01"]), "fwd_return": [0.1]})
    excess_return(fwd)
    assert "excess_return" not in fwd.columns


# ------------------------------------------------------------------ events


def test_extract_events_thresholds_are_inclusive():
    # adv = 5000 (== 하한), 마지막 날 15000 / 5000 = 3.0 (== 배수) → 이벤트
    ev = extract_events(_tv("A", [5000.0, 5000.0, 5000.0, 15000.0]),
                        adv_floor=5000.0, tv_multiple=3.0, window=3)
    assert len(ev) == 1
    assert ev.iloc[0]["adv"] == 5000.0
    assert ev.iloc[0]["tv_ratio"] == 3.0


def test_extract_events_just_below_multiple_is_not_an_event():
    ev = extract_events(_tv("A", [5000.0, 5000.0, 5000.0, 14999.0]),
                        adv_floor=5000.0, tv_multiple=3.0, window=3)
    assert ev.empty


def test_extract_events_too_short_history_is_empty_with_columns():
    ev = extract_events(_tv("A", [9000.0, 90000.0]), window=20)
    assert ev.empty
    assert list(ev.columns) == ["code", "date", "adv", "tv_ratio"]


def test_zero_adv_gives_infinite_ratio():
    out = add_liquidity_stats(_tv("A", [0.0, 0.0, 0.0, 10.0]), window=3)
    assert out.iloc[3]["adv"] == 0.0
    assert np.isinf(out.iloc[3]["tv_ratio"])
    # 하한 0 이면 무한 배수도 이벤트로 잡힌다(하한이 유동성 방어선이다).
    ev = extract_events(_tv("A", [0.0, 0.0, 0.0, 10.0]), adv_floor=0.0, tv_multiple=3.0, window=3)
    assert len(ev) == 1


# ------------------------------------------------------------------ dataset


def test_build_dataset_without_events_returns_empty_frame_with_schema():
    # 5일뿐이라 20일 평균이 안 생긴다 → 이벤트 없음 → 수급 표는 보지도 않는다.
    prices = _tv("A", [6000.0] * 4 + [60000.0])
    ds = build_dataset(prices, pd.DataFrame())
    assert ds.empty
    assert list(ds.columns) == ["code", "date", *FEATURE_COLUMNS, "fwd_return", "excess_return"]


def test_feature_columns_are_stable():
    assert FEATURE_COLUMNS == [
        "tv_ratio", "log_adv", "foreign_net_ratio", "inst_net_ratio",
        "smart_money_net_5d_scaled", "indiv_net_5d_scaled", "pension_net_5d_scaled",
    ]
