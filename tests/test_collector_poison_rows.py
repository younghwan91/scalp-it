# ruff: noqa: DTZ001 — 테스트 datetime 은 KST naive(프로젝트 표준)
"""불량 행 격리 (#31, AUDIT A-09 나머지).

예전엔 insert 오류를 전부 DB 순단으로 봐서, 결정적 오류(제약 위반·스키마·스풀에서 되살린 이상한 행)가 섞인
배치가 flush 마다 실패·재연결·스풀을 영원히 반복했다. 이제 결정적 오류면 배치를 반씩 쪼개 범인 행만
``quarantine-<버퍼>.jsonl`` 로 빼고 나머지는 넣는다. 순단은 기존대로 보존·스풀·재연결.
sqlite 픽스처에 트리거로 진짜 제약 위반(sqlite3.IntegrityError)을 만든다 — 네트워크·DB 서버 없음.
"""

import json
import sqlite3
from datetime import date, datetime

import pytest

from scalp_it.realtime.collector import (
    KiwoomRealtimeCollector,
    SeqAssigner,
    _is_poison_error,
    parse_real_message,
)
from scalp_it.realtime.store import count_ticks, init_realtime_tables

TDAY = date(2026, 8, 24)
POISON_PRICE = 666


@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "rt.db")
    init_realtime_tables(c)
    # 가격 666 인 행은 제약 위반으로 거부 — RAISE(ABORT) 는 sqlite3.IntegrityError 로 올라온다.
    c.execute(
        "CREATE TRIGGER poison_tick BEFORE INSERT ON ticks "
        f"WHEN NEW.price = {POISON_PRICE} BEGIN SELECT RAISE(ABORT, 'poison row'); END"
    )
    c.commit()
    yield c
    c.close()


def _tick(sec: int, *, poison: bool = False) -> dict:
    price = f"+{POISON_PRICE}" if poison else "+274500"
    values = {"20": f"0900{sec:02d}", "10": price, "15": "-30", "13": "1000000",
              "228": "120.50", "27": "+274600", "28": "+274500"}
    msg = {"trnm": "REAL", "data": [{"type": "0B", "item": "005930", "values": values}]}
    ticks, _q, _v = parse_real_message(
        msg, TDAY, SeqAssigner(), received_at=datetime(2026, 8, 24, 9, 0, sec))
    return ticks[0]


def _collector(spool_dir, conn, logs=None):
    return KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY,
        log=(logs.append if logs is not None else (lambda m: None)), spool_dir=spool_dir,
    )


def _lines(path):
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]


class _DeadConn:
    def cursor(self):
        raise RuntimeError("server closed the connection unexpectedly")


class _FlakyConn:
    """진짜 sqlite 커넥션을 감싸고, ``fail_on`` 번째 cursor() 호출에서 순단 예외를 낸다."""

    def __init__(self, real, fail_on: int, exc: Exception):
        self.real = real
        self.calls = 0
        self.fail_on = fail_on
        self.exc = exc
        self.rollbacks = 0

    def cursor(self):
        self.calls += 1
        if self.calls == self.fail_on:
            raise self.exc
        return self.real.cursor()

    def commit(self):
        self.real.commit()

    def rollback(self):
        self.rollbacks += 1
        self.real.rollback()


# ── 분류 ────────────────────────────────────────────────────────────────────────


class _PgErr(Exception):
    def __init__(self, pgcode):
        super().__init__(pgcode)
        self.pgcode = pgcode


@pytest.mark.parametrize(("pgcode", "poison"), [
    ("22P02", True),    # invalid_text_representation
    ("23505", True),    # unique_violation
    ("23502", True),    # not_null_violation
    ("42703", True),    # undefined_column (스키마 드리프트)
    ("08006", False),   # connection_failure
    ("57P01", False),   # admin_shutdown (DB 재시작)
    ("53300", False),   # too_many_connections
    ("40001", False),   # serialization_failure
])
def test_classifies_by_sqlstate_class(pgcode, poison):
    assert _is_poison_error(_PgErr(pgcode)) is poison


