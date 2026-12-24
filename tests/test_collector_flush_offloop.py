"""수집기 flush 를 이벤트 루프 밖으로 (#25, audit P10).

예전엔 1.5초마다 루프 안에서 insert 를 동기로 불러, DB 가 느린 만큼(체크포인트·순단 직전) 프레임
수신과 PING 응답이 멈췄다. 이제 버퍼 스냅숏은 루프 스레드에서 뜨고, insert·스풀·재연결은 전용 DB
스레드 하나에서, 결과 반영(버퍼 앞 지우기·통계)은 다시 루프 스레드에서 한다.

가짜 insert 는 ``threading.Event`` 로 막아 둔다 — 막혀 있는 동안 루프가 도는지, 그사이 붙은 행이
유실·중복·순서 뒤바뀜 없이 남는지, 실패하면 스풀이 "아직 안 들어간 행 전부, 중복 없이"인지 본다.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading

import pytest

import scalp_it.realtime.store as store_mod
from scalp_it.realtime.collector import KiwoomRealtimeCollector

_WAIT_S = 5.0


class _FakeConn:
    """sqlite 가 아닌 커넥션 — DB 스레드로 내보내는 경로를 탄다."""

    def rollback(self):
        pass

    def close(self):
        pass


class _FakeStore:
    """insert_* 대역. gate 가 있으면 열릴 때까지 막힌다. 동시에 몇 개가 돌았는지 센다."""

    def __init__(self):
        self.rows: dict[str, list[dict]] = {"ticks": [], "quotes": [], "vi": [], "qevents": []}
        self.gate: threading.Event | None = None
        self.entered = threading.Event()
        self.fail = False
        self.threads: set[str] = set()
        self._lock = threading.Lock()
        self._active = 0
        self.max_active = 0

    def make(self, name):
        def insert(conn, rows):
            rows = list(rows)
            with self._lock:
                self._active += 1
                self.max_active = max(self.max_active, self._active)
            try:
                self.threads.add(threading.current_thread().name)
                self.entered.set()
                if self.gate is not None:
                    assert self.gate.wait(_WAIT_S), "gate 가 열리지 않았다"
                if self.fail:
                    raise RuntimeError("server closed the connection unexpectedly")
                if any(r.get("bad") for r in rows):
                    raise sqlite3.IntegrityError("bad row")
                self.rows[name].extend(rows)
                return len(rows)
            finally:
                with self._lock:
                    self._active -= 1
        return insert


@pytest.fixture()
def fake(monkeypatch):
    f = _FakeStore()
    monkeypatch.setattr(store_mod, "insert_ticks", f.make("ticks"))
    monkeypatch.setattr(store_mod, "insert_quotes", f.make("quotes"))
    monkeypatch.setattr(store_mod, "insert_vi_events", f.make("vi"))
    monkeypatch.setattr(store_mod, "insert_quote_events", f.make("qevents"))
    monkeypatch.delenv("KR_QUANT_DB", raising=False)   # 재연결은 실패한다(커넥션은 그대로)
    return f


def _rows(lo, hi):
    return [{"code": "005930", "ts": f"2026-08-24 09:00:{i:02d}", "seq": 0, "n": i}
            for i in range(lo, hi)]


def _collector(spool_dir=None, logs=None):
    c = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=_FakeConn(), store=True, quote_events=False,
        log=(logs.append if logs is not None else (lambda m: None)), spool_dir=spool_dir,
    )
    assert c._offload_db is True
    return c


async def _wait(event: threading.Event) -> None:
    for _ in range(int(_WAIT_S / 0.01)):
        if event.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("DB 스레드가 insert 에 들어가지 않았다")


class _PingWS:
    def __init__(self):
        self.sent: list[str] = []

    async def send(self, data):
        self.sent.append(data)


def test_slow_insert_does_not_block_loop_and_keeps_rows_appended_meanwhile(fake):
    fake.gate = threading.Event()
    c = _collector()
    c._tick_buf.extend(_rows(0, 3))
    ws = _PingWS()
    ping = json.dumps({"trnm": "PING"})

    async def main():
        flush = asyncio.create_task(c._flush_async())
        await _wait(fake.entered)
        # insert 가 막혀 있는 동안 루프는 돈다 — 다른 태스크가 째깍거리고 PING 에 답한다.
        ticks = 0
        for _ in range(5):
            await asyncio.sleep(0.01)
            ticks += 1
        c._handle_raw(ws, ping)
        for _ in range(3):
            await asyncio.sleep(0)
        assert ticks == 5
        assert ws.sent == [ping], "insert 가 막힌 동안 PING 응답이 나가지 않았다"
        c._tick_buf.extend(_rows(3, 5))      # 그사이 수신된 행(루프 스레드에서 append)
        assert not flush.done()
        fake.gate.set()
        await asyncio.wait_for(flush, _WAIT_S)
        assert fake.rows["ticks"] == _rows(0, 3)
        assert c._tick_buf == _rows(3, 5), "flush 중 붙은 행이 사라지거나 순서가 바뀌었다"
        assert c.ticks_stored == 3
        await c._flush_async()
        c._shutdown_db_pool()

    asyncio.run(main())
    assert fake.rows["ticks"] == _rows(0, 5)   # 전부, 한 번씩, 받은 순서대로
    assert c._tick_buf == []
    assert c.ticks_stored == 5
    assert fake.threads and all(t.startswith("collector-db") for t in fake.threads)
    assert threading.current_thread().name not in fake.threads


def test_failed_flush_keeps_rows_and_spool_mirrors_exactly_the_uninserted(fake, tmp_path):
    spool = tmp_path / "spool"
    fake.fail = True
    fake.gate = threading.Event()
    c = _collector(spool_dir=spool)
    c._tick_buf.extend(_rows(0, 3))
    path = spool / "ticks.jsonl"

    def lines():
        return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]

    async def main():
        flush = asyncio.create_task(c._flush_async())
        await _wait(fake.entered)
        c._tick_buf.extend(_rows(3, 5))      # 실패할 flush 가 도는 동안 붙은 행
        fake.gate.set()
        await asyncio.wait_for(flush, _WAIT_S)
        assert c._tick_buf == _rows(0, 5), "실패한 배치를 잃었거나 새 행과 순서가 섞였다"
        assert lines() == _rows(0, 3)        # 스풀 = 그 flush 가 본 행, 중복 없음
        assert c._spooled["_tick_buf"] == 3
        assert c.ticks_stored == 0

        await c._flush_async()               # 또 실패 — 새 꼬리만 덧붙는다
        assert lines() == _rows(0, 5)
        assert c._spooled["_tick_buf"] == 5
        await c._flush_async()               # 새 행 없이 또 실패 — 아무것도 덧붙지 않는다
        assert lines() == _rows(0, 5)

        fake.fail = False
        c._tick_buf.extend(_rows(5, 6))
        await c._flush_async()
        c._shutdown_db_pool()

    asyncio.run(main())
    assert fake.rows["ticks"] == _rows(0, 6)
    assert c._tick_buf == []
    assert c.ticks_stored == 6
    assert not path.exists()
    assert c._spooled["_tick_buf"] == 0


def test_only_one_flush_in_flight_and_no_row_inserted_twice(fake):
    fake.gate = threading.Event()
    c = _collector()
    c._tick_buf.extend(_rows(0, 3))

    async def main():
        first = asyncio.create_task(c._flush_async())
        await _wait(fake.entered)
        c._tick_buf.extend(_rows(3, 5))
        second = asyncio.create_task(c._flush_async())   # 앞 flush 가 끝나기를 기다려야 한다
        for _ in range(5):
            await asyncio.sleep(0.01)
        assert not second.done()
        with pytest.raises(RuntimeError, match="진행 중"):
            c._flush()                       # 동기 flush 도 같은 커넥션을 겹쳐 쓰지 못한다
        fake.gate.set()
        await asyncio.wait_for(asyncio.gather(first, second), _WAIT_S)
        c._shutdown_db_pool()

    asyncio.run(main())
    assert fake.max_active == 1, "insert 두 개가 동시에 돌았다 — 커넥션 공유"
    assert fake.rows["ticks"] == _rows(0, 5)
    assert c._tick_buf == [] and c.ticks_stored == 5


def test_shutdown_waits_for_inflight_flush_then_drains_everything(fake):
    fake.gate = threading.Event()
    c = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=_FakeConn(), store=True, quote_events=False,
        flush_interval=0.2, log=lambda m: None,
    )

    async def _hang():
        await asyncio.Event().wait()         # 소켓은 안 붙는다 — 종료 때 취소된다

    c._connect = _hang
    c._tick_buf.extend(_rows(0, 3))

    async def main():
        run = asyncio.create_task(c.run())
        await _wait(fake.entered)            # 주기 flush 가 insert 에서 막혀 있다
        c._tick_buf.extend(_rows(3, 5))
        asyncio.get_running_loop().call_later(0.1, fake.gate.set)
        c.stop()                             # flusher 는 I/O 도중에 취소된다
        await asyncio.wait_for(run, _WAIT_S)

    asyncio.run(main())
    assert fake.rows["ticks"] == _rows(0, 5)  # 취소된 flush 결과도 반영, 남은 것도 마저
    assert c._tick_buf == [] and c.ticks_stored == 5
    assert c._flush_pending is None
    assert c._db_pool is None


def test_quote_events_cap_and_counters_after_offloaded_flush(fake, monkeypatch):
    """틱 insert 가 실패하면 quote_events 는 넣지 않고 상한까지만 든다(예전과 같다)."""
    monkeypatch.setattr(KiwoomRealtimeCollector, "_QEVENT_BUF_CAP", 2)
    c = _collector()
    c._quote_events_on = True
    c._tick_buf.extend(_rows(0, 1))
    c._qevent_buf.extend(_rows(0, 5))
    fake.fail = True

    async def main():
        await c._flush_async()
        assert c._qevent_buf == _rows(3, 5)   # 최신만 남긴다
        assert fake.rows["qevents"] == []
        fake.fail = False
        await c._flush_async()
        c._shutdown_db_pool()

    asyncio.run(main())
    assert fake.rows["qevents"] == _rows(3, 5)
    assert c.quote_events_stored == 2 and c._qevent_buf == []
    assert c.ticks_stored == 1


def test_poison_row_isolated_off_loop_keeps_rows_appended_meanwhile(fake, tmp_path):
    """불량 행 격리(#31)도 DB 스레드에서 돌고, 그사이 붙은 행은 버퍼 뒤에 그대로 남는다."""
    fake.gate = threading.Event()
    c = _collector(spool_dir=tmp_path / "spool")
    bad = {**_rows(1, 2)[0], "bad": True}
    c._tick_buf.extend([_rows(0, 1)[0], bad, _rows(2, 3)[0]])

    async def main():
        flush = asyncio.create_task(c._flush_async())
        await _wait(fake.entered)
        c._tick_buf.extend(_rows(3, 5))
        fake.gate.set()
        await asyncio.wait_for(flush, _WAIT_S)
        assert c._tick_buf == _rows(3, 5)
        assert c.ticks_stored == 2
        await c._flush_async()
        c._shutdown_db_pool()

    asyncio.run(main())
    assert fake.rows["ticks"] == [_rows(0, 1)[0], _rows(2, 3)[0], *_rows(3, 5)]
    assert c._tick_buf == [] and c.ticks_stored == 4
    q = tmp_path / "spool" / "quarantine-ticks.jsonl"
    assert [json.loads(ln)["row"] for ln in q.read_text().splitlines()] == [bad]
    assert not (tmp_path / "spool" / "ticks.jsonl").exists()


def test_sqlite_connection_stays_on_the_loop_thread(tmp_path):
    """sqlite 커넥션은 만든 스레드 밖에서 못 쓴다 — 처음 받은 게 sqlite 면 예전처럼 루프에서 쓴다."""
    conn = sqlite3.connect(tmp_path / "rt.db")
    try:
        c = KiwoomRealtimeCollector("tok", ["005930"], conn=conn, log=lambda m: None)
        assert c._offload_db is False
    finally:
        conn.close()


# ── flush 를 DB 스레드로 뺀 뒤의 환경변수 DSN 재연결 (#25) ──────────────────────
# 재연결(_reconnect_db)도 flush 와 같은 DB 스레드에서 돈다. --dsn 없이 KR_QUANT_DB 로 붙는 크론
# 경로에서, 죽은 커넥션 → 재연결 → 다음 flush 가 그 새 커넥션으로 성공해야 한다. 새 커넥션이
# sqlite 여도 만든 스레드(=DB 스레드)에서만 쓰이므로 check_same_thread 에 걸리지 않는다.


def test_offloaded_flush_reconnects_via_env_dsn_in_db_thread(tmp_path, monkeypatch):
    from datetime import date

    from scalp_it.realtime.store import count_ticks, init_realtime_tables

    db = tmp_path / "rt.db"
    setup = sqlite3.connect(db)
    init_realtime_tables(setup)
    setup.close()

    class _DeadConn:
        def cursor(self):
            raise RuntimeError("server closed the connection unexpectedly")

        def rollback(self):
            pass

    monkeypatch.setenv("KR_QUANT_DB", str(db))
    logs: list[str] = []
    c = KiwoomRealtimeCollector("tok", ["005930"], conn=_DeadConn(),
                                trade_date=date(2026, 8, 24), log=logs.append,
                                quote_events=False)
    assert c._offload_db is True
    frame = {"trnm": "REAL", "data": [{"type": "0B", "item": "005930",
                                       "values": {"20": "090001", "10": "+1000", "15": "+3"}}]}
    c._handle_raw(None, json.dumps(frame))
    assert len(c._tick_buf) == 1

    async def main():
        await c._flush_async()          # 죽은 커넥션 → 실패 → KR_QUANT_DB 로 재연결(DB 스레드)
        assert len(c._tick_buf) == 1 and c.ticks_stored == 0
        await c._flush_async()          # 재연결된 커넥션으로 성공(같은 DB 스레드)
        c._shutdown_db_pool()

    asyncio.run(main())
    assert c.ticks_stored == 1 and c._tick_buf == []
    assert not any("재연결 실패" in m or "재연결 불가" in m for m in logs)
    check = sqlite3.connect(db)
    try:
        assert count_ticks(check) == 1
    finally:
        check.close()


# ── 리뷰 후속(#43): statement_timeout · 지연 경보 · 종료 상한 · 버퍼별 예외 · 옛 커넥션 닫기 ──────


class _PgConn:
    """psycopg2 커넥션처럼 보이는 가짜(is_postgres 는 클래스 모듈 이름으로 판정한다)."""

    def __init__(self):
        self.executed: list[str] = []
        self.commits = 0
        self.closed = False

    def cursor(self):
        conn = self

        class _Cur:
            def execute(self, sql, params=None):
                conn.executed.append(sql)

            def close(self):
                pass

        return _Cur()

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def close(self):
        self.closed = True


_PgConn.__module__ = "psycopg2.extensions"


def test_statement_timeout_is_set_on_collector_connections_and_reconnects(monkeypatch):
    import scalp_it.realtime.collector as collector_mod

    first = _PgConn()
    c = KiwoomRealtimeCollector("tok", ["005930"], conn=first, dsn="postgresql://u@h/x",
                                quote_events=False, log=lambda m: None)
    c._flush()                                   # 첫 flush 가 처음 커넥션에 시한을 건다
    want = f"SET statement_timeout = {collector_mod.DB_STATEMENT_TIMEOUT_MS}"
    assert first.executed == [want] and first.commits == 1
    c._flush()
    assert first.executed == [want], "같은 커넥션에 매번 다시 걸 필요는 없다"

    made: list[_PgConn] = []
    monkeypatch.setattr(store_mod, "connect", lambda dsn=None: made.append(_PgConn()) or made[-1])
    assert c._reconnect_db() is True
    assert made[0].executed == [want], "재연결한 커넥션에도 바로 건다"
    assert first.closed is False, "호출부가 넘긴 커넥션은 호출부가 닫는다(cli_tick 이 끝에 집계한다)"
    assert c._reconnect_db() is True
    assert made[0].closed is True, "재연결로 만든 옛 커넥션은 닫는다"
    c._shutdown_db_pool()
    assert made[1].closed is True and c._conn is None


def test_hung_flush_warns_once_and_shutdown_spools_everything(fake, tmp_path, monkeypatch):
    """DB 가 걸려 insert 가 안 돌아온다 — 경보를 한 번 찍고, 종료는 상한 안에 끝나며 버퍼 전부가 스풀에 남는다."""
    import scalp_it.realtime.collector as collector_mod

    monkeypatch.setattr(collector_mod, "FINAL_FLUSH_TIMEOUT_S", 0.3)
    fake.gate = threading.Event()
    logs: list[str] = []
    spool = tmp_path / "spool"
    c = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=_FakeConn(), store=True, quote_events=False,
        flush_interval=0.2, log=logs.append, spool_dir=spool,
    )

    async def _hang():
        await asyncio.Event().wait()

    c._connect = _hang
    c._tick_buf.extend(_rows(0, 3))

    async def main():
        run = asyncio.create_task(c.run())
        await _wait(fake.entered)
        c._tick_buf.extend(_rows(3, 5))
        for _ in range(300):                     # 주기 0.2초 × 3 을 넘기면 경보
            if any("초째 안 끝남" in m for m in logs):
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.5)                 # 더 기다려도 경보는 한 번뿐
        c.stop()
        await asyncio.wait_for(run, _WAIT_S)     # 종료가 걸린 DB 를 기다리며 멈추지 않는다

    try:
        asyncio.run(main())
        assert sum("초째 안 끝남" in m for m in logs) == 1, logs
        assert any("비상" in m or "스풀에 남긴다" in m for m in logs), logs
        path = spool / "ticks.jsonl"
        assert [json.loads(ln) for ln in path.read_text().splitlines()] == _rows(0, 5)
    finally:
        fake.gate.set()                          # 걸린 DB 스레드를 풀어 테스트가 끝나게 한다
        if c._db_pool is not None:
            c._db_pool.shutdown(wait=True)
    # 늦게 성공한 insert 가 비상 스풀을 지우지 않는다(펜스) — 다음 프로세스가 멱등하게 다시 넣는다.
    assert [json.loads(ln) for ln in (spool / "ticks.jsonl").read_text().splitlines()] == _rows(0, 5)


