# ruff: noqa: DTZ001 — 테스트 datetime 은 KST naive(프로젝트 표준)
"""live 불타기 추가매수 체결 판정.

진입 매수용 ``is_filled`` 는 '잔고에 그 종목이 있으면 체결' 이라, 이미 보유 중인
포지션의 추가매수는 접수 즉시 체결로 읽혔다. 추가매수는 접수 직전 잔고 수량 +
추가수량에 닿아야 체결이다. 부분 체결은 미체결로 두고, 취소 시각에 잔량을 취소한 뒤
실제로 붙은 수량만 포지션에 더한다.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from test_order_executor import FakeClient, _alert
from test_order_executor_fill_poll import FakeClock

from scalp_it.adapters.kiwoom import KiwoomError
from scalp_it.adapters.kiwoom_order import OrderIntent, OrderResult
from scalp_it.realtime.order_executor import LEADER_LOST, OrderExecutor

T0 = datetime(2026, 8, 25, 9, 30, 0)
CODE = "294570"


def _t(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


class HoldingsClient(FakeClient):
    """실 어댑터처럼 is_filled = '잔고에 수량>0'. 잔고는 테스트가 직접 바꾼다."""

    def __init__(self):
        super().__init__(filled=False)
        self.held = 0
        self.holdings_calls = 0
        self.raise_holdings = False
        self._n = 0
        self.own_add_on_qtys = []

    def buy_limit(self, code, qty, price, *, live=False, ref_price=None, exchange="KRX",
                  own_add_on_qty=None):
        self.buys.append((code, qty, price, live))
        self.own_add_on_qtys.append(own_add_on_qty)
        self._n += 1
        intent = OrderIntent(side="buy", code=code, qty=qty, price=price)
        return OrderResult(intent=intent, dry_run=not live, submitted=live, ord_no=f"B{self._n}",
                           return_code=(0 if live else None))

    def holdings(self, *, force=False):
        self.holdings_calls += 1
        if self.raise_holdings:
            raise KiwoomError("잔고 조회 타임아웃")
        return [{"code": CODE, "qty": self.held}] if self.held > 0 else []

    def is_filled(self, ord_no, code=None):
        return any(h["code"] == code and h["qty"] > 0 for h in self.holdings())


def _filled_position(add_qty=1, **kw):
    """live 진입 1주 체결 → 3% 수익 틱에서 추가매수 접수까지 진행한 실행기."""
    c = HoldingsClient()
    ex = OrderExecutor(c, qty=1, live=True, pyramid_arms=(0.03,), pyramid_add_qty=add_qty,
                       **({"fill_poll_interval": 0.0} | kw))
    ex.on_signal(_alert(ts=T0, entry=10000, tp=11000, sl=9000))
    c.held = 1                                         # 진입 1주 체결
    ex.on_tick(CODE, _t(1), 10000)
    pos = ex.positions[0]
    assert pos.status == "filled" and pos.qty == 1
    ex.on_tick(CODE, _t(2), 10300)                     # +3% → 추가매수 접수
    assert len(c.buys) == 2 and pos.add_pending_qty == add_qty
    assert pos.add_ord_no == "B2" and pos.add_base_qty == 1
    return c, ex, pos


def test_live_add_not_filled_while_only_entry_is_held():
    c, ex, pos = _filled_position()
    for s in (3, 4, 5):                                # 잔고는 여전히 진입분 1주뿐
        ex.on_tick(CODE, _t(s), 10300)
    assert pos.add_pending_qty == 1 and pos.qty == 1 and pos.pyramid_next == 0
    c.held = 2                                         # 추가 1주 체결
    ex.on_tick(CODE, _t(6), 10300)
    assert pos.add_pending_qty == 0 and pos.qty == 2 and pos.pyramid_next == 1
    assert pos.add_ord_no is None and pos.add_base_qty is None


def test_live_add_partial_fill_waits_then_credits_filled_part_on_cancel():
    c, ex, pos = _filled_position(add_qty=3)
    c.held = 2                                         # 3주 중 1주만 붙음
    ex.on_tick(CODE, _t(3), 10300)
    assert pos.add_pending_qty == 3 and pos.qty == 1   # 부분 체결은 미체결
    ex.on_tick(CODE, _t(17), 10300)                    # 추가매수 deadline(2+15) → 잔량 취소
    assert c.cancels == [("B2", CODE, 3, True)]
    assert pos.qty == 2                                # 실제로 붙은 1주만 반영
    assert pos.add_pending_qty == 0 and pos.pyramid_next == 1


def test_live_add_unfilled_cancels_on_timeout_without_qty_change():
    c, ex, pos = _filled_position()
    ex.on_tick(CODE, _t(10), 10300)
    assert not c.cancels
    ex.on_tick(CODE, _t(17), 10300)                    # deadline 도달, 잔고 그대로 → 취소
    assert c.cancels == [("B2", CODE, 1, True)]
    assert pos.qty == 1 and pos.add_pending_qty == 0 and pos.pyramid_next == 1


def test_live_add_fill_poll_still_throttled():
    clock = FakeClock()
    c, ex, pos = _filled_position(fill_poll_interval=1.0, clock=clock)
    clock.now += 5.0                                   # 접수 뒤 간격 경과
    before = c.holdings_calls
    for i in range(10):                                # 같은 1초 안의 틱 10개
        clock.now += 0.05
        ex.on_tick(CODE, _t(3 + i * 0.1), 10300)
    assert c.holdings_calls == before + 1
    assert pos.add_pending_qty == 1


def test_live_add_skipped_when_base_snapshot_fails():
    c = HoldingsClient()
    ex = OrderExecutor(c, qty=1, live=True, pyramid_arms=(0.03,), pyramid_add_qty=1,
                       fill_poll_interval=0.0)
    ex.on_signal(_alert(ts=T0, entry=10000, tp=11000, sl=9000))
    c.held = 1
    ex.on_tick(CODE, _t(1), 10000)
    c.raise_holdings = True                            # 접수 전 잔고조회 실패
    ex.on_tick(CODE, _t(2), 10300)
    pos = ex.positions[0]
    assert len(c.buys) == 1                            # 추가매수 안 나감
    assert pos.add_pending_qty == 0 and pos.pyramid_next == 1


def test_live_add_on_requests_own_position_exemption_with_current_qty():
    """#27: live 추가매수만 '자기 포지션' 예외를 청하고, 그 포지션의 현재 수량을 넘긴다."""
    c, ex, pos = _filled_position()
    assert c.own_add_on_qtys == [None, 1]              # 진입 매수는 예외 없음, 추가매수는 1주
    c.held = 2                                         # 1단계 체결
    ex.on_tick(CODE, _t(3), 10300)
    assert pos.qty == 2


