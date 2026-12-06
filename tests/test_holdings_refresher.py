"""백그라운드 잔고 갱신 테스트(감사 A-07, issue #26). 네트워크 없음 — 전부 MockTransport.

매수 직전 잔고 가드는 on_frame 안에서 돈다. 갱신이 켜져 있으면 가드는 HTTP 를 타지 않고
스냅샷만 읽어야 하며, 스냅샷이 없거나 실패했거나 ``holdings_ttl`` 보다 묵었으면 예전과
같은 "잔고조회 실패 → fail-closed" 사유로 매수를 막아야 한다.
"""

import threading
import time

import httpx
import pytest

from scalp_it.adapters.kiwoom_order import KiwoomOrderClient, OrderGuardConfig

HELD = {"stk_cd": "A294570", "stk_nm": "가짜보유", "rmnd_qty": "1",
        "trde_able_qty": "1", "cur_prc": "10000"}
WL = frozenset({"294570", "111111"})
FAIL_PREFIX = "주문 직전 잔고조회 실패 → fail-closed 로 주문 거부"


class Bank:
    """``kt00018`` 호출을 세고, ``block`` 이 서 있으면 ``release`` 까지 붙잡는 mock 라우터."""

    def __init__(self, rows=None):
        self.rows = [HELD] if rows is None else rows
        self.fail = False
        self.block = False
        self.release = threading.Event()
        self.balance_calls = 0
        self.balance_threads: list[str] = []
        self.order_posts = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        api = request.headers.get("api-id", "")
        if path == "/oauth2/token":
            return httpx.Response(200, json={"return_code": 0, "token": "tok"})
        if path == "/api/dostk/acnt" and api == "kt00018":
            self.balance_calls += 1
            self.balance_threads.append(threading.current_thread().name)
            if self.block:
                self.release.wait(10)
            if self.fail:
                return httpx.Response(200, json={"return_code": 3, "return_msg": "조회 실패"})
            return httpx.Response(200, json={"return_code": 0,
                                             "acnt_evlt_remn_indv_tot": self.rows})
        if path == "/api/dostk/ordr":
            self.order_posts += 1
            return httpx.Response(200, json={"return_code": 0, "ord_no": "1"})
        return httpx.Response(404, json={"return_code": 9})


class Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def _client(bank: Bank, clock: Clock | None = None, *, verify: bool = True) -> KiwoomOrderClient:
    return KiwoomOrderClient(
        "key", "secret", guard=OrderGuardConfig(whitelist=WL),
        client=httpx.Client(transport=httpx.MockTransport(bank)),
        sleeper=lambda _s: None, verify_holdings_before_order=verify,
        monotonic=clock,
    )


