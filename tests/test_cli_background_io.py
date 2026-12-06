"""라이브 배선: 잔고 갱신 스레드를 켜고, 종료 때 웹훅 큐·갱신 스레드를 정리한다(A-07, #26).

네트워크 없음 — 계좌·잔고 조회와 갱신 시작은 monkeypatch 로 흉내 낸다.
"""

import pytest

from scalp_it.cli_pair_detect import (
    _stop_background,
    build_order_executor,
    build_parser,
    resolve_pairs,
)

FLAGS = ["--live-order"]


@pytest.fixture
def order_args(monkeypatch, tmp_path):
    monkeypatch.delenv("PAIR_DETECT_APP_KEY", raising=False)
    monkeypatch.setenv("KIWOOM_APP_KEY", "key")
    monkeypatch.setenv("KIWOOM_APP_SECRET", "secret")
    args = build_parser().parse_args(FLAGS)
    args.order_log = str(tmp_path / "orders.log")
    return args


def test_executor_startup_starts_holdings_refresher(order_args, monkeypatch):
    from scalp_it.adapters.kiwoom_order import KiwoomOrderClient

    started: list[bool] = []
    monkeypatch.setattr(KiwoomOrderClient, "account_number", lambda self: "1234567890")
    monkeypatch.setattr(KiwoomOrderClient, "refresh_blocklist_from_account", lambda self: set())
    monkeypatch.setattr(KiwoomOrderClient, "start_holdings_refresher",
                        lambda self, *a, **k: started.append(True))

    ex = build_order_executor(order_args, resolve_pairs(order_args))

    assert ex is not None
    assert started == [True]


def test_failed_startup_does_not_start_refresher(order_args, monkeypatch):
    """계좌 조회가 실패해 실행기를 끄면 갱신 스레드도 띄우지 않는다."""
    import httpx

    from scalp_it.adapters.kiwoom_order import KiwoomOrderClient

    started: list[bool] = []

    def boom(self):
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(KiwoomOrderClient, "account_number", boom)
    monkeypatch.setattr(KiwoomOrderClient, "start_holdings_refresher",
                        lambda self, *a, **k: started.append(True))

    assert build_order_executor(order_args, resolve_pairs(order_args)) is None
    assert started == []


class _Bus:
    def __init__(self, fail: bool = False):
        self.closed = 0
        self.fail = fail

    def close(self):
        self.closed += 1
        if self.fail:
            raise RuntimeError("close failed")


class _Client:
    def __init__(self):
        self.stopped = 0

    def stop_holdings_refresher(self, timeout: float = 5.0):
        self.stopped += 1


class _Executor:
    def __init__(self, client):
        self._client = client


def test_stop_background_closes_bus_and_stops_refresher():
    bus, client = _Bus(), _Client()
    _stop_background(bus, _Executor(client))
    assert bus.closed == 1 and client.stopped == 1


def test_stop_background_tolerates_missing_executor_and_failures(capsys):
    _stop_background(_Bus(fail=True), None)        # 예외를 삼키고 경고만
    assert "종료 정리 실패" in capsys.readouterr().err
    _stop_background(_Bus(), _Executor(object()))  # 갱신 기능 없는 클라이언트(테스트 대역)
