"""라이브 배선 — 부품이 맞아도 **잇는 줄**이 틀리면 하루를 잃는다.

여기 있는 테스트는 `run_live`·가드 게이트·장중 감시 루프·유니버스 조립을 실제로 실행한다. 전에는 이
경로가 전부 대역이거나 소스 문자열 검사라, 틱을 버리거나(`ticks[:0]`) 저장을 끄거나 킬 뒤에 주문을
내는 한 줄 변경 18개가 스위트를 그대로 통과했다(2026-12-24 변이 점검). 네트워크 없음.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import test_universe
from test_pair_risk_guard import _alert, _guard, _settle_loss
from test_realtime_collector import _FakeWS, _tick_values

from scalp_it import cli_pair_detect as C
from scalp_it.realtime.collector import KiwoomRealtimeCollector
from scalp_it.realtime.order_executor import OrderExecutor
from scalp_it.realtime.pair_detector import Pair, PairDetector
from scalp_it.realtime.risk_guard import LEADER_LOST


@pytest.fixture(autouse=True)
def _keys(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)               # 로그 기본 경로(data/…)가 레포에 쓰이지 않게
    for name in ("PAIR_DETECT_APP_KEY", "KIWOOM_APP_KEY_2", "KIWOOM_APP_SECRET_2"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KIWOOM_APP_KEY", "key")
    monkeypatch.setenv("KIWOOM_APP_SECRET", "secret")


def _fake_kiwoom(monkeypatch, **methods):
    cls = type("FakeKiwoom", (), {"__init__": lambda self, *_a: None, "token": "tok", **methods})
    monkeypatch.setattr("scalp_it.adapters.kiwoom.KiwoomClient", cls)


def _bus() -> SimpleNamespace:
    msgs: list[str] = []
    return SimpleNamespace(notice=msgs.append, emit=MagicMock(), msgs=msgs)


# ------------------------------------------------------------------ run_live

def test_run_live_takes_a_frame_to_the_db_the_detector_and_the_executor(monkeypatch, tmp_path, cron_args):
    _fake_kiwoom(monkeypatch)
    db = tmp_path / "rt.db"
    monkeypatch.setenv("KR_QUANT_DB", str(db))          # 라이브처럼 --dsn 없이 환경변수로 붙는다
    frame = json.dumps({"trnm": "REAL", "data": [
        {"type": "0B", "item": "005930", "values": _tick_values()}]})
    ok = [json.dumps({"trnm": t, "return_code": 0}) for t in ("LOGIN", "REG")]

    class LateWS(_FakeWS):
        async def _gen(self):
            await asyncio.sleep(0.05)         # 첫 프레임은 접속 직후에 오지 않는다 — 일찍 끝내면 놓친다
            async for f in super()._gen():
                yield f

    async def connect(self):
        return LateWS(ok, [frame], self)

    monkeypatch.setattr(KiwoomRealtimeCollector, "_connect", connect)
    for name in ("program_interval", "leader_scan_interval", "collect_fill_interval", "breaking_interval"):
        setattr(cron_args, name, 0)
    cron_args.duration, cron_args.no_entry_after, cron_args.no_discord = None, "", True
    cron_args.etf_shadow = cron_args.rl_shadow = cron_args.spool_dir = ""
    cron_args.tiger_shadow = False

    detector = PairDetector([Pair("005930", "000660")], C.build_config(cron_args))
    seen: list[str] = []
    on_tick = detector.on_tick
    monkeypatch.setattr(detector, "on_tick", lambda c, *a, **k: seen.append(c) or on_tick(c, *a, **k))
    guard = MagicMock(wraps=C.build_guard(cron_args))
    executor = MagicMock(spec=OrderExecutor)

    assert C.run_live(cron_args, detector, guard, executor) == 0

    with sqlite3.connect(db) as conn:
        assert conn.execute("select code, price from ticks").fetchall() == [("005930", 274500)]
    assert seen == ["005930"]
    assert executor.on_tick.call_args.args[0] == "005930"
    guard.close_session.assert_called_once()
    executor.flush.assert_called_once()


# ------------------------------------------------------------------ 가드 → 주문 게이트

def test_only_allowed_alerts_reach_the_executor():
    bus, executor = _bus(), MagicMock(spec=OrderExecutor)
    guard = _guard(max_positions=1)
    assert C._emit_guarded(_alert(0), bus, guard, None, executor)
    executor.on_signal.assert_called_once()

    assert not C._emit_guarded(_alert(1, follower="000003"), bus, guard, None, executor)
    executor.on_signal.assert_called_once()              # 그대로 한 번
    assert bus.emit.call_count == 1


def test_a_kill_cancels_resting_buys_and_sends_nothing():
    bus, executor = _bus(), MagicMock(spec=OrderExecutor)
    guard = _guard(max_consecutive_losses=1)
    _settle_loss(guard, 0)
    assert not C._emit_guarded(_alert(10), bus, guard, None, executor)
    executor.on_kill.assert_called_once()
    executor.on_signal.assert_not_called()
    assert bus.msgs


def test_leader_state_reaches_both_the_guard_and_the_executor():
    event = ("000001", _alert(0).ts, LEADER_LOST)
    detector = SimpleNamespace(drain_leader_events=lambda: [event])
    guard, executor = MagicMock(), MagicMock(spec=OrderExecutor)
    C._drain_leader_events(detector, guard, executor)
    guard.on_leader_state.assert_called_once_with(*event)
    executor.on_leader_state.assert_called_once_with(*event)


# ------------------------------------------------------------------ 장중 감시 루프

class _Collector:
    code_capacity = 50

    def __init__(self, *codes: str) -> None:
        self.subscribed_codes = list(codes)
        self.removed: list[str] = []

    async def add_codes(self, codes):
        self.subscribed_codes.extend(codes)
        return list(codes), []

    async def remove_codes(self, codes):
        self.removed.extend(codes)
        self.subscribed_codes = [c for c in self.subscribed_codes if c not in codes]
        return list(codes)


def _run_until(coro_fn, done, *, timeout: float = 5.0) -> None:
    """감시 루프를 ``done()`` 이 참이 될 때까지만 돌린다(고정 sleep 에 기대지 않는다)."""
    async def main():
        task = asyncio.create_task(coro_fn())
        try:
            async with asyncio.timeout(timeout):
                while not done():
                    assert not task.done(), "감시 루프가 끝나 버렸다"
                    await asyncio.sleep(0.005)
        finally:
            task.cancel()

    asyncio.run(main())


def test_program_selling_blocks_entries_and_recovery_reopens_them(monkeypatch, cron_args):
    flows = iter([-900, -900, 100])
    _fake_kiwoom(monkeypatch, fetch_program_rows=lambda _s, **_k: [
        {"cntr_tm": "093000", "all_netprps_qty": str(next(flows, 100))}])
    monkeypatch.setattr(C, "_PROGRAM_FLOW_MIN_INTERVAL_S", 0)
    cron_args.program_interval = 0.001
    guard = MagicMock()
    _run_until(lambda: C._watch_program_flow(guard, _bus(), cron_args),
               lambda: guard.set_program_dumping.call_count >= 2)
    assert [c.args[0] for c in guard.set_program_dumping.call_args_list] == [True, False]


def _detector(cron_args, code: str) -> PairDetector:
    return PairDetector([], C.build_config(cron_args), universe=[code], sectors={code: "S"},
                        prev_close={code: 1000.0})


def test_leader_scan_admits_new_codes_and_drops_only_cold_ones(monkeypatch, cron_args, tmp_path):
    """장전 유니버스(000010)와 보유 종목(000002)은 식어도 내리지 않는다."""
    def rows(*codes):
        return [{"stk_cd": c, "stk_nm": c, "cur_prc": "1250", "flu_rt": "25.0"} for c in codes]

    scans = iter([rows("000010", "000002", "000003")])
    _fake_kiwoom(monkeypatch, fetch_rank_rows=lambda _s, **_k: next(scans, rows("000004")))
    monkeypatch.setattr(C, "_LEADER_SCAN_MIN_INTERVAL_S", 0)
    cron_args.dsn = str(tmp_path / "empty.db")
    cron_args.leader_scan_interval, cron_args.leader_scan_ttl = 0.01, 0.0
    cron_args.leader_scan_window = "0000-2359"
    guard = _guard()
    guard.on_alert(_alert(0, follower="000002"))
    collector, detector = _Collector("000010"), _detector(cron_args, "000010")
    executor = MagicMock(spec=OrderExecutor)
    allowed: list[str] = []
    monkeypatch.setattr(C, "_allow_orders", lambda ex, codes: allowed.extend(codes) if ex is executor else None)

    _run_until(lambda: C._watch_leader_scan(collector, detector, _bus(), cron_args, guard, executor),
               lambda: "000004" in allowed)
    assert collector.removed == ["000003"]
    assert {"000002", "000003", "000004"} <= set(allowed)
    assert {"000002", "000003", "000004"} <= set(detector.codes)


def test_breaking_disclosure_is_subscribed_watched_and_orderable(monkeypatch, cron_args, tmp_path):
    db = tmp_path / "dart.db"
    conn = sqlite3.connect(db)
    conn.execute("create table disclosures (rcept_no text, rcept_dt text, code text, material_type text)")
    today = date.today().strftime("%Y%m%d")

    def file(no, code):
        conn.execute("insert into disclosures values (?,?,?,'공급계약')", (no, today, code))
        conn.commit()

    file("1", "000005")                       # 기동 전 공시 — 장전 유니버스가 이미 봤다
    monkeypatch.setattr(C, "_BREAKING_MIN_INTERVAL_S", 0)
    cron_args.dart_db, cron_args.dsn = str(db), str(tmp_path / "empty.db")
    cron_args.breaking_interval = 0.02
    collector, detector = _Collector("000010"), _detector(cron_args, "000010")
    executor, allowed = MagicMock(spec=OrderExecutor), []
    monkeypatch.setattr(C, "_allow_orders", lambda ex, codes: allowed.extend(codes) if ex is executor else None)

    async def watch():
        task = asyncio.create_task(C._watch_breaking_materials(
            collector, detector, _bus(), cron_args, executor))
        await asyncio.sleep(0)                # 기동 시점 스냅숏을 뜬 뒤에
        file("2", "000006")
        await task

    _run_until(watch, lambda: bool(allowed))
    conn.close()
    assert allowed == ["000006"]
    assert "000006" in collector.subscribed_codes and "000006" in detector.codes


@pytest.mark.parametrize("watcher", ["leader_scan", "breaking"])
def test_a_slow_db_does_not_stall_the_loop_and_metadata_comes_before_the_subscription(
        monkeypatch, cron_args, tmp_path, watcher):
    """편입 메타 조회가 루프에서 돌면 그동안 틱·PING·청산이 멈춘다. 구독 뒤에 돌면 첫 틱들이 버려진다."""
    events: list[str] = []

    def slow_connect(_dsn):
        events.append("db")
        time.sleep(0.5)
        raise OSError("db down")

    class Collector(_Collector):
        async def add_codes(self, codes):
            events.append("reg")
            return await super().add_codes(codes)

    monkeypatch.setattr("scalp_it.intraday.store.connect", slow_connect)
    _fake_kiwoom(monkeypatch, fetch_rank_rows=lambda _s, **_k: [
        {"stk_cd": "000006", "stk_nm": "x", "cur_prc": "1250", "flu_rt": "25.0"}])
    monkeypatch.setattr(C, "_LEADER_SCAN_MIN_INTERVAL_S", 0)
    monkeypatch.setattr(C, "_BREAKING_MIN_INTERVAL_S", 0)
    cron_args.leader_scan_interval = cron_args.breaking_interval = 0.01
    cron_args.leader_scan_window = "0000-2359"
    filed = iter([[]])                        # 기동 시점엔 공시 없음, 그 뒤 000006 접수
    monkeypatch.setattr("scalp_it.universe.fetch_new_disclosures",
                        lambda *_a, **_k: next(filed, [("2", "000006", "공급계약")]))
    collector, detector = Collector("000010"), _detector(cron_args, "000010")
    watch = {"leader_scan": C._watch_leader_scan, "breaking": C._watch_breaking_materials}[watcher]
    gaps: list[float] = []

    async def with_heartbeat():
        async def beat():
            last = time.monotonic()
            while True:
                await asyncio.sleep(0.005)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        task = asyncio.create_task(beat())
        try:
            await watch(collector, detector, _bus(), cron_args)
        finally:
            task.cancel()

    _run_until(with_heartbeat, lambda: "000006" in detector.codes)
    assert max(gaps) < 0.4
    # 첫 구독 전에 끝난 조회: 대장스캔은 섹터 + 메타, 돌발재료는 메타
    assert events[:events.index("reg")] == ["db"] * (2 if watcher == "leader_scan" else 1)


# ------------------------------------------------------------------ 유니버스 조립

@pytest.mark.parametrize(("halt_below_jo", "multiplier"), [(5.0, 0.0), (0.00001, 1.0)])
def test_universe_inputs_carry_sectors_todays_base_and_the_market_halt(
        monkeypatch, tmp_path, cron_args, halt_below_jo, multiplier):
    yesterday = date.today() - timedelta(days=1)
    monkeypatch.setattr(test_universe, "ASOF", yesterday)
    mem = test_universe._make_db()
    for back in (1, 0):
        day = str(yesterday - timedelta(days=back))
        for code, close in mem.execute("select code, close from daily_bars where date = ?", (day,)).fetchall():
            test_universe._add_minute_close(mem, code, day, close)
    with sqlite3.connect(tmp_path / "u.db") as disk:
        mem.backup(disk)
    # psycopg2 는 date 를, sqlite 는 문자열을 준다 — 라이브와 같은 형으로 맞춘다
    monkeypatch.setattr("scalp_it.market_regime.previous_session", lambda *_a: yesterday)
    cron_args.dsn = str(tmp_path / "u.db")
    cron_args.dart_db = str(tmp_path / "none.db")
    cron_args.halt_below_jo, cron_args.scout_gate_jo = halt_below_jo, 0.0
    cron_args.size_multiplier = 1.0

    out = C.build_universe_inputs(cron_args)

    assert out["sectors"]["111111"] == out["sectors"]["222222"] == "전기/전자"
    assert set(out["universe"]) >= {"111111", "222222"}
    want = mem.execute("select close from daily_bars where code='111111' and date=?",
                       (str(yesterday),)).fetchone()[0]
    assert out["prev_close"]["111111"] == want
    assert cron_args.size_multiplier == multiplier
