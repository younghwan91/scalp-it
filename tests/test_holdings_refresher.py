"""백그라운드 잔고 갱신 테스트(감사 A-07, issue #26). 네트워크 없음 — 전부 MockTransport.

매수 직전 잔고 가드는 on_frame 안에서 돈다. 갱신이 켜져 있으면 가드는 HTTP 를 타지 않고
마지막 성공 스냅샷만 읽어야 하며, 성공 스냅샷이 없거나 묵음 한도를 넘었으면 예전과 같은
"잔고조회 실패 → fail-closed" 사유로 매수를 막아야 한다. 조회 한 번 실패는 한도 안의 성공
스냅샷을 지우지 않는다.
"""

import threading
import time

import httpx
import pytest

from scalp_it.adapters.kiwoom_order import (
    HOLDINGS_REFRESH_INTERVAL_S,
    HOLDINGS_REFRESH_TIMEOUT_S,
    KiwoomOrderClient,
    OrderGuardConfig,
    holdings_backoff_s,
)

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
        self.timeouts: list[object] = []
        self.order_posts = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        api = request.headers.get("api-id", "")
        if path == "/oauth2/token":
            return httpx.Response(200, json={"return_code": 0, "token": "tok"})
        if path == "/api/dostk/acnt" and api == "kt00018":
            self.balance_calls += 1
            self.balance_threads.append(threading.current_thread().name)
            self.timeouts.append(request.extensions.get("timeout"))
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


def _buy(c: KiwoomOrderClient, code: str = "111111", *, live: bool = False):
    return c.buy_limit(code, 1, 10000, ref_price=10000, live=live)


@pytest.fixture
def started():
    """테스트가 띄운 갱신 스레드를 끝에 반드시 멈춘다."""
    made: list[tuple[KiwoomOrderClient, Bank]] = []

    def start(c: KiwoomOrderClient, bank: Bank, **kw) -> KiwoomOrderClient:
        kw.setdefault("interval", 3600.0)
        kw.setdefault("max_age", 7.0)
        made.append((c, bank))
        c.start_holdings_refresher(**kw)
        return c

    yield start
    for c, bank in made:
        bank.release.set()
        c.stop_holdings_refresher(timeout=5)


# ------------------------------------------------------------------ 프레임 경로에 HTTP 없음


def test_refresh_runs_in_background_thread_with_short_timeout(started):
    bank = Bank()
    c = started(_client(bank), bank)
    _wait(lambda: bank.balance_calls >= 1)
    assert bank.balance_threads[0] == "kiwoom-holdings"
    assert c.holdings_refresher_running
    # 백그라운드 조회는 짧은 timeout 을 쓴다(주문 POST 타임아웃은 그대로).
    t = bank.timeouts[0]
    assert isinstance(t, dict) and t.get("read") == HOLDINGS_REFRESH_TIMEOUT_S


def test_guard_reads_snapshot_without_http_and_keeps_reasons(started):
    """프레임 경로(submit)는 kt00018 을 부르지 않는다. 차단·통과 결정과 사유는 동기 경로와 같다."""
    sync = _client(Bank())
    want_block = _buy(sync, "294570")
    want_pass = _buy(sync)

    bank = Bank()
    c = started(_client(bank), bank)
    _wait(lambda: c._bg_snapshot is not None)
    calls = bank.balance_calls
    got_block = _buy(c, "294570")
    got_pass = _buy(c)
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
    r = _buy(c)
    assert time.perf_counter() - t0 < 1.0
    assert r.blocked is False                    # 기동 때 스냅샷이 아직 신선하다


# ------------------------------------------------------------------ 묵음 한도·fail-closed


