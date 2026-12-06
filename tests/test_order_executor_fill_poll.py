# ruff: noqa: DTZ001 — 테스트 datetime 은 KST naive(프로젝트 표준)
"""P3: live 체결 확인 조회 간격 제한.

live 체결 확인은 동기 잔고조회 HTTP(+어댑터 sleep)라 이벤트 루프를 막는다. 틱마다 부르면
급등주에서 루프가 포화되므로 주문마다 최소 간격으로 제한한다. 간격 사이 틱은 '미체결'.
미체결취소·재호가 직전에는 한 번 강제 조회해 방금 붙은 주문을 취소하지 않는다.
dry-run(틱 관통 근사)은 시계를 아예 쓰지 않는다.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from test_order_executor import FakeClient, _alert

from scalp_it.realtime.order_executor import OrderExecutor

T0 = datetime(2026, 8, 25, 9, 30, 0)
CODE = "294570"


def _t(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


class FakeClock:
    """주입용 단조 시계 — 테스트가 직접 시간을 민다."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class CountingClient(FakeClient):
    """is_filled·holdings 호출 횟수를 센다(= 실서버였다면 HTTP 횟수)."""

    def __init__(self, filled=False, holdings=None, cancel_rc=0):
        super().__init__(filled=filled, cancel_rc=cancel_rc, holdings=holdings)
        self.fill_calls = 0
        self.holdings_calls = 0

    def is_filled(self, ord_no, code=None):
        self.fill_calls += 1
        return super().is_filled(ord_no, code)

    def holdings(self, *, force=False):
        self.holdings_calls += 1
        return super().holdings(force=force)


def test_live_buy_fill_poll_throttled_within_interval():
    c = CountingClient(filled=False)
    clock = FakeClock()
    ex = OrderExecutor(c, qty=1, live=True, fill_poll_interval=1.0, clock=clock)
    ex.on_signal(_alert(ts=T0, entry=10000))
    for i in range(20):                                   # 같은 벽시계 1초 안에 틱 20개
        clock.now += 0.04
        ex.on_tick(CODE, _t(0.1 + i * 0.1), 9990)
    assert c.fill_calls == 1                              # 첫 틱만 실조회
    assert ex.positions[0].status == "pending"
    clock.now += 1.0                                      # 간격 경과
    ex.on_tick(CODE, _t(3), 9990)
    assert c.fill_calls == 2
    ex.on_tick(CODE, _t(3.1), 9990)                       # 다시 간격 안
    assert c.fill_calls == 2


def test_live_buy_fill_detected_on_next_poll_after_interval():
    c = CountingClient(filled=False)
    clock = FakeClock()
    ex = OrderExecutor(c, qty=1, live=True, fill_poll_interval=1.0, clock=clock)
    ex.on_signal(_alert(ts=T0, entry=10000))
    ex.on_tick(CODE, _t(1), 9990)
    c._filled = True                                      # 브로커 쪽에서 체결됨
    ex.on_tick(CODE, _t(1.5), 9990)                       # 간격 안 — 아직 모른다
    assert ex.positions[0].status == "pending"
    clock.now += 1.0
    ex.on_tick(CODE, _t(2), 9990)
    assert ex.positions[0].status == "filled"
    assert c.fill_calls == 2


def test_unfilled_timeout_still_cancels_on_schedule_when_throttled():
    c = CountingClient(filled=False)
    clock = FakeClock()                                   # 벽시계를 멈춰 매 틱이 간격 안
    ex = OrderExecutor(c, qty=1, live=True, unfilled_timeout=15.0,
                       fill_poll_interval=1.0, clock=clock)
    ex.on_signal(_alert(ts=T0, entry=10000))
    ex.on_tick(CODE, _t(1), 9990)
    ex.on_tick(CODE, _t(14.9), 9990)
    assert ex.positions[0].status == "pending" and c.cancels == []
    ex.on_tick(CODE, _t(15), 9990)                        # 취소 시각 — 강제 조회 후 취소
    assert c.fill_calls == 2
    assert len(c.cancels) == 1 and c.cancels[0][0] == "B1"
    assert ex.positions == []
    assert ex.history[-1].status == "cancelled"
    assert ex.history[-1].exit_reason == "미체결취소"


