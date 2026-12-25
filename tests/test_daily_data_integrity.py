"""매일 도는 배치가 빠진 데이터를 정상으로 적거나 다른 날과 섞지 않는지 본다."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import httpx
import pytest

from scalp_it import cli_theme
from scalp_it.adapters.kiwoom import KiwoomError
from scalp_it.cli_pair_detect import _mark_seen
from scalp_it.journal import build_entries
from scalp_it.theme.store import count_groups, count_members
from scalp_it.universe import fetch_new_disclosures

ROOT = Path(__file__).resolve().parents[1]


def _script(name: str):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location(f"{name}_t", ROOT / "scripts" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(ROOT / "scripts"))


# ------------------------------------------------------------ 돌발 재료 공시


def test_a_lower_number_band_filed_later_is_still_new(tmp_path):
    db = tmp_path / "dart.db"
    conn = sqlite3.connect(db)
    conn.execute("create table disclosures (rcept_no text, rcept_dt text, code text, material_type text)")

    def file(no, code):
        conn.execute("insert into disclosures values (?, '20261224', ?, '공급계약')", (no, code))
        conn.commit()

    file("20261224900010", "000001")
    seen = {r for r, _c, _m in fetch_new_disclosures(str(db), day="2026-12-24")}
    file("20261224800050", "000002")
    file("20261224000200", "000003")
    rows = fetch_new_disclosures(str(db), day="2026-12-24", seen=seen)
    assert [c for _r, c, _m in rows] == ["000003", "000002"]

    _mark_seen(seen, rows, defer=["000002"])           # 상한에 걸려 미룬 종목은 다시 나와야 한다
    assert [c for _r, c, _m in fetch_new_disclosures(str(db), day="2026-12-24", seen=seen)] == ["000002"]
    conn.close()


# ------------------------------------------------------------ 수집 건강


class _Pg:
    """`%s` 를 쓰는 커넥션 대역 — minute_bars 존재 여부만 답한다."""

    def __init__(self, traded: bool):
        self._traded = traded

    def cursor(self):
        return self

    def execute(self, sql, params):
        assert "minute_bars" in sql and params == ("2026-10-28", "2026-10-29")

    def fetchone(self):
        return (1,) if self._traded else None


@pytest.mark.parametrize("traded", [True, False])
def test_a_day_without_ticks_is_a_holiday_only_if_the_market_was_shut(monkeypatch, traded):
    import pandas as pd

    m = _script("collect_health")
    monkeypatch.setattr(pd, "read_sql", lambda *_a, **_k: pd.DataFrame(
        [{"m": 0, "c": 0, "n": 0, "t": None}]))
    info = m.coverage(_Pg(traded), "2026-10-28")
    assert (info is None) is (not traded)
    if traded:
        assert info["cover"] == 0.0 < m.THRESHOLD


# ------------------------------------------------------------ 필터배제 반사실


def test_dated_notices_keep_their_own_day(tmp_path):
    """다음 날 첫 통지가 전날 마지막보다 늦어도 이틀이 한 세션으로 붙지 않는다."""
    m = _script("filter_counterfactual")

    def notice(hms, fol):
        return f"[{hms}] 짝꿍 필터배제(depth_short)  A(000001)  →  B({fol})  진입 1,000"

    old = notice("09:00:00", "000009")                 # day 가 없던 시절의 줄
    a, b = notice("09:10:00", "000002"), notice("09:40:00", "000003")
    alerts = tmp_path / "alerts.log"
    alerts.write_text("\n".join([
        json.dumps({"notice": old}, ensure_ascii=False),
        json.dumps({"notice": a, "day": "2026-11-18"}, ensure_ascii=False),
        json.dumps({"notice": b, "day": "2026-11-19"}, ensure_ascii=False),
    ]) + '\n{"notice": "깨진 필터배제', encoding="utf-8")
    detect = tmp_path / "detect.log"
    detect.write_text("\n".join([old, a, b]), encoding="utf-8")

    signals, keys = m.load_dated(str(alerts), "2026-11-18", "2026-11-30")
    assert [(s.day, s.follower) for s in signals] == [("2026-11-18", "000002"), ("2026-11-19", "000003")]
    assert [[p[3] for p in sess] for sess in m.load_sessions(str(detect), keys)] == [["000009"]]


# ------------------------------------------------------------ 테마 스냅샷


class _Kiwoom:
    def __init__(self, n, errors):
        self._n, self._errors, self.calls = n, errors, []

    def theme_groups(self, *, stex_tp):
        return [{"theme_code": f"{i:03d}", "theme_name": f"T{i}", "stk_num": 1} for i in range(self._n)]

    def theme_members(self, code, *, stex_tp):
        self.calls.append(code)
        left = self._errors.get(code, [])
        if left:
            raise left.pop(0)
        return [{"theme_code": code, "code": "000001", "name": "가"}]


def _run_theme(monkeypatch, tmp_path, kiwoom) -> tuple[int, sqlite3.Connection]:
    monkeypatch.setenv("KIWOOM_APP_KEY", "k")
    monkeypatch.setenv("KIWOOM_APP_SECRET", "s")
    monkeypatch.setattr(cli_theme, "KiwoomClient", lambda *_a, **_k: kiwoom)
    db = str(tmp_path / "theme.db")
    rc = cli_theme.main(["--dsn", db, "--date", "20261224", "--sleep", "0"])
    return rc, sqlite3.connect(db)


def test_theme_snapshot_survives_a_transport_error_and_retries(monkeypatch, tmp_path):
    k = _Kiwoom(5, {"002": [httpx.ReadTimeout("t")]})
    rc, conn = _run_theme(monkeypatch, tmp_path, k)
    assert rc == 0 and count_members(conn) == 5
    assert k.calls.count("002") == 2


def test_a_badly_truncated_theme_snapshot_is_not_saved(monkeypatch, tmp_path):
    bad = {f"{i:03d}": [KiwoomError("x")] * 2 for i in range(3)}
    rc, conn = _run_theme(monkeypatch, tmp_path, _Kiwoom(5, bad))
    assert rc == 1
    assert conn.execute("select count(*) from sqlite_master where name = 'theme_groups'").fetchone()[0] == 0


def test_one_missing_theme_is_saved_but_fails_the_job(monkeypatch, tmp_path):
    rc, conn = _run_theme(monkeypatch, tmp_path, _Kiwoom(40, {"007": [KiwoomError("x")] * 2}))
    assert rc == 1 and count_groups(conn) == 40 and count_members(conn) == 39


# ------------------------------------------------------------ 일지·요약


def test_journal_reports_the_accounting_fill_not_the_shadow():
    key = {"alert_ts": "2026-12-24 09:30:00", "follower": "000002"}
    closes = [{**key, "event": "unfilled", "exit_reason": "미체결", "shadow": False},
              {**key, "event": "close", "exit_reason": "익절", "pnl_krw": 300_000.0, "shadow": True}]
    entry = build_entries([{"ts": key["alert_ts"], "follower": "000002"}], closes)[0]
    assert entry.exit_reason == "미체결" and entry.pnl_krw is None


def test_daily_summary_skips_a_torn_line_and_reads_the_notional(tmp_path, monkeypatch, capsys):
    m = _script("pair_daily_summary")
    log = tmp_path / "pos.log"
    row = {"ts": "2026-12-24 09:31:00", "event": "close", "status": "closed", "fill_basis": "through",
           "entry": 1000, "exit_price": 1000, "pnl": 0.0, "pnl_krw": 0.0, "notional": 1e7}
    log.write_text('{"ts": "2026-12-23 09\n' + json.dumps(row) + "\n", encoding="utf-8")
    monkeypatch.setattr(m, "POS_LOG", log)
    monkeypatch.setattr(m, "TXT_LOG", tmp_path / "s.log")
    monkeypatch.setattr(m, "JSONL", tmp_path / "s.jsonl")
    monkeypatch.setattr(sys, "argv", ["x", "2026-12-24"])
    assert m.main() == 0
    got = json.loads((tmp_path / "s.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert got["by_basis"]["through"]["net"]["net64"]["total_krw"] == -64_000.0
    assert "깨진 로그 1줄" in capsys.readouterr().err