def _wait(cond, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("조건이 제한 시간 안에 성립하지 않았다")
        time.sleep(0.005)


@pytest.fixture
def started():
    """테스트가 띄운 갱신 스레드를 끝에 반드시 멈춘다."""
    made: list[tuple[KiwoomOrderClient, Bank]] = []

    def start(c: KiwoomOrderClient, bank: Bank, interval: float = 3600.0) -> KiwoomOrderClient:
        made.append((c, bank))
        c.start_holdings_refresher(interval=interval)
        return c

    yield start
    for c, bank in made:
        bank.release.set()
        c.stop_holdings_refresher(timeout=5)


def test_refresh_runs_in_background_thread(started):
    bank = Bank()
    c = started(_client(bank), bank)
    _wait(lambda: bank.balance_calls >= 1)
    assert bank.balance_threads[0] == "kiwoom-holdings"
    assert c.holdings_refresher_running


def test_guard_reads_snapshot_without_http_and_keeps_reasons(started):
    """프레임 경로(submit)는 kt00018 을 부르지 않는다. 차단·통과 결정과 사유는 동기 경로와 같다."""
    sync_bank = Bank()
    sync = _client(sync_bank)
    want_block = sync.buy_limit("294570", 1, 10000, ref_price=10000)
    want_pass = sync.buy_limit("111111", 1, 10000, ref_price=10000)

    bank = Bank()
    c = started(_client(bank), bank)
    _wait(lambda: c._bg_snapshot is not None)
    calls = bank.balance_calls
    got_block = c.buy_limit("294570", 1, 10000, ref_price=10000)
    got_pass = c.buy_limit("111111", 1, 10000, ref_price=10000)
    assert bank.balance_calls == calls          # 프레임 경로에서 HTTP 0회

    assert got_block.blocked is True and want_block.blocked is True
    assert got_block.blocked_reason == want_block.blocked_reason
    assert got_pass.blocked is False and want_pass.blocked is False
    assert bank.order_posts == 0                # dry-run


def test_slow_rest_does_not_block_frame_path(started):
    """잔고 REST 가 멈춰 있어도(30초 지연 목) submit 은 즉시 돌아온다."""
    bank = Bank()
    c = _client(bank)
    c.holdings(force=True)                       # 기동 때 동기 조회(_connect_order_client 와 같음)
    bank.block = True                            # 이후 백그라운드 조회는 release 까지 멈춘다
    started(c, bank)
    _wait(lambda: bank.balance_calls >= 2)       # 갱신 스레드가 멈춘 조회에 들어갔다
    t0 = time.perf_counter()
    r = c.buy_limit("111111", 1, 10000, ref_price=10000)
    assert time.perf_counter() - t0 < 1.0
    assert r.blocked is False                    # 기동 때 스냅샷이 아직 신선하다


def test_stale_snapshot_blocks_fail_closed(started):
    clock = Clock()
    bank = Bank()
    c = _client(bank, clock)
    c.holdings(force=True)                       # t=1000 스냅샷
    bank.block = True                            # 이후 갱신은 끝나지 않는다 → 스냅샷이 묵는다
    started(c, bank)
    _wait(lambda: bank.balance_calls >= 2)
    calls = bank.balance_calls

    clock.t = 1000.0 + 4.9                       # 한도(holdings_ttl=5초) 안
    assert c.buy_limit("111111", 1, 10000, ref_price=10000).blocked is False

    clock.t = 1000.0 + 5.0                       # 한도 도달 → 거부
    r = c.buy_limit("111111", 1, 10000, ref_price=10000, live=True)
    assert r.blocked is True
    assert r.blocked_reason.startswith(FAIL_PREFIX)
    assert "묵었다" in r.blocked_reason
    assert bank.order_posts == 0
    assert bank.balance_calls == calls           # 묵었어도 프레임 경로에서 다시 조회하지 않는다


def test_failed_refresh_blocks_with_same_reason_as_sync_failure(started):
    sync_bank = Bank()
    sync_bank.fail = True
    sync_reason = _client(sync_bank).buy_limit("111111", 1, 10000, ref_price=10000).blocked_reason
    assert sync_reason.startswith(FAIL_PREFIX)

    bank = Bank()
    c = _client(bank)
    c.holdings(force=True)                       # 신선한 시드가 있어도
    bank.fail = True                             # 마지막 갱신이 실패하면 막는다
    started(c, bank)
    _wait(lambda: c._bg_snapshot is not None and c._bg_snapshot.error is not None)
    r = c.buy_limit("111111", 1, 10000, ref_price=10000, live=True)
    assert r.blocked is True
    assert r.blocked_reason.startswith(FAIL_PREFIX)
    assert bank.order_posts == 0


def test_no_snapshot_yet_blocks(started):
    bank = Bank()
    bank.block = True                            # 첫 갱신이 끝나지 않는다
    c = started(_client(bank), bank)
    _wait(lambda: bank.balance_calls >= 1)
    r = c.buy_limit("111111", 1, 10000, ref_price=10000)
    assert r.blocked is True and r.blocked_reason.startswith(FAIL_PREFIX)
    assert "아직 없다" in r.blocked_reason


def test_sell_not_affected_by_stale_snapshot(started):
    """가드는 매수 전용이다 — 청산 매도는 스냅샷 상태와 무관(예전과 같음)."""
    bank = Bank()
    bank.block = True
    c = started(_client(bank), bank)
    _wait(lambda: bank.balance_calls >= 1)
    assert c.sell_limit("294570", 1, 10000, ref_price=10000).blocked is False


def test_is_filled_reads_snapshot_and_is_fail_safe_when_stale(started):
    clock = Clock()
    bank = Bank()
    c = _client(bank, clock)
    c.holdings(force=True)
    bank.block = True
    started(c, bank)
    _wait(lambda: bank.balance_calls >= 2)
    calls = bank.balance_calls
    assert c.is_filled("1", "294570") is True
    clock.t += 10.0
    assert c.is_filled("1", "294570") is False   # 묵음 → 체결 단정 안 함
    assert bank.balance_calls == calls


def test_stop_returns_to_sync_path(started):
    bank = Bank()
    c = started(_client(bank), bank)
    _wait(lambda: bank.balance_calls >= 1)
    c.stop_holdings_refresher(timeout=5)
    assert not c.holdings_refresher_running
    calls = bank.balance_calls
    c.holdings(force=True)
    assert bank.balance_calls == calls + 1


def test_refresher_off_by_default_keeps_sync_guard():
    """갱신을 안 켜면 예전처럼 동기 조회(테스트·preopen_check 경로 불변)."""
    bank = Bank()
    c = _client(bank)
    assert not c.holdings_refresher_running
    r = c.buy_limit("294570", 1, 10000, ref_price=10000)
    assert r.blocked is True
    assert bank.balance_calls == 1