def test_classifies_sqlite_and_row_shape_errors():
    assert _is_poison_error(sqlite3.IntegrityError("x"))
    assert _is_poison_error(sqlite3.DataError("x"))
    assert _is_poison_error(sqlite3.ProgrammingError("Incorrect number of bindings"))
    assert _is_poison_error(KeyError("seq"))
    assert _is_poison_error(ValueError("invalid literal for int()"))
    assert not _is_poison_error(sqlite3.ProgrammingError("Cannot operate on a closed database."))
    assert not _is_poison_error(sqlite3.OperationalError("database is locked"))
    assert not _is_poison_error(RuntimeError("server closed the connection unexpectedly"))


def test_classifies_psycopg2_classes():
    psycopg2 = pytest.importorskip("psycopg2")
    assert _is_poison_error(psycopg2.IntegrityError("dup"))
    assert _is_poison_error(psycopg2.DataError("bad"))
    assert _is_poison_error(psycopg2.ProgrammingError("no column"))
    assert not _is_poison_error(psycopg2.OperationalError("server closed the connection"))
    assert not _is_poison_error(psycopg2.InterfaceError("connection already closed"))


# ── 격리 ────────────────────────────────────────────────────────────────────────


def test_one_poison_row_is_quarantined_rest_inserted(conn, tmp_path):
    spool_dir = tmp_path / "spool"
    logs: list[str] = []
    c = _collector(spool_dir, conn, logs)
    rows = [_tick(s, poison=(s == 5)) for s in range(8)]
    c._tick_buf.extend(rows)

    c._flush()

    assert count_ticks(conn) == 7
    assert c.ticks_stored == 7
    assert c._tick_buf == []
    assert c._conn is conn, "결정적 오류에 재연결하면 안 된다"
    assert not (spool_dir / "ticks.jsonl").exists()
    q = _lines(spool_dir / "quarantine-ticks.jsonl")
    assert len(q) == 1
    assert q[0]["row"]["price"] == POISON_PRICE
    assert q[0]["row"]["ts"] == str(rows[5]["ts"])
    assert "poison row" in q[0]["error"]
    assert any("1건 격리" in m for m in logs)

    c._tick_buf.append(_tick(9))      # 다음 flush 는 평소대로
    c._flush()
    assert count_ticks(conn) == 8


def test_poison_in_spooled_backlog_clears_spool_after_isolation(conn, tmp_path):
    """순단 동안 스풀된 배치에 불량 행이 섞여도 DB 가 돌아오면 한 번에 정리된다(#19 불변식 유지)."""
    spool_dir = tmp_path / "spool"
    c = _collector(spool_dir, _DeadConn())
    c._dsn = None
    c._tick_buf.extend([_tick(s, poison=(s in (0, 6))) for s in range(8)])
    c._flush()
    assert len(_lines(spool_dir / "ticks.jsonl")) == 8

    c._conn = conn
    c._flush()
    assert count_ticks(conn) == 6
    assert c._tick_buf == []
    assert not (spool_dir / "ticks.jsonl").exists()
    assert c._spooled["_tick_buf"] == 0
    assert len(_lines(spool_dir / "quarantine-ticks.jsonl")) == 2


