"""라이브 배선: 잔고 갱신 스레드를 켜고, 종료 때 웹훅 큐·갱신 스레드를 정리한다(A-07, #26).

네트워크 없음 — 계좌·잔고 조회와 갱신 시작은 monkeypatch 로 흉내 낸다.
"""

import pytest

from scalp_it.cli_pair_detect import (
    _entries_possible,
    _start_background,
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


def test_executor_startup_does_not_poll_before_bus_exists(order_args, monkeypatch):
    """실행기 생성(_main)은 갱신을 켜지 않는다 — 통지 경로(bus)가 생긴 run_* 에서 켠다."""
    from scalp_it.adapters.kiwoom_order import KiwoomOrderClient

    started: list[bool] = []
    monkeypatch.setattr(KiwoomOrderClient, "account_number", lambda self: "1234567890")
    monkeypatch.setattr(KiwoomOrderClient, "refresh_blocklist_from_account", lambda self: set())
    monkeypatch.setattr(KiwoomOrderClient, "start_holdings_refresher",
                        lambda self, *a, **k: started.append(True))

    ex = build_order_executor(order_args, resolve_pairs(order_args))

    assert ex is not None
    assert started == []


def test_start_background_passes_predicate_and_bus_notice(order_args):
    calls: list[dict] = []

    class _C:
        def start_holdings_refresher(self, **kw):
            calls.append(kw)

    bus = _Bus()
    _start_background(bus, _Executor(_C()), order_args, None)
    assert len(calls) == 1
    assert calls[0]["notice"] == bus.notice
    assert callable(calls[0]["active"])
    _start_background(bus, None, order_args, None)              # 실행기 없음 — 조용히 넘어간다
    _start_background(bus, _Executor(object()), order_args, None)
    assert len(calls) == 1


class _Guard:
    killed = False


@pytest.mark.parametrize(
    ("hhmm", "cutoff", "killed", "want"),
    [
        ("0850", "", False, False),      # 장 전 — 느리게
        ("0859", "", False, True),       # 개장 1분 전부터 빠르게
        ("1000", "", False, True),
        ("1000", "1300", False, True),
        ("1330", "1300", False, False),  # 진입 마감 뒤
        ("1000", "", True, False),       # 킬스위치 발동
    ],
)
def test_entries_possible_predicate(order_args, hhmm, cutoff, killed, want):
    from datetime import datetime

    order_args.no_entry_after = cutoff
    guard = _Guard()
    guard.killed = killed
    now = datetime(2026, 12, 7, int(hhmm[:2]), int(hhmm[2:]))  # noqa: DTZ001 — KST naive
    assert _entries_possible(order_args, guard, now=lambda: now)() is want


class _Bus:
    def __init__(self, fail: bool = False):
        self.closed = 0
        self.fail = fail
        self.notes: list[str] = []

    def notice(self, text: str) -> None:
        self.notes.append(text)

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