def test_default_max_age_covers_interval_plus_two_fetches():
    """기본 한도 = interval + 2×(sleep + 백그라운드 timeout) + 1초 — 정상 운행이 닿지 않는다."""
    bank = Bank()
    c = _client(bank)
    c.start_holdings_refresher(interval=3600)    # 스레드는 첫 조회 뒤 오래 잔다
    try:
        want = 3600 + 2 * (0.1 + HOLDINGS_REFRESH_TIMEOUT_S) + 1.0
        assert c.holdings_max_age == pytest.approx(want)
    finally:
        c.stop_holdings_refresher()
    c2 = _client(Bank())
    c2.start_holdings_refresher()
    try:
        assert c2.holdings_max_age == pytest.approx(
            HOLDINGS_REFRESH_INTERVAL_S + 2 * (0.1 + HOLDINGS_REFRESH_TIMEOUT_S) + 1.0)
        assert c2.holdings_max_age > 5.0         # 예전 5초 TTL 톱니 차단을 피한다
    finally:
        c2.stop_holdings_refresher()


def test_stale_snapshot_blocks_fail_closed(started):
    clock = Clock()
    bank = Bank()
    c = _client(bank, clock)
    c.holdings(force=True)                       # t=1000 스냅샷
    bank.block = True                            # 이후 갱신은 끝나지 않는다 → 스냅샷이 묵는다
    started(c, bank, max_age=7.0)
    _wait(lambda: bank.balance_calls >= 2)
    calls = bank.balance_calls

    clock.t = 1000.0 + 6.9                       # 한도 안
    assert _buy(c).blocked is False

    clock.t = 1000.0 + 7.0                       # 한도 도달 → 거부
    r = _buy(c, live=True)
    assert r.blocked is True
    assert r.blocked_reason.startswith(FAIL_PREFIX)
    assert "묵었다" in r.blocked_reason
    assert bank.order_posts == 0
    assert bank.balance_calls == calls           # 묵었어도 프레임 경로에서 다시 조회하지 않는다


def test_one_failed_refresh_keeps_last_good_snapshot(started):
    """조회 한 번 실패(429·타임아웃)는 한도 안의 성공 스냅샷을 지우지 않는다."""
    clock = Clock()
    bank = Bank()
    c = _client(bank, clock)
    c.holdings(force=True)
    bank.fail = True
    notes: list[str] = []
    started(c, bank, notice=notes.append)
    _wait(lambda: c._bg_error is not None)

    clock.t = 1000.0 + 3.0
    assert _buy(c).blocked is False              # 마지막 성공 스냅샷으로 판정
    assert _buy(c, "294570").blocked is True     # 보유 차단도 그대로

    clock.t = 1000.0 + 7.0                       # 성공 스냅샷이 한도를 넘었다
    r = _buy(c, live=True)
    assert r.blocked is True and r.blocked_reason.startswith(FAIL_PREFIX)
    assert "마지막 조회 오류" in r.blocked_reason
    assert bank.order_posts == 0


def test_no_snapshot_yet_blocks(started):
    bank = Bank()
    bank.block = True                            # 첫 갱신이 끝나지 않는다
    c = started(_client(bank), bank)
    _wait(lambda: bank.balance_calls >= 1)
    r = _buy(c)
    assert r.blocked is True and r.blocked_reason.startswith(FAIL_PREFIX)
    assert "아직 없다" in r.blocked_reason


def test_failed_refresh_without_good_snapshot_blocks_like_sync_failure(started):
    sync_bank = Bank()
    sync_bank.fail = True
    sync_reason = _buy(_client(sync_bank)).blocked_reason
    assert sync_reason.startswith(FAIL_PREFIX)

    bank = Bank()
    bank.fail = True
    c = started(_client(bank), bank)
    _wait(lambda: c._bg_error is not None)
    r = _buy(c, live=True)
    assert r.blocked is True and r.blocked_reason.startswith(FAIL_PREFIX)
    assert bank.order_posts == 0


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


# ------------------------------------------------------------------ 갱신 요청·주기·백오프·통지


def test_stale_read_requests_refresh_in_background(started):
    """스냅샷이 interval 보다 묵으면 가드가 갱신을 요청한다 — 조회는 갱신 스레드에서."""
    clock = Clock()
    bank = Bank()
    c = started(_client(bank, clock), bank, interval=10.0, max_age=100.0)
    _wait(lambda: c._bg_snapshot is not None)
    calls = bank.balance_calls
    clock.t += 10.0
    assert _buy(c).blocked is False              # 한도 안이라 통과, 요청만 남긴다
    _wait(lambda: bank.balance_calls == calls + 1)
    assert bank.balance_threads[-1] == "kiwoom-holdings"