def test_unexpected_exception_in_one_buffer_does_not_discard_the_others(fake, tmp_path):
    logs: list[str] = []
    c = _collector(spool_dir=tmp_path / "spool", logs=logs)
    c._tick_buf.extend(_rows(0, 2))
    c._quote_buf.extend(_rows(10, 12))
    real_clear = c._clear_spool

    def _broken_clear(buf_attr):
        if buf_attr == "_quote_buf":
            raise RuntimeError("bug in spool bookkeeping")
        real_clear(buf_attr)

    c._clear_spool = _broken_clear

    async def main():
        await c._flush_async()
        assert c._tick_buf == [] and c.ticks_stored == 2      # 다른 버퍼는 정상 반영
        assert c._quote_buf == _rows(10, 12)                   # 예외 난 버퍼는 그대로
        assert c.quotes_stored == 0
        assert c._spooled["_quote_buf"] == KiwoomRealtimeCollector._SPOOL_DIRTY
        c._clear_spool = real_clear
        await c._flush_async()
        c._shutdown_db_pool()

    asyncio.run(main())
    assert any("flush 예외(_quote_buf)" in m for m in logs), logs
    assert c._quote_buf == [] and c.quotes_stored == 2


def test_outer_flush_exception_marks_spool_dirty(fake, tmp_path):
    c = _collector(spool_dir=tmp_path / "spool")
    c._tick_buf.extend(_rows(0, 2))
    c._spooled["_tick_buf"] = 2

    def _boom(snap):
        raise RuntimeError("unexpected")

    c._flush_io = _boom

    async def main():
        await c._flush_async()
        c._shutdown_db_pool()

    asyncio.run(main())
    assert c._tick_buf == _rows(0, 2)
    assert c._spooled["_tick_buf"] == KiwoomRealtimeCollector._SPOOL_DIRTY


