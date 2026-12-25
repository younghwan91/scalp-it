# ruff: noqa: DTZ001 — 테스트 datetime 은 KST naive(프로젝트 표준)
"""브로커 응답이 유실돼도 청산은 나가고, 같은 주식을 두 번 팔지 않는다. 네트워크 없음.

``Broker`` 는 주문·잔고를 들고 있는 가짜 거래소다. 접수는 됐는데 응답만 잃는 경우와
접수 자체가 안 된 경우를 따로 만들 수 있다.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest
from test_order_executor import _alert
from test_order_executor_fill_poll import FakeClock

from scalp_it.adapters.kiwoom import KiwoomError
from scalp_it.adapters.kiwoom_order import OrderIntent, OrderResult
from scalp_it.realtime.order_executor import LEADER_LOST, OrderExecutor

T0 = datetime(2026, 8, 25, 9, 30, 0)
CODE = "294570"


def _t(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


class Broker:
    def __init__(self):
        self.held = 0
        self.open: dict[str, dict] = {}      # ord_no → {side, qty, price}
        self.buys, self.sells, self.cancels = [], [], []
        self.lose_sell: list[str] = []       # 매도마다 하나씩 소비: accepted|dropped|rc_none|no_ord_no
        self.lose_cancel = 0                 # 취소는 성사, 응답만 유실할 횟수
        self.refuse_cancel = False           # 취소를 거부하고 주문은 살아 있다
        self.lookup_down = False
        self.hide_side = False
        self.hide_orders = False             # 미체결 목록에서 빠진다(잔고의 매매가능수량만 안다)
        self.lookups = 0
        self._n = 0

    # --- 테스트가 부르는 시장 사건
    def fill(self, ord_no, qty=None):
        o = self.open[ord_no]
        qty = o["qty"] if qty is None else qty
        self.held += qty if o["side"] == "buy" else -qty
        assert self.held >= 0, "무보유 매도"
        o["qty"] -= qty
        if o["qty"] == 0:
            del self.open[ord_no]

    def open_sells(self):
        return {k: v for k, v in self.open.items() if v["side"] == "sell"}

    # --- KiwoomOrderClient 인터페이스
    def _accept(self, side, qty, price):
        self._n += 1
        no = f"{self._n:07d}"
        self.open[no] = {"side": side, "qty": qty, "price": price}
        return no

    def _result(self, side, code, qty, price, no, rc=0):
        return OrderResult(intent=OrderIntent(side=side, code=code, qty=qty, price=price),
                           dry_run=False, submitted=True, ord_no=no, return_code=rc)

    def buy_limit(self, code, qty, price, *, live=False, ref_price=None, own_add_on_qty=None):
        self.buys.append((qty, price))
        return self._result("buy", code, qty, price, self._accept("buy", qty, price))

    def sell_limit(self, code, qty, price, *, live=False, ref_price=None):
        self.sells.append((qty, price))
        resting = sum(o["qty"] for o in self.open_sells().values())
        how = self.lose_sell.pop(0) if self.lose_sell else ""
        if how == "dropped":
            raise httpx.ReadTimeout("timed out")
        if qty > self.held - resting:
            raise KiwoomError("주문 실패: return_code=20 매도가능수량 부족")
        no = self._accept("sell", qty, price)
        if how == "accepted":
            raise httpx.ReadTimeout("timed out")
        return self._result("sell", code, qty, price, None if how in ("rc_none", "no_ord_no") else no,
                            rc=None if how == "rc_none" else 0)

    def cancel(self, ord_no, code, qty, *, live=False):
        self.cancels.append(ord_no)
        if self.refuse_cancel or ord_no not in self.open:
            return self._result("cancel", code, qty, 0, ord_no, rc=2)
        del self.open[ord_no]
        if self.lose_cancel:
            self.lose_cancel -= 1
            raise httpx.ReadTimeout("timed out")
        return self._result("cancel", code, qty, 0, ord_no)

    def _lookup(self):
        self.lookups += 1
        if self.lookup_down:
            raise httpx.ReadTimeout("lookup timed out")

    def unfilled_orders(self, code=None):
        self._lookup()
        if self.hide_orders:
            return []
        return [{"ord_no": k, "code": CODE, "unfilled_qty": o["qty"],
                 "side": None if self.hide_side else o["side"]} for k, o in self.open.items()]

    def holdings(self, *, force=False):
        self._lookup()
        resting = sum(o["qty"] for o in self.open_sells().values())
        return ([{"code": CODE, "qty": self.held, "sellable": self.held - resting}]
                if self.held else [])

    def is_filled(self, ord_no, code=None):
        return self.held > 0


def _filled(qty=1, **kw):
    """live 로 ``qty`` 주를 체결시킨 실행기."""
    b, notes = Broker(), []
    ex = OrderExecutor(b, qty=qty, live=True, notice=notes.append,
                       **({"fill_poll_interval": 0.0} | kw))
    ex.on_signal(_alert(ts=T0, entry=10000, tp=11000, sl=9000, exit_after=9999))
    b.fill("0000001")
    ex.on_tick(CODE, _t(1), 10000)
    assert ex.positions[0].status == "filled"
    return b, ex, notes


def _with_add(add_qty=1, **kw):
    """거기에 불타기 추가매수(#0000002)가 미체결로 걸린 상태."""
    b, ex, notes = _filled(pyramid_arms=(0.03,), pyramid_add_qty=add_qty, **kw)
    ex.on_tick(CODE, _t(2), 10300)
    assert "0000002" in b.open
    return b, ex, notes


def _ticks(ex, n, price=8900, start=3.0, step=0.1):
    for i in range(n):
        ex.on_tick(CODE, _t(start + i * step), price)


def _critical(notes):
    return [n for n in notes if "[중대]" in n]


# ------------------------------------------------------------ A. 추가매수 취소 응답 유실

def test_lost_add_cancel_reply_still_sends_the_stop():
    b, ex, _ = _with_add()
    b.lose_cancel = 1
    _ticks(ex, 3)
    assert b.sells == [(1, 8900)]
    assert len(b.cancels) <= 3
    b.fill("0000003")
    _ticks(ex, 1, start=4)
    assert ex.positions == [] and ex.history[-1].status == "exited"


def test_lost_add_cancel_reply_counts_the_part_that_filled():
    b, ex, _ = _with_add(add_qty=3)
    b.fill("0000002", 2)                       # 3주 중 2주 체결 뒤 잔량 취소, 응답 유실
    b.lose_cancel = 1
    _ticks(ex, 3)
    assert b.sells == [(3, 8900)]


def test_add_that_fills_while_its_cancel_is_refused_is_sold_too():
    b, ex, _ = _with_add()
    b.refuse_cancel = True
    _ticks(ex, 1)
    assert b.sells == []
    b.fill("0000002")
    _ticks(ex, 1, start=4)
    assert b.sells == [(2, 8900)]


def test_add_that_cannot_be_cancelled_does_not_hold_the_stop_forever():
    """추가매수가 살아 있고 취소는 계속 거부 — 가진 만큼 팔고, 추가매수는 끝까지 따라간다."""
    b, ex, notes = _with_add()
    b.refuse_cancel = True
    _ticks(ex, 5)
    assert b.sells == [(1, 8900)] and _critical(notes)
    b.fill("0000003")                          # 보유분 매도 체결
    _ticks(ex, 2, start=4)
    assert ex.positions, "살아 있는 추가매수를 두고 포지션을 버리면 안 된다"
    b.fill("0000002")                          # 뒤늦게 추가매수가 붙었다
    _ticks(ex, 2, start=5)
    assert b.sells == [(1, 8900), (1, 8900)]
    b.fill("0000004")
    _ticks(ex, 2, start=6)
    assert b.held == 0 and ex.positions == [] and ex.history[-1].status == "exited"


def test_add_filling_during_the_sell_is_not_orphaned():
    b, ex, _ = _with_add()
    b.refuse_cancel = True
    _ticks(ex, 5)
    b.fill("0000003")
    b.fill("0000002")                          # 같은 틈에 둘 다 체결 → 잔고는 그대로 1주
    b.refuse_cancel = False
    _ticks(ex, 5, start=30, step=1)
    assert b.sells[-1] == (1, 8900) and len(b.open_sells()) == 1
    b.fill(next(iter(b.open_sells())))
    _ticks(ex, 4, start=36)
    assert b.held == 0 and ex.positions == []


def test_lookup_outage_during_add_cancel_sells_the_known_quantity_and_alerts():
    b, ex, notes = _with_add()
    b.lose_cancel = 1
    b.lookup_down = True
    _ticks(ex, 5)
    assert b.sells == [(1, 8900)] and _critical(notes)


def test_add_reconcile_is_throttled_by_the_clock():
    clock = FakeClock()
    b, ex, _ = _with_add(fill_poll_interval=1.0, clock=clock)
    clock.now += 5
    b.lose_cancel = 1
    _ticks(ex, 50)
    assert len(b.cancels) == 1 and b.sells == []
    clock.now += 1
    _ticks(ex, 50, start=9)
    assert len(b.cancels) == 2 and b.sells == [(1, 8900)]


def test_position_sold_outside_ends_instead_of_selling():
    b, ex, _ = _with_add()
    b.lose_cancel = 1
    b.held = 0                                 # HTS 에서 손으로 팔았다
    _ticks(ex, 5)
    assert b.sells == [] and ex.positions == [] and ex.history[-1].status == "exited"


def test_leader_lost_with_a_lost_add_cancel_reply():
    b, ex, _ = _with_add()
    b.lose_cancel = 1
    ex.on_leader_state("124500", _t(3), LEADER_LOST)
    _ticks(ex, 2, price=10300, start=4)
    assert b.sells == [(1, 10300)]


# ------------------------------------------------------------ B. 매도 응답 유실

@pytest.mark.parametrize("how", ["accepted", "rc_none", "no_ord_no"])
def test_accepted_sell_with_lost_reply_is_adopted_not_resent(how):
    b, ex, _ = _filled()
    b.lose_sell = [how]
    _ticks(ex, 100)
    assert b.sells == [(1, 8900)]
    assert ex.positions[0].sell_ord_no == "0000002"
    b.fill("0000002")
    _ticks(ex, 100, start=14)
    assert len(b.sells) == 1 and ex.positions == []
    assert ex.history[-1].status == "exited" and ex.history[-1].exit_reason == "손절"


def test_adopted_sell_is_repriced_after_the_timeout():
    b, ex, _ = _filled()
    b.lose_sell = ["accepted"]
    _ticks(ex, 3)
    ex.on_tick(CODE, _t(18.1), 8800)           # 접수(3초) + 15초
    assert b.cancels == ["0000002"] and b.sells == [(1, 8900), (1, 8800)]
    assert len(b.open_sells()) == 1


def test_sell_filled_before_the_lookup_stops_at_zero_balance():
    b, ex, _ = _filled()
    b.lose_sell = ["accepted"]
    _ticks(ex, 1)
    b.fill("0000002")
    _ticks(ex, 100, start=4)
    assert len(b.sells) == 1 and ex.history[-1].status == "exited"


def test_sell_that_was_never_accepted_is_resent():
    b, ex, _ = _filled()
    b.lose_sell = ["dropped"]
    _ticks(ex, 4)
    assert b.sells == [(1, 8900), (1, 8900)] and len(b.open_sells()) == 1
    assert ex.positions[0].status == "selling" and not ex.positions[0].sell_unknown


def test_sell_replies_lost_again_and_again_raise_a_critical_alert():
    b, ex, notes = _filled()
    b.lose_sell = ["dropped"] * 50
    _ticks(ex, 12)
    assert _critical(notes)


def test_lookup_outage_after_unknown_sell_never_resends_and_alerts():
    b, ex, notes = _filled()
    b.lose_sell = ["accepted"]
    b.lookup_down = True
    _ticks(ex, 100)
    assert len(b.sells) == 1
    assert 1 <= len(_critical(notes)) <= 15    # 조용하지도, 매 틱 울리지도 않는다
    b.lookup_down = False
    _ticks(ex, 1, start=14)
    assert ex.positions[0].sell_ord_no == "0000002"


def test_lookup_backs_off_while_the_broker_is_down():
    clock = FakeClock()
    b, ex, _ = _filled(fill_poll_interval=1.0, clock=clock)
    b.lose_sell = ["accepted"]
    _ticks(ex, 1)
    b.lookup_down, b.lookups = True, 0
    for i in range(1200):                      # 벽시계 120초
        clock.now += 0.1
        ex.on_tick(CODE, _t(4 + i * 0.1), 8900)
    assert b.lookups <= 20 and len(b.sells) == 1


@pytest.mark.parametrize("blind", ["hide_side", "hide_orders"])
def test_order_we_cannot_identify_blocks_a_second_sell(blind):
    """매수·매도 구분을 못 읽거나 목록에서 빠져도, 뭔가 걸려 있으면 다시 팔지 않는다."""
    b, ex, notes = _filled()
    b.lose_sell = ["accepted"]
    setattr(b, blind, True)
    _ticks(ex, 50)
    assert len(b.sells) == 1 and _critical(notes)


def test_partly_filled_adopted_sell_is_repriced_for_the_rest():
    b, ex, _ = _filled(qty=3)
    b.lose_sell = ["accepted"]
    _ticks(ex, 1)
    b.fill("0000002", 1)
    _ticks(ex, 2, start=4)
    assert ex.positions[0].qty == 2
    ex.on_tick(CODE, _t(19), 8800)
    assert b.sells == [(3, 8900), (2, 8800)]


def test_lost_reply_on_a_partial_exit_keeps_the_rest():
    b, ex, _ = _filled(qty=4, partial_exit_ratio=0.5, partial_exit_gain=0.02)
    b.lose_sell = ["accepted"]
    _ticks(ex, 3, price=10250)
    assert b.sells == [(2, 10250)]
    b.fill("0000002")
    _ticks(ex, 2, price=10250, start=4)
    pos = ex.positions[0]
    assert pos.status == "filled" and pos.qty == 2 and pos.partial_done


def test_rejected_sell_is_still_retried_next_tick():
    b, ex, _ = _filled()
    b.held = 0
    _ticks(ex, 1)                              # 브로커가 답한 거부 → 주문은 없다
    b.held = 1
    _ticks(ex, 1, start=4)
    assert len(b.sells) == 2 and ex.positions[0].status == "selling"


# ------------------------------------------------------------ 매도 재호가의 취소 응답 유실

def test_lost_cancel_reply_while_repricing_a_sell():
    b, ex, _ = _filled()
    _ticks(ex, 1)
    b.lose_cancel = 1
    _ticks(ex, 4, price=8800, start=18.5)
    assert b.sells == [(1, 8900), (1, 8800)] and len(b.open_sells()) == 1


def test_refused_sell_cancel_with_the_order_alive_never_doubles():
    b, ex, _ = _filled()
    _ticks(ex, 1)
    b.refuse_cancel = True
    _ticks(ex, 60, price=8800, start=18.5, step=1)
    assert len(b.sells) == 1 and ex.positions[0].status == "selling"
    b.refuse_cancel = False
    for i in range(16):                        # 다음 타임아웃에 취소가 되면 그때 한 번 재호가
        if len(b.sells) == 2:
            break
        ex.on_tick(CODE, _t(80 + i), 8800)
    assert b.sells == [(1, 8900), (1, 8800)] and len(b.open_sells()) == 1


def test_lookup_outage_while_repricing_falls_back_to_retrying_the_cancel():
    b, ex, notes = _filled()
    _ticks(ex, 1)
    b.refuse_cancel = b.lookup_down = True
    _ticks(ex, 60, price=8800, start=18.5, step=1)
    assert len(b.sells) == 1 and len(b.cancels) >= 2 and _critical(notes)


# ------------------------------------------------------------ 마감 flush — 다음 틱이 없다

def test_flush_with_lost_add_cancel_reply_sells():
    b, ex, _ = _with_add()
    b.lose_cancel = 1
    ex.flush(_t(10))
    assert b.sells == [(1, 10300)]


def test_flush_resolves_an_unknown_sell():
    b, ex, _ = _filled()
    b.lose_sell = ["dropped"]
    _ticks(ex, 1)
    ex.flush(_t(4))
    assert len(b.sells) == 2 and len(b.open_sells()) == 1


def test_flush_own_sell_reply_lost_is_reconciled():
    b, ex, _ = _filled()
    b.lose_sell = ["dropped"]
    ex.flush(_t(4))
    assert len(b.sells) == 2 and len(b.open_sells()) == 1


def test_flush_unknown_sell_that_filled_is_closed():
    b, ex, _ = _filled()
    b.lose_sell = ["accepted"]
    _ticks(ex, 1)
    b.fill("0000002")
    ex.flush(_t(4))
    assert len(b.sells) == 1 and ex.positions == [] and ex.history[-1].status == "exited"


def test_flush_reprices_when_the_cancel_reply_is_lost():
    b, ex, _ = _filled()
    _ticks(ex, 1)
    ex.on_tick(CODE, _t(4), 8800)
    b.lose_cancel = 1
    ex.flush(_t(5))
    assert b.sells == [(1, 8900), (1, 8800)] and len(b.open_sells()) == 1


def test_flush_with_lookup_down_alerts_and_does_not_double():
    b, ex, notes = _filled()
    b.lose_sell = ["accepted"]
    b.lookup_down = True
    _ticks(ex, 1)
    ex.flush(_t(4))
    assert len(b.sells) == 1 and _critical(notes)
