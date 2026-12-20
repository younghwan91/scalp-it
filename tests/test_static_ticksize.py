"""``scalp_it.ticksize`` 경계·형식 고정 — 기존 ``test_ticksize.py`` 가 안 보는 밴드 양쪽 끝.

표(kiwoom_client.tick_size._TICK_BANDS): <2,000 → 1 · <5,000 → 5 · <20,000 → 10 ·
<50,000 → 50 · <200,000 → 100 · <500,000 → 500 · 그 이상 → 1,000.
구현(krx_quant_core.market.ticks.tick_size_int)은 ``bisect_right(_BOUNDS, price)`` 라
경계값 자체는 **윗 밴드**에 속한다.
"""

from __future__ import annotations

import pytest

from scalp_it.ticksize import tick_size, ticks_in


@pytest.mark.parametrize(
    "price,expected",
    [
        (1, 1),
        (1_999, 1),
        (1_999.99, 1),
        (2_000, 5),
        (4_999, 5),
        (5_000, 10),
        (19_999, 10),
        (20_000, 50),
        (49_999, 50),
        (50_000, 100),
        (199_999, 100),
        (200_000, 500),
        (499_999, 500),
        (500_000, 1_000),
        (10_000_000, 1_000),
    ],
)
def test_tick_size_band_edges(price, expected):
    got = tick_size(price)
    assert got == expected
    assert type(got) is int


def test_tick_size_small_positive_fraction_is_lowest_band():
    assert tick_size(0.5) == 1


def test_tick_size_positive_infinity_is_top_band():
    # inf 는 정본 kiwoom_client.tick_size 로 위임 — 어느 상한보다도 작지 않으니 _TOP_TICK(1000).
    assert tick_size(float("inf")) == 1_000


def test_tick_size_negative_infinity_falls_back_to_one_tick():
    # -inf <= 0 이라 0 이하 분기에서 조용히 1.
    assert tick_size(float("-inf")) == 1


def test_tick_size_nan_raises_like_the_canonical_table():
    # nan 은 정본 kiwoom_client.tick_size 로 보내진다. 예외 종류는 정본이 정한다
    # (0.6.0 부터 ValueError, 그 전엔 decimal.InvalidOperation) — 여기서는 같은 것을 내는지만 본다.
    from kiwoom_client.tick_size import tick_size as canonical_tick_size

    with pytest.raises(Exception) as canonical:
        canonical_tick_size(float("nan"))
    with pytest.raises(canonical.type):
        tick_size(float("nan"))


@pytest.mark.parametrize("bad", ["1000", None])
def test_tick_size_wrong_type_raises_type_error(bad):
    # 첫 줄 ``price <= 0`` 비교에서 str/None 은 TypeError.
    with pytest.raises(TypeError):
        tick_size(bad)


@pytest.mark.parametrize(
    "width,price,expected",
    [
        (10, 1_999, 10.0),     # 1원 틱
        (10, 2_000, 2.0),      # 5원 틱
        (-25, 20_000, 0.5),    # 부호 무시(abs), 50원 틱
        (0, 1_000, 0.0),
        (1_000, 500_000, 1.0),
        (5, 0, 5.0),           # 0 이하 가격은 1틱으로 본다
    ],
)
def test_ticks_in_values(width, price, expected):
    got = ticks_in(width, price)
    assert type(got) is float
    assert got == expected


def test_ticks_in_wrong_width_type_raises_type_error():
    with pytest.raises(TypeError):
        ticks_in("5", 1_000)