def test_dry_run_add_on_does_not_request_exemption():
    """#27: dry-run 은 계좌 실보유가 없으니 예전 경로 그대로(예외 인자 없음)."""
    c = HoldingsClient()
    ex = OrderExecutor(c, qty=1, live=False, pyramid_arms=(0.03,), pyramid_add_qty=1)
    ex.on_signal(_alert(ts=T0, entry=10000, tp=11000, sl=9000))
    ex.on_tick(CODE, _t(1), 9999)                      # 관통 → 진입 체결(dry 근사)
    assert ex.positions[0].status == "filled"
    ex.on_tick(CODE, _t(2), 10300)
    assert len(c.buys) == 2 and c.own_add_on_qtys == [None, None]


# ---------------------------------------------- 전량 청산 전에 추가매수를 정리한다


def test_stop_cancels_a_resting_add_before_selling():
    c, ex, pos = _filled_position()
    ex.on_tick(CODE, _t(3), 8900)                      # 손절선(9000) 아래, 추가분 미체결
    assert [x[0] for x in c.cancels] == ["B2"]
    assert pos.add_pending_qty == 0
    assert c.sells and c.sells[-1][1] == 1


def test_leader_lost_cancels_a_resting_add_before_selling():
    c, ex, pos = _filled_position()
    ex.on_leader_state("124500", _t(3), LEADER_LOST)
    assert [x[0] for x in c.cancels] == ["B2"] and pos.add_pending_qty == 0
    assert pos.status == "selling" and c.sells[-1][1] == 1


def test_exit_sells_an_add_that_filled_just_before():
    c, ex, pos = _filled_position()
    c.held = 2
    ex.on_tick(CODE, _t(3), 8900)
    assert not c.cancels and pos.qty == 2 and c.sells[-1][1] == 2


def test_rejected_add_cancel_holds_the_sell_and_retries():
    """취소 거부 = 방금 체결됐을 수 있다. 다음 틱에 체결을 확인하고 전량을 판다."""
    c, ex, pos = _filled_position()
    c._cancel_rc = 1
    ex.on_tick(CODE, _t(3), 8900)
    assert pos.status == "filled" and not c.sells
    c.held = 2
    ex.on_tick(CODE, _t(4), 8900)
    assert pos.status == "selling" and c.sells[-1][1] == 2
