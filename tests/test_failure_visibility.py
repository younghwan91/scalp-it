"""실패가 조용히 하루를 날리지 않는지 — 기동, 수집 채움, 상태 점검. 네트워크·운영 DB 없음."""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from scalp_it import cli_pair_detect as C
from scalp_it import cli_tick_health as H
from scalp_it.regular_session import minute_bars_gap

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ 짝이 없어도 수집은 한다

def test_live_without_pairs_still_collects_but_never_orders(cron_args, monkeypatch, capsys):
    """10-28·11-10: 기준가가 비자 감지기가 2,300여 번 떴다 죽고 틱이 0건이었다."""
    monkeypatch.setattr(C, "resolve_pairs", lambda _a: [])
    monkeypatch.setattr(C, "build_universe_inputs", lambda _a: {})
    monkeypatch.setattr(C, "build_order_executor", lambda *_a, **_k: pytest.fail("주문 실행기를 만들었다"))
    seen = {}
    monkeypatch.setattr(C, "run_live", lambda _a, det, _g, ex: seen.update(codes=det.codes, ex=ex) or 0)
    assert C._main(cron_args) == 0
    assert not seen["codes"] and seen["ex"] is None
    assert "수집 전용" in capsys.readouterr().err


def test_replay_without_pairs_still_stops(cron_args, monkeypatch):
    monkeypatch.setattr(C, "resolve_pairs", lambda _a: [])
    monkeypatch.setattr(C, "build_universe_inputs", lambda _a: {})
    cron_args.live = False
    with pytest.raises(SystemExit, match="감시할 쌍이 없다"):
        C._main(cron_args)


# ------------------------------------------------------------------ 수집 채움

def _fill_once(conn) -> tuple[list[str], list[str]]:
    added: list[str] = []
    msgs: list[str] = []

    class Collector:
        code_capacity = 10
        subscribed_codes: list[str] = []

        async def add_codes(self, codes):
            added.extend(codes)
            return list(codes), []

    args = argparse.Namespace(collect_fill_interval=60, collect_reserve=0, collect_fill_pool=300,
                              collect_fill_ttl=600.0, collect_pin="069500", collect_pin_file="")
    detector = argparse.Namespace(codes=set())
    bus = argparse.Namespace(notice=msgs.append)

    async def cycle():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(C._watch_collect_fill(Collector(), detector, bus, args, conn), 0.2)

    asyncio.run(cycle())
    return added, msgs


def test_fill_ignores_todays_empty_daily_rows():
    """장 전에 거래대금 0 짜리 오늘 행이 들어온 8일 동안 채움이 통째로 꺼졌다."""
    today = date.today()
    conn = sqlite3.connect(":memory:")
    conn.execute("create table daily_bars (code text, date text, trade_value real)")
    conn.executemany("insert into daily_bars values (?,?,?)", [
        ("000001", str(today - timedelta(days=1)), 9e9), ("000001", str(today), 0)])
    added, _ = _fill_once(conn)
    assert added == ["069500", "000001"]


@pytest.mark.parametrize("ddl", ["create table daily_bars (code text, date text, trade_value real)",
                                 "create table other (x int)"])
def test_fill_keeps_the_pins_when_the_pool_is_unavailable(ddl):
    conn = sqlite3.connect(":memory:")
    conn.execute(ddl)
    added, msgs = _fill_once(conn)
    assert added == ["069500"]
    assert any(m.startswith("[경고]") for m in msgs)


# ------------------------------------------------------------------ 점검이 실제로 잡는가

@pytest.mark.parametrize(("bars", "gap"), [
    (["2026-10-26 15:30:00", "2026-10-27 15:30:00"], None),
    (["2026-10-26 15:30:00"], "분봉이 없다"),
    (["2026-10-27 11:02:00"], "11:02 에서 끊겼다"),
    ([], "분봉이 없다"),
])
def test_preopen_sees_missing_minute_bars(bars, gap):
    conn = sqlite3.connect(":memory:")
    conn.execute("create table daily_bars (code text, date text)")
    conn.executemany("insert into daily_bars values ('A', ?)", [("2026-10-26",), ("2026-10-27",)])
    conn.execute("create table minute_bars (code text, ts text)")
    conn.executemany("insert into minute_bars values ('A', ?)", [(b,) for b in bars])
    got = minute_bars_gap(conn, "2026-10-28")
    assert got is None if gap is None else gap in got
    assert "minute_bars_gap(con, date.today())" in (ROOT / "scripts/preopen_check.sh").read_text("utf-8")


@pytest.mark.parametrize(("n_codes", "status"), [(62, "OK"), (44, "WARN"), (33, "WARN")])
def test_tick_health_warns_when_one_app_key_is_gone(n_codes, status):
    now = datetime(2026, 12, 11, 10, 0)
    tick = H.TickStats(**{**_zeros(H.TickStats), "n_rows": 1000, "n_codes": n_codes})
    quote = H.QuoteStats(**{**_zeros(H.QuoteStats), "n_rows": 1000, "n_codes": n_codes})
    expected = H.build_parser().parse_args([]).expected
    got = H.judge_collection(tick, quote, expected=expected, minutes=20, market=H.is_market_hours(now))
    assert got.status is H.Status[status]


def _zeros(cls) -> dict:
    return dict.fromkeys(cls.__dataclass_fields__, 0)


def test_collect_health_cron_rechecks_the_days_it_may_have_missed():
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("collect_health", ROOT / "scripts/collect_health.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.with_recent(["2026-11-10"], "2026-11-10") == [
        "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09", "2026-11-10"]
    assert m.with_recent(["2026-11-02"], "2026-11-10") == ["2026-11-02"]
    assert m.with_recent([], "2026-11-10") == []


# ------------------------------------------------------------------ 묵은 문턱

@pytest.mark.parametrize(("day", "stale"), [("2026-11-19", False), ("2026-11-18", True)])
def test_tiger_shadow_marks_a_stale_threshold(tmp_path, monkeypatch, capsys, day, stale):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.executescript("create table stocks (code text); create table daily_bars (code text, date text);"
                       "create table minute_bars (code text, ts text);"
                       "insert into daily_bars values ('A','2026-11-19');"
                       "insert into minute_bars values ('A','2026-11-19 15:30:00');")
    conn.commit()
    pq, log = tmp_path / "q.json", tmp_path / "shadow.jsonl"
    pq.write_text(json.dumps({"day": day, "q99_dstr30": 1.5}))
    args = argparse.Namespace(tiger_shadow=True, tiger_prevq=str(pq), tiger_shadow_log=str(log), dsn=str(db))
    shadow, _ = C._build_tiger_shadow(args, date(2026, 11, 20))
    assert shadow is not None
    assert ("문턱이 2026-11-18 것이다" in capsys.readouterr().err) is stale
