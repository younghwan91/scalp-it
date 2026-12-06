"""소켓 직결 ``on_frame`` 예외 범위(감사 A-08, 이슈 #30).

예전에는 프레임 전체를 try 하나로 감싸, 종목 X 틱에서 감지기가 터지면 같은 프레임 뒤쪽
종목 Y(보유 포지션) 틱이 가드·실행기에 닿지 못했다 — 손절·대장이탈 판정이 다음 프레임까지
밀린다. 예외는 문자열만 찍혀 traceback 도 없었다. 여기서는 ``on_frame`` 이 틱·호가마다 부르는
``_process_tick``·``_process_quote`` 와 기록기 ``FrameErrorLog`` 를 직접 검사한다.
"""

from datetime import datetime

from scalp_it.cli_pair_detect import FrameErrorLog, _process_quote, _process_tick

TS = datetime(2026, 12, 7, 9, 30, 0)  # noqa: DTZ001 — KST naive, 프로젝트 표준


class _Calls:
    def __init__(self) -> None:
        self.log: list[tuple] = []


class _FakeGuard:
    def __init__(self, calls: _Calls) -> None:
        self.calls = calls

    def on_tick(self, code, ts, px):
        self.calls.log.append(("guard", code, px))


class _FakeExecutor:
    def __init__(self, calls: _Calls) -> None:
        self.calls = calls

    def on_tick(self, code, ts, px):
        self.calls.log.append(("executor", code, px))

    def on_signal(self, alert):
        self.calls.log.append(("signal", alert))


class _FakeBus:
    def __init__(self, calls: _Calls) -> None:
        self.calls = calls

    def emit(self, alert):
        self.calls.log.append(("emit", alert))

    def notice(self, line):
        self.calls.log.append(("notice", line))


class _FakeDetector:
    """``raise_on`` 종목에서 ``on_tick`` 이 터진다. 그 외에는 ``alerts`` 를 돌려준다."""

    def __init__(self, calls: _Calls, raise_on=(), alerts=(), quote_raise_on=()) -> None:
        self.calls = calls
        self.raise_on = set(raise_on)
        self.quote_raise_on = set(quote_raise_on)
        self.alerts = list(alerts)

    def on_tick(self, code, ts, price, *, bid1=None, volume=None, side=None):
        self.calls.log.append(("detector", code, price))
        if code in self.raise_on:
            raise RuntimeError(f"boom {code}")
        return list(self.alerts)

    def on_quote(self, code, ts, bid1=None, *, bids=None, asks=None):
        self.calls.log.append(("quote", code, bid1))
        if code in self.quote_raise_on:
            raise ValueError(f"bad quote {code}")

    def drain_leader_events(self):
        self.calls.log.append(("drain_leader",))
        return []

    def drain_filtered(self):
        self.calls.log.append(("drain_filtered",))
        return []

    def drain_price_anomalies(self):
        self.calls.log.append(("drain_anomaly",))
        return []


def _tick(code, price=1000.0):
    return {"code": code, "ts": TS, "price": price, "best_bid": price - 1,
            "volume": 10, "side": 1}


def _run_frame(ticks, *, detector, guard, executor, bus, errors):
    """``on_frame`` 의 틱 루프와 같다."""
    for t in ticks:
        _process_tick(t, detector=detector, guard=guard, executor=executor, bus=bus,
                      poslog=None, errors=errors)


def test_detector_exception_on_x_does_not_skip_y_in_same_frame(capsys):
    calls = _Calls()
    detector = _FakeDetector(calls, raise_on={"000001"})
    errors = FrameErrorLog()
    _run_frame([_tick("000001", 1000.0), _tick("000002", 2000.0)],
               detector=detector, guard=_FakeGuard(calls), executor=_FakeExecutor(calls),
               bus=_FakeBus(calls), errors=errors)

    # Y(000002) 는 가드 → 실행기 → 감지기 순서로 그대로 처리된다.
    y = [c for c in calls.log if len(c) > 1 and c[1] == "000002"]
    assert y == [("guard", "000002", 2000.0), ("executor", "000002", 2000.0),
                 ("detector", "000002", 2000.0)]
    # X 의 감지기 예외 뒤에도 X 틱의 배출 세 개는 돈다(틱마다 한 번씩, 총 두 번).
    assert [c for c in calls.log if c[0] == "drain_leader"] == [("drain_leader",)] * 2
    assert [c for c in calls.log if c[0] == "drain_filtered"] == [("drain_filtered",)] * 2
    assert [c for c in calls.log if c[0] == "drain_anomaly"] == [("drain_anomaly",)] * 2

    err = capsys.readouterr().err
    assert err.count("Traceback (most recent call last)") == 1
    assert "감지기 예외(000001) RuntimeError: boom 000001" in err
    assert "000002" not in err
    assert errors.counts == {("감지기", "000001", "RuntimeError"): 1}


