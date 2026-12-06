# ruff: noqa: DTZ001 — 테스트 datetime 은 KST naive(프로젝트 표준)
"""#27: live 불타기 추가매수는 **실행기 자신의 포지션**에 한해서만 보유 차단 예외를 받는다.

추가매수 종목은 정의상 이미 보유 중이라 매수 직전 잔고 가드가 늘 막았다(불타기가 라이브에서
죽은 기능). 소유자 결정: 예외는 실행기가 오늘 연 포지션의 추가매수뿐이고, 계좌 수량이 실행기
장부 수량과 정확히 같을 때만이다. 환경변수 보유 종목·세션 시작 때 보유 종목은 절대 차단,
신규 진입은 예전 그대로, 잔고 스냅샷이 묵거나 조회가 실패하면 fail-closed.
**실 api.kiwoom.com 으로는 안 나간다** — 전부 MockTransport.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta

import httpx
import pytest
from test_kiwoom_order import FAKE_HELD, Recorder
from test_order_executor import _alert

from scalp_it.adapters.kiwoom_order import (
    BUY_API_ID,
    HELD_CODES_ENV,
    KiwoomOrderClient,
    OrderGuardConfig,
    _HoldingsSnapshot,
)
from scalp_it.realtime.order_executor import OrderExecutor

CODE = "294570"
OTHER = "111111"
ENV_HELD = FAKE_HELD[0]
T0 = datetime(2026, 8, 25, 9, 30, 0)


@pytest.fixture(autouse=True)
def _held_env(monkeypatch):
    monkeypatch.setenv(HELD_CODES_ENV, ",".join(FAKE_HELD))


def _row(code: str, qty: int) -> dict:
    return {"stk_cd": f"A{code}", "stk_nm": "", "rmnd_qty": str(qty),
            "trde_able_qty": str(qty), "cur_prc": "10000"}


def _client(rec: Recorder, clock=None) -> KiwoomOrderClient:
    # holdings_ttl=0 → 동기 경로가 매번 잔고를 다시 조회한다(테스트가 잔고를 바꾸면 바로 보인다).
    return KiwoomOrderClient(
        "key", "secret",
        guard=OrderGuardConfig(whitelist=frozenset({CODE, OTHER, ENV_HELD})),
        client=httpx.Client(transport=httpx.MockTransport(rec)),
        sleeper=lambda _s: None, verify_holdings_before_order=True, holdings_ttl=0.0,
        monotonic=clock,
    )


def _started_empty(rec: Recorder) -> KiwoomOrderClient:
    """세션 시작 때 계좌가 비어 있던 클라이언트(시작 차단 목록 없음)."""
    c = _client(rec)
    assert c.refresh_blocklist_from_account() == set()
    return c


def _add_on(c: KiwoomOrderClient, code: str = CODE, own: int | None = 1, *, live: bool = True):
    return c.buy_limit(code, 1, 10300, live=live, ref_price=10300, own_add_on_qty=own)


# ------------------------------------------------------------------ 통과

def test_own_add_on_allowed_when_account_qty_equals_own_qty():
    rec = Recorder()
    c = _started_empty(rec)
    rec.holdings = [_row(CODE, 1)]                     # 실행기가 연 1주가 계좌에 잡힘
    r = _add_on(c, own=1)
    assert r.blocked is False and r.submitted is True
    assert [api for api, _ in rec.order_posts] == [BUY_API_ID]


def test_own_add_on_still_merges_other_holdings_into_buy_block():
    """예외는 그 종목 하나뿐 — 같은 잔고의 다른 보유 종목은 매수 차단에 병합된다."""
    rec = Recorder()
    c = _started_empty(rec)
    rec.holdings = [_row(CODE, 1), _row(OTHER, 5)]
    assert _add_on(c, own=1).blocked is False
    assert OTHER in c._order_guard.dynamic_buy_block
    rec.holdings = []                                  # 다음 조회에서 OTHER 가 빠져도
    plain = c.buy_limit(OTHER, 1, 10000, live=True, ref_price=10000)
    assert plain.blocked is True and "보유" in plain.blocked_reason   # 병합분이 계속 막는다
    assert len(rec.order_posts) == 1


def test_own_add_on_keeps_other_guards_whitelist_and_price_band():
    rec = Recorder()
    c = _started_empty(rec)
    rec.holdings = [_row(CODE, 1)]
    far = c.buy_limit(CODE, 1, 12000, live=True, ref_price=10000, own_add_on_qty=1)
    assert far.blocked is True and "밖" in far.blocked_reason
    rec.holdings = [_row("333333", 1)]
    off = c.buy_limit("333333", 1, 10000, live=True, ref_price=10000, own_add_on_qty=1)
    assert off.blocked is True and "화이트리스트" in off.blocked_reason
    assert rec.order_posts == []


# ------------------------------------------------------------------ 차단

def test_own_add_on_blocked_when_account_qty_differs():
    """손으로 산 2주가 섞였다(계좌 3주 ≠ 실행기 1주) → 막고 사유를 분명히 남긴다."""
    rec = Recorder()
    c = _started_empty(rec)
    rec.holdings = [_row(CODE, 3)]
    r = _add_on(c, own=1)
    assert r.blocked is True
    assert "계좌 보유 3주" in r.blocked_reason and "실행기 보유 1주" in r.blocked_reason
    assert rec.order_posts == []


def test_own_add_on_blocked_when_account_has_none():
    rec = Recorder()
    c = _started_empty(rec)
    r = _add_on(c, own=1)                              # 계좌에 0주
    assert r.blocked is True and "계좌 보유 0주" in r.blocked_reason
    assert rec.order_posts == []


def test_env_held_code_blocked_even_as_own_add_on():
    rec = Recorder()
    c = _started_empty(rec)
    rec.holdings = [_row(ENV_HELD, 1)]
    r = _add_on(c, ENV_HELD, own=1)
    assert r.blocked is True and "블록리스트" in r.blocked_reason
    assert rec.order_posts == []


def test_code_held_at_startup_blocked_even_if_qty_matches():
    rec = Recorder(holdings=[_row(CODE, 1)])
    c = _client(rec)
    assert c.refresh_blocklist_from_account() == {CODE}
    r = _add_on(c, own=1)                              # 수량이 맞아도 시작 때 보유분은 절대 차단
    assert r.blocked is True and "세션 시작" in r.blocked_reason
    assert rec.order_posts == []


def test_plain_buy_of_held_code_still_blocked():
    """신규 진입(예외 인자 없음)은 예전 그대로 — 보유 종목이면 막힌다."""
    rec = Recorder()
    c = _started_empty(rec)
    rec.holdings = [_row(CODE, 1)]
    r = c.buy_limit(CODE, 1, 10000, live=True, ref_price=10000)
    assert r.blocked is True and "보유" in r.blocked_reason
    assert rec.order_posts == []


def test_holdings_fetch_failure_blocks_own_add_on_fail_closed():
    rec = Recorder()
    c = _started_empty(rec)
    rec.holdings_fail = True
    r = _add_on(c, own=1)
    assert r.blocked is True and "fail-closed" in r.blocked_reason
    assert rec.order_posts == []


class _Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_stale_background_snapshot_blocks_own_add_on():
    """백그라운드 스냅샷(#42)이 묵음 한도를 넘으면 수량이 맞아도 fail-closed."""
    clock = _Clock()
    rec = Recorder()
    c = _client(rec, clock)
    # 갱신 스레드를 실제로 띄우지 않고 '켜진 상태'만 흉내 낸다(스냅샷은 테스트가 넣는다).
    c._bg_thread = threading.Thread(target=lambda: None)
    c._bg_max_age = 7.0
    c._bg_snapshot = _HoldingsSnapshot(1000.0, ({"code": CODE, "qty": 1},))
    clock.t = 1003.0                                   # 한도 안 → 통과
    assert _add_on(c, own=1, live=False).blocked is False
    clock.t = 1007.0                                   # 한도 도달 → 거부
    r = _add_on(c, own=1)
    assert r.blocked is True and "fail-closed" in r.blocked_reason and "묵었다" in r.blocked_reason
    assert rec.order_posts == []


def test_buy_after_own_position_closed_is_blocked_again_while_still_held():
    """포지션이 끝나면 실행기는 더 이상 예외를 청하지 않는다 — 계좌에 남은 주식이 있으면 막힌다."""
    rec = Recorder()
    c = _started_empty(rec)
    rec.holdings = [_row(CODE, 1)]
    assert _add_on(c, own=1).blocked is False          # 포지션 살아 있을 때: 통과
    rec.holdings = [_row(CODE, 2)]                     # 청산 뒤에도 (수동 등으로) 계좌에 남음
    r = c.buy_limit(CODE, 1, 10000, live=True, ref_price=10000)   # 새 진입 = 예외 없음
    assert r.blocked is True and "보유" in r.blocked_reason
    assert len(rec.order_posts) == 1


# ------------------------------------------------------------------ 실행기 + 실제 어댑터

def _executor(rec: Recorder, notices: list[str]) -> tuple[OrderExecutor, KiwoomOrderClient]:
    c = _started_empty(rec)
    ex = OrderExecutor(c, qty=1, live=True, pyramid_arms=(0.03,), pyramid_add_qty=1,
                       fill_poll_interval=0.0, notice=notices.append)
    return ex, c


def test_executor_live_pyramid_add_on_passes_real_guard():
    rec = Recorder()
    notices: list[str] = []
    ex, _c = _executor(rec, notices)
    ex.on_signal(_alert(ts=T0, entry=10000, tp=11000, sl=9000))
    assert len(rec.order_posts) == 1                   # 진입 매수(무보유) 접수
    rec.holdings = [_row(CODE, 1)]                     # 진입 1주 체결
    ex.on_tick(CODE, T0 + timedelta(seconds=1), 10000)
    pos = ex.positions[0]
    assert pos.status == "filled" and pos.qty == 1
    ex.on_tick(CODE, T0 + timedelta(seconds=2), 10300)  # +3% → 추가매수
    assert [api for api, _ in rec.order_posts] == [BUY_API_ID, BUY_API_ID]
    assert pos.add_pending_qty == 1 and pos.add_base_qty == 1
    assert any("불타기 발동" in n for n in notices)


def test_executor_live_pyramid_blocked_with_notice_when_manual_shares_mixed():
    rec = Recorder()
    notices: list[str] = []
    ex, _c = _executor(rec, notices)
    ex.on_signal(_alert(ts=T0, entry=10000, tp=11000, sl=9000))
    rec.holdings = [_row(CODE, 1)]
    ex.on_tick(CODE, T0 + timedelta(seconds=1), 10000)
    rec.holdings = [_row(CODE, 3)]                     # 손으로 2주 더 삼
    ex.on_tick(CODE, T0 + timedelta(seconds=2), 10300)
    pos = ex.positions[0]
    assert len(rec.order_posts) == 1                   # 추가매수 안 나감
    assert pos.add_pending_qty == 0 and pos.pyramid_next == 1
    assert any("불타기 차단" in n and "계좌 보유 3주" in n for n in notices)