# ── 수집채움 전용 커넥션: 조회 뒤 트랜잭션을 끝내고 닫는다(idle in transaction 방지) ──────────


class _FillConn:
    def __init__(self, fail=False):
        self.fail = fail
        self.commits = 0
        self.closed = False

    def cursor(self):
        conn = self

        class _Cur:
            def execute(self, sql, params=None):
                if conn.fail:
                    raise RuntimeError("db down")

            def fetchall(self):
                return []

        return _Cur()

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = True


class _Bus:
    def __init__(self):
        self.notes: list[str] = []

    def notice(self, msg):
        self.notes.append(msg)


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("close_conn", [False, True])
def test_collect_fill_query_ends_its_transaction(fail, close_conn):
    from types import SimpleNamespace

    from scalp_it import cli_pair_detect as C

    conn, bus = _FillConn(fail=fail), _Bus()
    args = SimpleNamespace(collect_fill_pool=10, collect_fill_interval=60, collect_fill_ttl=600.0,
                           collect_reserve=0)
    collector = SimpleNamespace(subscribed_codes=[], code_capacity=0)

    async def first_cycle():
        # 후보가 없어도 채움 루프는 계속 돈다 — 조회 트랜잭션은 루프가 도는 **동안** 이미 끝나 있어야 한다
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(C._watch_collect_fill(
                collector, SimpleNamespace(codes=set()), bus, args, conn, close_conn=close_conn), 0.1)

    asyncio.run(first_cycle())
    assert conn.commits == 1, "조회 트랜잭션을 끝내지 않으면 세션이 장 끝까지 idle in transaction 이다"
    assert conn.closed is close_conn
    assert len(bus.notes) == 1 and bus.notes[0].startswith("[경고][수집채움]")


def test_run_live_gives_collect_fill_its_own_short_lived_connection():
    import inspect

    from scalp_it import cli_pair_detect as C

    src = inspect.getsource(C.run_live)
    assert "fill_conn = connect(" in src
    assert "_watch_collect_fill(collector, detector, bus, args, fill_conn," in src
    assert "close_conn=True" in src