def test_idle_window_polls_slowly(started):
    """신규 진입이 없는 구간엔 idle_interval 로 쉰다. 구간이 열리면 빠르게 돈다."""
    bank = Bank()
    on = {"v": False}
    c = started(_client(bank), bank, interval=0.02, idle_interval=3600.0,
                active=lambda: on["v"])
    _wait(lambda: bank.balance_calls >= 1)
    time.sleep(0.2)
    assert bank.balance_calls == 1               # 느린 구간 — 첫 조회 뒤 잔다
    on["v"] = True
    c.request_holdings_refresh()
    _wait(lambda: bank.balance_calls >= 5)       # 빠른 구간 — 0.02초마다


def test_backoff_schedule():
    assert [holdings_backoff_s(n, 2.0, 30.0) for n in (1, 2, 3, 4, 5, 6)] == [
        2.0, 4.0, 8.0, 16.0, 30.0, 30.0]


def test_consecutive_failures_notify_and_recovery_notifies(started):
    bank = Bank()
    bank.fail = True
    notes: list[str] = []
    c = started(_client(bank), bank, interval=0.01, max_backoff=0.01,
                fail_notice_after=3, notice=notes.append)
    _wait(lambda: any("연속 실패" in n for n in notes))
    assert sum("연속 실패" in n for n in notes) == 1   # 한 번만
    assert bank.balance_calls >= 3
    bank.fail = False
    _wait(lambda: any("복구" in n for n in notes))
    assert c._bg_error is None


def test_failures_back_off_instead_of_hammering(started):
    """실패 중엔 매수 신호가 깨워도 백오프를 지킨다."""
    bank = Bank()
    bank.fail = True
    c = started(_client(bank), bank, interval=0.01, max_backoff=3600.0, fail_notice_after=99)
    _wait(lambda: bank.balance_calls >= 3)       # 0.01·0.02 초 쉰 뒤 셋째, 이후 0.04·0.08 …
    time.sleep(0.3)
    for _ in range(20):
        c.request_holdings_refresh()
    time.sleep(0.1)
    assert bank.balance_calls <= 8               # 고정 주기(0.01초)였다면 수십 회


def test_thread_death_is_notified_and_guard_closes(started):
    class Boom(BaseException):
        pass

    def active():
        raise Boom("dead")

    clock = Clock()
    bank = Bank()
    notes: list[str] = []
    c = started(_client(bank, clock), bank, active=active, notice=notes.append)
    _wait(lambda: any("스레드 종료" in n for n in notes))
    assert c.holdings_refresher_running          # 죽어도 동기 경로로 돌아가지 않는다
    clock.t += 7.0
    assert _buy(c).blocked is True
    assert bank.balance_calls == 1


# ------------------------------------------------------------------ 멈춤


def test_stop_returns_to_sync_path(started):
    bank = Bank()
    c = started(_client(bank), bank)
    _wait(lambda: bank.balance_calls >= 1)
    c.stop_holdings_refresher(timeout=5)
    assert not c.holdings_refresher_running
    calls = bank.balance_calls
    c.holdings(force=True)
    assert bank.balance_calls == calls + 1


def test_late_fetch_after_stop_is_discarded(started):
    """멈춤 join 보다 오래 걸린 조회가 끝나도 멈춘 뒤의 상태를 덮지 않는다(세대 번호)."""
    bank = Bank()
    bank.block = True
    c = started(_client(bank), bank)
    _wait(lambda: bank.balance_calls >= 1)       # 조회가 걸려 있다
    thread = c._bg_thread
    c.stop_holdings_refresher(timeout=0.05)      # join 이 먼저 끝난다
    bank.release.set()
    thread.join(5)
    assert c._bg_snapshot is None and c._bg_error is None


def test_refresher_off_by_default_keeps_sync_guard():
    """갱신을 안 켜면 예전처럼 동기 조회(테스트·preopen_check 경로 불변)."""
    bank = Bank()
    c = _client(bank)
    assert not c.holdings_refresher_running
    r = _buy(c, "294570")
    assert r.blocked is True
    assert bank.balance_calls == 1