def test_forced_poll_at_deadline_catches_late_fill_instead_of_cancelling():
    c = CountingClient(filled=False)
    clock = FakeClock()
    ex = OrderExecutor(c, qty=1, live=True, unfilled_timeout=15.0,
                       fill_poll_interval=1.0, clock=clock)
    ex.on_signal(_alert(ts=T0, entry=10000))
    ex.on_tick(CODE, _t(14.5), 9990)
    c._filled = True                                      # 마지막 조회 직후 체결
    ex.on_tick(CODE, _t(15), 9990)                        # 간격 안이지만 취소 직전 → 강제 조회
    assert c.cancels == []
    assert ex.positions[0].status == "filled"


def test_forced_poll_bypasses_interval_only_once_per_order():
    """취소가 거부돼 매 틱 재시도해도 강제 조회는 한 번 — 이후는 간격 제한."""
    c = CountingClient(filled=False, cancel_rc=-1)
    clock = FakeClock()
    ex = OrderExecutor(c, qty=1, live=True, unfilled_timeout=15.0,
                       fill_poll_interval=1.0, clock=clock)
    ex.on_signal(_alert(ts=T0, entry=10000))
    ex.on_tick(CODE, _t(1), 9990)
    for i in range(5):
        ex.on_tick(CODE, _t(15 + i * 0.1), 9990)
    assert c.fill_calls == 2                              # 첫 조회 + 강제 1회
    assert len(c.cancels) == 5                            # 취소 재시도는 기존대로 매 틱
    assert ex.positions[0].status == "pending"
    clock.now += 1.0
    ex.on_tick(CODE, _t(16), 9990)
    assert c.fill_calls == 3


def test_live_sell_fill_poll_throttled():
    c = CountingClient(filled=True, holdings=[{"code": CODE, "qty": 1}])
    clock = FakeClock()
    ex = OrderExecutor(c, qty=1, live=True, fill_poll_interval=1.0, clock=clock)
    ex.on_signal(_alert(ts=T0, entry=10000, tp=10050))
    ex.on_tick(CODE, _t(1), 9990)                         # 매수 체결(첫 조회)
    ex.on_tick(CODE, _t(2), 10050)                        # 익절 매도 접수(S1)
    assert ex.positions[0].status == "selling"
    for i in range(10):
        ex.on_tick(CODE, _t(3 + i * 0.1), 10060)
    assert c.holdings_calls == 1                          # 새 주문번호 첫 조회만
    c._holdings = []                                      # 잔고에서 빠짐 = 매도 체결
    ex.on_tick(CODE, _t(4.5), 10060)                      # 간격 안 — 아직 모른다
    assert ex.positions and ex.positions[0].status == "selling"
    clock.now += 1.0
    ex.on_tick(CODE, _t(5), 10060)
    assert c.holdings_calls == 2
    assert ex.history[-1].status == "exited"


def test_dry_run_never_reads_clock_or_polls_broker():
    def _boom() -> float:
        raise AssertionError("dry-run 은 시계를 쓰면 안 된다")

    c = CountingClient(filled=False)
    ex = OrderExecutor(c, qty=1, live=False, fill_poll_interval=1.0, clock=_boom)
    ex.on_signal(_alert(ts=T0, entry=10000, tp=10050))
    ex.on_tick(CODE, _t(0.1), 10000)                      # 닿기만 — through 기준 미체결
    assert ex.positions[0].status == "pending"
    ex.on_tick(CODE, _t(0.2), 9999)                       # 관통 → 같은 틱에 바로 체결(제한 없음)
    assert ex.positions[0].status == "filled"
    ex.on_tick(CODE, _t(0.3), 10050)                      # 익절 매도 접수
    ex.on_tick(CODE, _t(0.4), 10051)                      # 관통 → 청산 체결
    assert ex.history[-1].status == "exited"
    assert c.fill_calls == 0 and c.holdings_calls == 0
