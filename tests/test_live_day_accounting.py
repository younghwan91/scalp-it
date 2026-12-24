# ruff: noqa: DTZ001 — 테스트 datetime 은 KST naive(프로젝트 표준)
"""하루 중 상태가 끊기거나 겹칠 때도 감지기·회계·구독이 맞는지 본다.

전부 라이브 dry-run 에서 조용히 틀리던 경로다: 이탈로 찍힌 대장이 다시 알림을 낸 뒤, 두 대장이
같은 후속주를 부를 때, 크래시 재시작 뒤, 장 마감, 식어서 내린 종목이 다시 뜰 때.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
from datetime import date, timedelta
from pathlib import Path

from test_leader_stall import _det, _reasons, _tick
from test_leader_stall import BASE as STALL_BASE
from test_pair_risk_guard import BASE, FOL, _alert, _guard, _settle_loss, _settle_win

from scalp_it import cli_pair_detect as C
from scalp_it.realtime.pair_detector import LOST_FADE
from scalp_it.realtime.risk_guard import (
    BLOCK_DUPLICATE,
    KILL_CONSECUTIVE,
    PositionLogSink,
)

DAY = BASE.date()


# ------------------------------------------------------------ 대장 이탈 재무장


def test_leader_lost_before_the_alert_can_be_lost_again():
    d = _det()
    _tick(d, 0, 12_000)
    _tick(d, 1, 11_900)                       # 아침 하락 — 보유도 없는데 이탈로 찍힌다
    assert _reasons(d) == [LOST_FADE]
    _tick(d, 60, 12_900)                      # 다시 올라 알림이 나간다
    d._rearm_leader("LEADER", STALL_BASE + timedelta(seconds=60))
    _tick(d, 61, 12_800)
    assert _reasons(d) == [LOST_FADE], "새 알림의 포지션도 대장이탈을 받아야 한다"


def test_rearm_leaves_a_running_clock_alone():
    """이탈 전 대장에 두 번째 알림이 나가도 정체 시계를 되돌리지 않는다."""
    d = _det()
    _tick(d, 0, 12_900)
    before = d._leader_high["LEADER"]
    _tick(d, 5, 12_900)
    d._rearm_leader("LEADER", STALL_BASE + timedelta(seconds=5))
    assert d._leader_high["LEADER"] == before


# ------------------------------------------------------------ 후속주 중복


def test_same_follower_is_one_trade_not_two_losses():
    g = _guard(max_consecutive_losses=2)
    assert g.on_alert(_alert(0)).allowed
    dup = g.on_alert(_alert(1))
    assert not dup.allowed and dup.reason == BLOCK_DUPLICATE and not dup.killed
    g.on_tick(FOL, BASE + timedelta(seconds=2), 99.9)
    g.on_tick(FOL, BASE + timedelta(seconds=3), 99.5)
    assert g.consecutive_losses == 1 and not g.killed
    assert g.on_alert(_alert(10)).allowed, "청산된 뒤에는 다시 받는다"


# ------------------------------------------------------------ 재시작·마감


def _log(tmp_path) -> PositionLogSink:
    return PositionLogSink(tmp_path / "pos.log")


def test_restart_keeps_the_kill_and_the_realized_pnl(tmp_path):
    sink = _log(tmp_path)
    g = _guard(max_consecutive_losses=2)
    g.attach_sink(sink)
    _settle_win(g, 0)
    _settle_loss(g, 100)
    _settle_loss(g, 200)
    assert g.kill_reason == KILL_CONSECUTIVE

    again = _guard(max_consecutive_losses=2)
    assert again.restore_day(sink.read_day(DAY), DAY) == 3
    assert again.killed and again.kill_reason == KILL_CONSECUTIVE
    assert round(again.realized_krw) == round(g.realized_krw)
    assert (again.wins, again.losses) == (1, 2)
    assert not again.on_alert(_alert(300)).allowed


def test_restart_counts_a_partial_exit_once(tmp_path):
    sink = _log(tmp_path)
    kw = {"partial_exit_ratio": 0.5, "partial_exit_gain": 0.003}
    g = _guard(**kw)
    g.attach_sink(sink)
    g.on_alert(_alert(0, tp=101.0))
    for s, px in ((1, 99.9), (2, 100.4), (3, 101.0)):
        g.on_tick(FOL, BASE + timedelta(seconds=s), px)
    assert g.closed_positions[0].partial_done

    again = _guard(**kw)
    again.restore_day(sink.read_day(DAY), DAY)
    assert abs(again.realized_krw - g.realized_krw) < 0.1
    assert (again.wins, again.losses) == (g.wins, g.losses)


def test_restore_ignores_shadows_other_days_manual_stop_and_torn_lines(tmp_path):
    sink = _log(tmp_path)
    ts = f"{DAY} 09:30:00"
    rows = [
        {"ts": ts, "event": "close", "pnl_krw": -9e6, "shadow": True},
        {"ts": "2026-08-21 09:30:00", "event": "close", "pnl_krw": -9e6, "shadow": False},
        {"ts": ts, "event": "killswitch", "reason": "manual_stop"},
    ]
    sink.path.write_text("\n".join(json.dumps(r) for r in rows) + '\n{"ts": "' + ts, "utf-8")
    g = _guard(daily_loss_limit=50_000.0)
    assert g.restore_day(sink.read_day(DAY), DAY) == 0
    assert not g.killed and g.realized_krw == 0


def test_build_poslog_restores_before_it_attaches(tmp_path):
    today = date.today()  # noqa: DTZ011
    path = tmp_path / "pos.log"
    path.write_text("".join(json.dumps({"ts": f"{today} 09:1{i}:00", "event": "close",
                                        "shadow": False, "pnl_krw": -100.0}) + "\n"
                            for i in range(2)), "utf-8")
    g = _guard(max_consecutive_losses=2)
    C.build_poslog(argparse.Namespace(dry_run=False, position_log=str(path),
                                      fill_basis="through"), g)
    assert g.killed
    assert len(path.read_text("utf-8").splitlines()) == 2, "복원이 로그를 다시 쓰면 안 된다"


def test_session_close_settles_positions_before_their_exit_time(tmp_path):
    sink = _log(tmp_path)
    g = _guard()
    g.attach_sink(sink)
    g.on_alert(_alert(0))
    g.on_alert(_alert(0, follower="000003"))
    g.on_tick(FOL, BASE + timedelta(seconds=1), 99.9)
    g.close_session(BASE + timedelta(seconds=2))      # 청산시각(90초) 전
    assert g.open_positions == []
    got = {r["follower"]: (r["event"], r["exit_reason"]) for r in sink.read_day(DAY)}
    assert got == {FOL: ("close", "마감청산"), "000003": ("unfilled", "미체결")}


def test_entry_cutoff_blocks_immediately_after_a_late_restart():
    class Bus:
        def notice(self, _m): ...

    g = _guard()

    async def scenario():
        await asyncio.wait_for(
            C._watch_entry_cutoff(g, Bus(), argparse.Namespace(no_entry_after="0000")), 1.0)

    asyncio.run(scenario())
    assert g.size_multiplier == 0.0


def test_launcher_logs_the_real_exit_code():
    sh = Path(C.__file__).resolve().parents[2] / "scripts" / "pair_detect_daily.sh"
    text = sh.read_text("utf-8")
    start = text.index("  rc=$?")
    tail = text[start:text.index("\n  sleep 5", start)]
    out = subprocess.run(["bash", "-c", f"(exit 137)\n{tail}"],
                         capture_output=True, text=True, check=True).stdout
    assert "exit 137" in out


# ------------------------------------------------------------ 구독 장부


class _Det:
    def __init__(self, codes):
        self.codes = set(codes)


class _Col:
    def __init__(self, codes, *, stuck=()):
        self.subscribed_codes = list(codes)
        self._stuck = set(stuck)

    async def remove_codes(self, codes):
        gone = [c for c in codes if c in self.subscribed_codes and c not in self._stuck]
        self.subscribed_codes = [c for c in self.subscribed_codes if c not in gone]
        return gone


def test_an_evicted_code_is_wanted_again():
    det, col = _Det(["A", "B"]), _Col(["B", "C"])
    #  A = 감지기는 알지만 구독을 내린 종목, B = 둘 다 있음, C = 수집만 붙인 종목
    assert C._not_watched(["A", "B", "C", "A"], det, col) == ["A", "C"]


def test_release_keeps_codes_that_did_not_come_off():
    col = _Col(["A", "B"], stuck=["B"])
    registry = {"A": 1.0, "B": 1.0, "GONE": 1.0}
    asyncio.run(C._release_codes(col, ["A", "B", "GONE"], registry))
    assert registry == {"B": 1.0}, "못 내린 종목은 남아야 다음 바퀴에 다시 내린다"