def test_bad_row_restored_from_spool_is_quarantined(conn, tmp_path):
    """스풀에서 되살린 행에 키가 빠져 있으면(KeyError) 그 행만 격리한다."""
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    good = [json.loads(json.dumps(_tick(s), default=str)) for s in (1, 2)]
    bad = dict(good[0])
    del bad["seq"]
    bad["ts"] = "2026-08-24 09:00:03"
    (spool_dir / "ticks.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in (good[0], bad, good[1])))

    c = _collector(spool_dir, conn)
    assert len(c._tick_buf) == 3
    c._flush()

    assert count_ticks(conn) == 2
    assert c._tick_buf == []
    assert not (spool_dir / "ticks.jsonl").exists()
    q = _lines(spool_dir / "quarantine-ticks.jsonl")
    assert len(q) == 1 and "seq" not in q[0]["row"] and q[0]["error"].startswith("KeyError")


def test_quarantine_file_is_appended_not_overwritten(conn, tmp_path):
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    earlier = json.dumps({"at": "2026-08-21T09:00:00", "error": "old", "row": {"code": "000000"}})
    (spool_dir / "quarantine-ticks.jsonl").write_text(earlier + "\n")

    c = _collector(spool_dir, conn)
    c._tick_buf.extend([_tick(1), _tick(2, poison=True)])
    c._flush()
    c._tick_buf.extend([_tick(3, poison=True), _tick(4)])
    c._flush()

    q = _lines(spool_dir / "quarantine-ticks.jsonl")
    assert len(q) == 3
    assert q[0]["error"] == "old"
    assert [r["row"]["ts"] for r in q[1:]] == ["2026-08-24 09:00:02", "2026-08-24 09:00:03"]
    assert count_ticks(conn) == 2


def test_quarantine_without_spool_dir_logs_rows(conn):
    """스풀 폴더가 없으면 격리 파일 대신 행 원문을 로그에 남긴다 — 버리지 않는다."""
    logs: list[str] = []
    c = _collector(None, conn, logs)
    c._tick_buf.extend([_tick(1), _tick(2, poison=True)])
    c._flush()
    assert count_ticks(conn) == 1
    assert c._tick_buf == []
    dumped = [m for m in logs if m.startswith("[격리 _tick_buf]")]
    assert len(dumped) == 1 and f'"price": {POISON_PRICE}' in dumped[0]


def test_transient_error_during_bisection_keeps_the_rest_in_order(conn, tmp_path):
    """쪼개는 도중 순단이 나면 거기서 멈추고, 남은 행은 순서대로 버퍼·스풀에 남겨 재시도한다.

    cursor() 호출 순서: 1 전체(실패) · 2 [0:4](실패) · 3 [0:2](실패) · 4 [0:1](성공) · 5 [1:2](격리) ·
    6 [2:4] ← 여기서 순단.
    """
    spool_dir = tmp_path / "spool"
    lost = sqlite3.OperationalError("server closed the connection")
    flaky = _FlakyConn(conn, fail_on=6, exc=lost)
    c = _collector(spool_dir, flaky)
    c._dsn = None
    rows = [_tick(s, poison=(s == 1)) for s in range(8)]
    c._tick_buf.extend(rows)

    c._flush()

    assert count_ticks(conn) == 1
    assert c.ticks_stored == 1
    assert [r["ts"] for r in c._tick_buf] == [r["ts"] for r in rows[2:]]
    assert [r["ts"] for r in _lines(spool_dir / "ticks.jsonl")] == [str(r["ts"]) for r in rows[2:]]
    assert len(_lines(spool_dir / "quarantine-ticks.jsonl")) == 1
    assert flaky.rollbacks >= 1

    c._conn = conn                     # 복구 — 남은 6행이 들어가고 스풀은 지워진다
    c._flush()
    assert count_ticks(conn) == 7
    assert c._tick_buf == []
    assert not (spool_dir / "ticks.jsonl").exists()


# ── 순단은 기존 동작 그대로 ─────────────────────────────────────────────────────


@pytest.mark.parametrize("exc", [
    RuntimeError("server closed the connection unexpectedly"),
    sqlite3.OperationalError("database is locked"),
])
def test_transient_error_keeps_batch_spools_and_reconnects(conn, tmp_path, monkeypatch, exc):
    """순단: 배치 보존 + 스풀 + 재연결(--dsn 없이 KR_QUANT_DB 로). 격리 파일은 생기지 않는다."""
    spool_dir = tmp_path / "spool"
    monkeypatch.setenv("KR_QUANT_DB", str(tmp_path / "rt.db"))   # conn 픽스처와 같은 DB
    flaky = _FlakyConn(conn, fail_on=1, exc=exc)
    c = _collector(spool_dir, flaky)
    rows = [_tick(s) for s in range(3)]
    c._tick_buf.extend(rows)

    c._flush()

    assert len(c._tick_buf) == 3
    assert len(_lines(spool_dir / "ticks.jsonl")) == 3
    assert not (spool_dir / "quarantine-ticks.jsonl").exists()
    assert c._conn is not flaky, "env DSN 으로 재연결해야 한다"

    c._flush()
    assert count_ticks(conn) == 3
    assert not (spool_dir / "ticks.jsonl").exists()
