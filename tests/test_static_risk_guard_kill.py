"""리스크 가드 설정·킬 판정의 경계 — 라이브 값(연속손절 2회)과 손실한도 정확히 그 값.

판정 자체는 코어 ``krx_quant_core.risk.KillSwitch`` 가 갖고, ``RiskGuard`` 는 설정을 명시
매핑해 넘긴다. 여기서는 가드를 통해 본 동작을 고정한다(알림·틱 없이 코어 ``record_trade``
로 청산을 직접 먹인다). ``stop_file`` 은 레포 상대경로(``data/pair_STOP``)를 보지 않도록
항상 ``None`` 이나 ``tmp_path`` 로 준다.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from scalp_it.realtime.risk_guard import (
    KILL_CONSECUTIVE,
    KILL_DAILY_LOSS,
    KILL_MANUAL,
    RiskGuard,
    RiskGuardConfig,
    _opposite_basis,
    pyramid_multiplier,
)

DAY = date(2026, 12, 1)


def _guard(**kw) -> RiskGuard:
    kw.setdefault("stop_file", None)
    return RiskGuard(RiskGuardConfig(**kw))


# ------------------------------------------------------------------ loss_limit_krw


@pytest.mark.parametrize(
    "kw,expected",
    [
        ({}, 50_000.0),                                              # 기본 절대액
        ({"daily_loss_limit": -5_000.0}, 5_000.0),                   # 부호 무시
        ({"daily_loss_limit": None}, 0.0),                           # None = 끔
        ({"daily_loss_limit": 0.0}, 0.0),
        ({"daily_loss_limit_pct": 0.01, "daily_capital": 2_000_000.0}, 20_000.0),
        ({"daily_loss_limit_pct": -0.01, "daily_capital": 1_000_000.0}, 10_000.0),
        ({"daily_loss_limit_pct": 0.0, "daily_loss_limit": 7_000.0}, 7_000.0),  # pct 0 은 거짓 → 절대액
    ],
)
def test_loss_limit_krw(kw, expected):
    assert RiskGuardConfig(**kw).loss_limit_krw() == expected


# ------------------------------------------------------------------ 연속 손절 킬(라이브 2회)


def test_two_consecutive_losses_kill_on_the_second():
    g = _guard(max_consecutive_losses=2, daily_loss_limit=0.0)
    assert g.killswitch.record_trade(-100.0, DAY) is None
    assert not g.killed
    assert g.killswitch.record_trade(-100.0, DAY) == KILL_CONSECUTIVE
    assert g.killed and g.kill_reason == KILL_CONSECUTIVE
    assert g.consecutive_losses == 2


def test_a_win_between_losses_resets_the_streak():
    g = _guard(max_consecutive_losses=2, daily_loss_limit=0.0)
    g.killswitch.record_trade(-100.0, DAY)
    g.killswitch.record_trade(+50.0, DAY)
    assert g.consecutive_losses == 0
    assert g.killswitch.record_trade(-100.0, DAY) is None
    assert not g.killed


def test_breakeven_trade_is_not_a_loss():
    # 기본 판정은 pnl < −1e-9 — 0원은 손실이 아니라 연속손절을 끊는다.
    g = _guard(max_consecutive_losses=2, daily_loss_limit=0.0)
    g.killswitch.record_trade(-100.0, DAY)
    g.killswitch.record_trade(0.0, DAY)
    g.killswitch.record_trade(-100.0, DAY)
    assert not g.killed


def test_zero_max_consecutive_disables_the_trigger():
    g = _guard(max_consecutive_losses=0, daily_loss_limit=0.0)
    for _ in range(10):
        g.killswitch.record_trade(-1.0, DAY)
    assert not g.killed


# ------------------------------------------------------------------ 일일 손실한도 경계


def test_daily_loss_limit_kills_exactly_at_the_limit():
    g = _guard(daily_loss_limit=10_000.0, max_consecutive_losses=0)
    assert g.killswitch.record_trade(-9_999.0, DAY) is None
    assert g.killswitch.record_trade(-1.0, DAY) == KILL_DAILY_LOSS   # 정확히 −10,000 에서 킬
    assert g.realized_krw == -10_000.0


def test_daily_loss_limit_off_never_kills():
    g = _guard(daily_loss_limit=0.0, max_consecutive_losses=0)
    g.killswitch.record_trade(-10_000_000.0, DAY)
    assert not g.killed


def test_consecutive_is_checked_before_daily_loss():
    # 둘 다 걸리는 순간엔 연속손절이 사유가 된다(코어 판정 순서).
    g = _guard(daily_loss_limit=100.0, max_consecutive_losses=2)
    g.killswitch.record_trade(-10.0, DAY)
    assert g.killswitch.record_trade(-500.0, DAY) == KILL_CONSECUTIVE


# ------------------------------------------------------------------ 수동 정지 파일


def test_stop_file_kill_is_sticky_for_the_day(tmp_path):
    stop = tmp_path / "pair_STOP"
    g = _guard(stop_file=str(stop), max_consecutive_losses=0, daily_loss_limit=0.0)
    assert g.killswitch.check(DAY) is None
    stop.write_text("")
    assert g.killswitch.check(DAY) == KILL_MANUAL
    stop.unlink()
    assert g.killswitch.check(DAY) == KILL_MANUAL      # 지워도 그날은 안 풀린다
    assert g.killed


def test_force_stop_overrides_existing_reason():
    g = _guard(max_consecutive_losses=2, daily_loss_limit=0.0)
    g.killswitch.record_trade(-1.0, DAY)
    g.killswitch.record_trade(-1.0, DAY)
    assert g.kill_reason == KILL_CONSECUTIVE
    g.force_stop()
    assert g.killed and g.kill_reason == KILL_MANUAL


# ------------------------------------------------------------------ 일일 리셋


def test_next_day_resets_kill_and_counters():
    g = _guard(max_consecutive_losses=2, daily_loss_limit=0.0)
    g._observe_date(datetime(2026, 12, 1, 9, 0))
    g.killswitch.record_trade(-1.0, DAY)
    g.killswitch.record_trade(-1.0, DAY)
    assert g.killed
    g._observe_date(datetime(2026, 12, 2, 9, 0))
    assert not g.killed
    assert g.kill_reason == ""
    assert g.consecutive_losses == 0
    assert g.realized_krw == 0.0
    assert g.day == date(2026, 12, 2)


def test_first_observation_is_not_a_reset():
    g = _guard(max_consecutive_losses=2, daily_loss_limit=0.0)
    g.killswitch.record_trade(-1.0, DAY)
    g.killswitch.record_trade(-1.0, DAY)
    g._observe_date(datetime(2026, 12, 1, 15, 0))      # 같은 날 첫 관측
    assert g.killed


# ------------------------------------------------------------------ 배너·상태줄


def test_banner_names_the_streak_once():
    g = _guard(max_consecutive_losses=2, daily_loss_limit=0.0)
    g.killswitch.record_trade(-1.0, DAY)
    g.killswitch.record_trade(-1.0, DAY)
    assert g._banner() == "🛑 킬스위치 발동 — 연속 손절 2회. 오늘 신규 알림 중단."
    assert g._banner() is None


def test_status_line_when_fresh():
    g = _guard()
    assert g.status_line() == "[가드] 정상 실현 0원 승0/패0 연속손절0 보유0/2"


# ------------------------------------------------------------------ 비중 배수


def test_set_size_multiplier_clamps_negative_and_parses_strings():
    g = _guard()
    g.set_size_multiplier(-1.0)
    assert g.size_multiplier == 0.0
    g.set_size_multiplier("0.5")
    assert g.size_multiplier == 0.5


@pytest.mark.parametrize("bad,exc", [("abc", ValueError), (None, TypeError)])
def test_set_size_multiplier_wrong_type(bad, exc):
    with pytest.raises(exc):
        _guard().set_size_multiplier(bad)


def test_effective_notional_multiplies_caps():
    g = _guard(position_notional=100_000.0, profit_size_multiplier=0.3)
    g.set_size_multiplier(0.5)
    assert g.effective_notional() == pytest.approx(50_000.0)
    g.profit_capped = True
    assert g.effective_notional() == pytest.approx(15_000.0)     # × 0.5 × 0.3
    g.drawdown_capped = True
    assert g.effective_notional() == pytest.approx(5_000.0)      # × 1/3 (기본)


def test_effective_notional_negative_cap_multiplier_clamps_to_zero():
    g = _guard(position_notional=100_000.0, profit_size_multiplier=-0.5)
    g.profit_capped = True
    assert g.effective_notional() == 0.0


# ------------------------------------------------------------------ 작은 순수 함수


def test_opposite_basis():
    assert _opposite_basis("through") == "touch"
    assert _opposite_basis("touch") == "through"
    assert _opposite_basis("anything-else") == "through"


@pytest.mark.parametrize(
    "ret,arm,max_mult,expected",
    [
        (0.03, 0.03, 2.0, 2.0),     # 문턱 정확히 — 포함
        (0.05, 0.03, 0.5, 1.0),     # 상한이 1 미만이어도 1 아래로 안 내려간다
        (0.05, -0.01, 2.0, 1.0),    # 음수 arm = 끔
    ],
)
def test_pyramid_multiplier_edges(ret, arm, max_mult, expected):
    assert pyramid_multiplier(ret, arm=arm, max_mult=max_mult) == expected