def test_guard_exception_still_reaches_executor_and_detector(capsys):
    calls = _Calls()

    class _BadGuard(_FakeGuard):
        def on_tick(self, code, ts, px):
            raise KeyError("guard")

    errors = FrameErrorLog()
    _run_frame([_tick("000001")], detector=_FakeDetector(calls), guard=_BadGuard(calls),
               executor=_FakeExecutor(calls), bus=_FakeBus(calls), errors=errors)
    kinds = [c[0] for c in calls.log]
    assert kinds[:2] == ["executor", "detector"]
    assert errors.counts == {("가드", "000001", "KeyError"): 1}
    assert capsys.readouterr().err.count("Traceback") == 1


def test_repeated_identical_errors_are_rate_limited(capsys):
    calls = _Calls()
    detector = _FakeDetector(calls, raise_on={"000001"})
    errors = FrameErrorLog(limit=3)
    for _ in range(12):
        _run_frame([_tick("000001")], detector=detector, guard=None, executor=None,
                   bus=_FakeBus(calls), errors=errors)
    err = capsys.readouterr().err
    assert err.count("Traceback (most recent call last)") == 3
    assert err.count("누적 10회") == 1
    assert "누적 11회" not in err and "누적 12회" not in err
    assert errors.counts[("감지기", "000001", "RuntimeError")] == 12

    # 다른 종목은 별도 키 — 자기 traceback 을 받는다.
    detector.raise_on.add("000002")
    _run_frame([_tick("000002")], detector=detector, guard=None, executor=None,
               bus=_FakeBus(calls), errors=errors)
    assert capsys.readouterr().err.count("Traceback (most recent call last)") == 1


def test_rate_limit_summary_at_powers_of_ten(capsys):
    errors = FrameErrorLog(limit=1)
    exc = RuntimeError("x")
    for _ in range(1000):
        errors.record("감지기", "000001", exc)
    err = capsys.readouterr().err
    assert err.count("RuntimeError: x\n") == 1  # 첫 1회만 예외 본문(한도 1)
    assert "누적 10회" in err and "누적 100회" in err and "누적 1000회" in err
    assert "누적 2회" not in err and "누적 20회" not in err


def test_no_exception_path_order_and_output_unchanged(capsys):
    calls = _Calls()
    alert = object()
    detector = _FakeDetector(calls, alerts=[alert])
    errors = FrameErrorLog()
    _run_frame([_tick("000001", 1000.0), {"code": "000002", "ts": TS, "price": None}],
               detector=detector, guard=None, executor=_FakeExecutor(calls),
               bus=_FakeBus(calls), errors=errors)
    assert calls.log == [
        ("executor", "000001", 1000.0),
        ("detector", "000001", 1000.0),
        ("emit", alert),
        ("signal", alert),
        ("drain_leader",),
        ("drain_filtered",),
        ("drain_anomaly",),
    ]  # 가격 없는 틱은 예전처럼 건너뛴다
    assert capsys.readouterr().err == ""
    assert errors.counts == {}


def test_malformed_tick_is_recorded_not_raised(capsys):
    calls = _Calls()
    errors = FrameErrorLog()
    _run_frame([{"code": "000001", "ts": TS, "price": "abc"}, _tick("000002")],
               detector=_FakeDetector(calls), guard=_FakeGuard(calls), executor=None,
               bus=_FakeBus(calls), errors=errors)
    assert ("guard", "000002", 1000.0) in calls.log
    assert errors.counts == {("틱해석", "000001", "ValueError"): 1}
    assert "Traceback" in capsys.readouterr().err


def test_quote_exception_does_not_skip_next_quote(capsys):
    calls = _Calls()
    detector = _FakeDetector(calls, quote_raise_on={"000001"})
    errors = FrameErrorLog()

    def levels(q):
        return [q["bid1"]], [q["bid1"] + 1]

    for code in ("000001", "000002"):
        _process_quote({"code": code, "ts": TS, "bid1": 100.0}, detector=detector,
                       quote_levels=levels, errors=errors)
    assert calls.log == [("quote", "000001", 100.0), ("quote", "000002", 100.0)]
    assert errors.counts == {("호가", "000001", "ValueError"): 1}
    assert capsys.readouterr().err.count("Traceback (most recent call last)") == 1
