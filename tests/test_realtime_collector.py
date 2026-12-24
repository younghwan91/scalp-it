# ruff: noqa: DTZ001 — 테스트 datetime 은 KST naive(프로젝트 표준)
"""실시간 데몬 파싱·구독·수집 테스트 — WebSocket 은 mock 프레임으로만.

네트워크는 절대 타지 않는다. 실호출 검증은 장중 --dry-run 몫이다.
"""

import json
import sqlite3
from datetime import date, datetime

import pytest

from scalp_it.cli_tick import parse_duration
from scalp_it.realtime.collector import (
    DualKeyCollector,
    KiwoomRealtimeCollector,
    SeqAssigner,
    build_reg_message,
    chunk_codes,
    codes_per_connection,
    parse_quote_values,
    parse_real_message,
    parse_tick_values,
    parse_vi_values,
)
from scalp_it.realtime.store import (
    count_quote_events,
    count_quotes,
    count_ticks,
    count_vi_events,
    init_realtime_tables,
)

TDAY = date(2026, 8, 24)


def _tick_values(qty="-30"):
    return {"20": "093015", "10": "+274500", "15": qty, "13": "1000000",
            "228": "120.50", "27": "+274600", "28": "+274500"}


def _quote_values():
    v = {"21": "093015", "121": "40000", "125": "50000"}
    for i in range(10):
        v[str(41 + i)] = f"+{275000 + i}"   # 매도호가 1..10
        v[str(51 + i)] = f"+{274000 - i}"   # 매수호가 1..10
        v[str(61 + i)] = str((i + 1) * 5)   # 매도잔량
        v[str(71 + i)] = str((i + 1) * 10)  # 매수잔량
    return v


def _vi_values(kind="1", apply="1"):
    """1h VI발동 프레임 values(문서 FID 기준). kind=9068, apply=1225."""
    return {
        "9001": "005930", "302": "삼성전자", "13": "1000000", "14": "270000000000",
        "9068": kind,          # VI발동구분: 1=발동, 2=해제
        "1225": apply,         # VI적용구분: 1=정적, 2=동적, 3=정적&동적
        "1221": "+300000",     # 발동가격
        "1223": "093015",      # 발동시각
        "1224": "093215",      # 해제시각(예상)
        "1236": "+272000",     # 정적기준가격
        "1237": "+295000",     # 동적기준가격
        "1238": "10.29",       # 정적괴리율
        "1239": "1.69",        # 동적괴리율
    }


# --------------------------------------------------------------- 파싱


def test_parse_tick_values_maps_fids():
    seq = SeqAssigner()
    row = parse_tick_values("005930", _tick_values("-30"), TDAY, seq)
    assert row["ts"] == datetime(2026, 8, 24, 9, 30, 15)
    assert row["price"] == 274500       # 방향 부호 제거
    assert row["volume"] == 30          # 절댓값
    assert row["side"] == -1            # 매도
    assert row["strength"] == pytest.approx(120.5)
    assert row["cum_volume"] == 1_000_000
    assert row["best_bid"] == 274500
    assert row["best_ask"] == 274600
    assert row["raw"]["15"] == "-30"    # 원문 보존


def test_parse_tick_side_buy():
    seq = SeqAssigner()
    row = parse_tick_values("005930", _tick_values("+42"), TDAY, seq)
    assert row["side"] == 1
    assert row["volume"] == 42


def test_parse_tick_bad_time_returns_none():
    seq = SeqAssigner()
    assert parse_tick_values("005930", {"20": ""}, TDAY, seq) is None


def test_parse_quote_values_ten_levels():
    row = parse_quote_values("005930", _quote_values(), TDAY)
    assert row["ts"] == datetime(2026, 8, 24, 9, 30, 15)
    assert row["ask1"] == 275000
    assert row["ask10"] == 275009
    assert row["bid1"] == 274000
    assert row["bidqty1"] == 10
    assert row["askqty10"] == 50
    assert row["total_ask_qty"] == 40000
    assert row["total_bid_qty"] == 50000
    assert row["vi_flag"] is None


def test_parse_vi_values_maps_fids():
    row = parse_vi_values("005930", _vi_values(kind="1", apply="1"), TDAY)
    assert row["ts"] == datetime(2026, 8, 24, 9, 30, 15)  # 발동시각 1223
    assert row["vi_type"] == "발동"        # 9068=1
    assert row["vi_kind"] == "정적"        # 1225=1
    assert row["trigger_price"] == 300000  # 1221, 부호 제거
    assert row["base_price"] == 272000     # 정적기준가 우선(1236)
    assert row["gap_rate"] == pytest.approx(10.29)  # 정적괴리율 우선(1238)
    assert row["release_time"] == "093215"          # 1224
    assert row["raw"]["9068"] == "1"       # 원문 보존


def test_parse_vi_values_release_and_dynamic():
    row = parse_vi_values("000660", _vi_values(kind="2", apply="2"), TDAY)
    assert row["vi_type"] == "해제"  # 9068=2
    assert row["vi_kind"] == "동적"  # 1225=2


def test_parse_vi_values_falls_back_to_received_at():
    v = _vi_values()
    del v["1223"]  # 발동시각 결손
    now = datetime(2026, 8, 24, 10, 0, 0)
    row = parse_vi_values("005930", v, TDAY, received_at=now)
    assert row["ts"] == now


def test_parse_real_message_splits_types():
    seq = SeqAssigner()
    msg = {"trnm": "REAL", "data": [
        {"type": "0B", "item": "005930", "values": _tick_values()},
        {"type": "0D", "item": "005930", "values": _quote_values()},
        {"type": "1h", "item": "005930", "values": _vi_values()},
        {"type": "0C", "item": "005930", "values": {"20": "093015"}},  # 무시
    ]}
    ticks, quotes, vis = parse_real_message(json.dumps(msg), TDAY, seq)
    assert len(ticks) == 1
    assert len(quotes) == 1
    assert len(vis) == 1
    assert vis[0]["vi_type"] == "발동"


def test_parse_real_message_ignores_non_real():
    seq = SeqAssigner()
    assert parse_real_message({"trnm": "PING"}, TDAY, seq) == ([], [], [])
    assert parse_real_message({"trnm": "REG", "return_code": 0}, TDAY, seq) == ([], [], [])


def test_seq_assigner_increments_and_resets():
    seq = SeqAssigner()
    t1 = datetime(2026, 8, 24, 9, 30, 15)
    t2 = datetime(2026, 8, 24, 9, 30, 16)
    assert [seq.next("A", t1), seq.next("A", t1), seq.next("A", t2)] == [0, 1, 0]
    assert seq.next("B", t1) == 0  # 종목별 독립


# --------------------------------------------------------------- 구독 회계


def test_chunk_codes_dedups_and_splits():
    groups = chunk_codes(["1", "2", "2", "3", "4", "5"], 2)
    assert groups == [["1", "2"], ["3", "4"], ["5"]]


def test_codes_per_connection():
    assert codes_per_connection(["0B", "0D"]) == 50   # 100 // 2
    assert codes_per_connection(["0B"]) == 100
    assert codes_per_connection(["0B", "0D", "1h"]) == 33  # 100 // 3, VI 포함


def test_build_reg_message_shape():
    msg = build_reg_message(["005930", "000660"], ["0B", "0D"], "1")
    assert msg["trnm"] == "REG"
    assert msg["data"][0]["item"] == ["005930", "000660"]
    assert msg["data"][0]["type"] == ["0B", "0D"]


def test_parse_duration():
    assert parse_duration(None) is None
    assert parse_duration("09:00-15:30") is not None  # 초 단위, 음수 아님
    assert parse_duration("09:00-15:30") >= 0


# --------------------------------------------------------------- 수집 end-to-end (mock ws)


class _FakeWS:
    """LOGIN·REG 응답을 recv 로, REAL 프레임을 async 이터로 흘리는 가짜 소켓."""

    def __init__(self, handshake, frames, collector):
        self._handshake = list(handshake)
        self._frames = list(frames)
        self._collector = collector
        self.sent: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, data):
        self.sent.append(data)

    async def recv(self):
        return self._handshake.pop(0)

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for f in self._frames:
            yield f
        self._collector.stop()  # 프레임 소진 후 데몬 종료(재연결 방지)


@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "rt.db")
    init_realtime_tables(c)
    yield c
    c.close()


def test_collector_run_stores_frames(conn):
    import asyncio

    async def _run():
        collector = KiwoomRealtimeCollector(
            "tok", ["005930"], conn=conn, flush_interval=0.05, trade_date=TDAY,
            log=lambda m: None,
        )
        assert collector.n_connections == 1
        frames = [
            json.dumps({"trnm": "REAL", "data": [
                {"type": "0B", "item": "005930", "values": _tick_values()}]}),
            json.dumps({"trnm": "REAL", "data": [
                {"type": "0D", "item": "005930", "values": _quote_values()}]}),
            json.dumps({"trnm": "REAL", "data": [
                {"type": "1h", "item": "005930", "values": _vi_values()}]}),
        ]
        handshake = [
            json.dumps({"trnm": "LOGIN", "return_code": 0}),
            json.dumps({"trnm": "REG", "return_code": 0}),
        ]
        ws = _FakeWS(handshake, frames, collector)

        async def fake_connect():
            return ws

        collector._connect = fake_connect
        await collector.run(duration=2.0)
        assert ws.sent[0] == json.dumps({"trnm": "LOGIN", "token": "tok"})
        return collector

    collector = asyncio.run(_run())
    assert collector.frames_seen == 3
    assert count_ticks(conn) == 1
    assert count_quotes(conn) == 1
    assert count_vi_events(conn) == 1
    assert collector.ticks_stored == 1
    assert collector.vi_stored == 1


def test_collector_dry_run_does_not_store(conn):
    import asyncio

    async def _run():
        collector = KiwoomRealtimeCollector(
            "tok", ["005930"], conn=conn, store=False, flush_interval=0.05,
            trade_date=TDAY, log=lambda m: None,
        )
        frames = [json.dumps({"trnm": "REAL", "data": [
            {"type": "0B", "item": "005930", "values": _tick_values()}]})]
        handshake = [json.dumps({"trnm": "LOGIN", "return_code": 0}),
                     json.dumps({"trnm": "REG", "return_code": 0})]
        ws = _FakeWS(handshake, frames, collector)
        collector._connect = lambda: _wrap(ws)
        await collector.run(duration=2.0)
        return collector

    async def _wrap(ws):
        return ws

    collector = asyncio.run(_run())
    assert collector.frames_seen == 1
    assert count_ticks(conn) == 0  # store=False


def test_flush_survives_db_outage_and_preserves_batch(conn):
    """DB 순단: insert 가 실패해도 배치를 버퍼에 보존하고 flush 는 안 죽는다.
    재연결(dsn 없음)에 실패해도 다음 flush 에서 회복 가능해야 한다."""
    collector = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY, log=lambda m: None,
    )
    # 틱 하나를 버퍼에 넣고, insert 가 터지는 죽은 커넥션으로 교체
    from scalp_it.realtime.collector import SeqAssigner, parse_real_message
    msg = {"trnm": "REAL", "data": [
        {"type": "0B", "item": "005930", "values": _tick_values()}]}
    ticks, _q, _v = parse_real_message(msg, TDAY, SeqAssigner(), received_at=datetime(2026, 8, 24, 9, 0, 1))
    collector._tick_buf.extend(ticks)

    class _DeadConn:
        def cursor(self):
            raise RuntimeError("server closed the connection unexpectedly")

    collector._conn = _DeadConn()
    collector._dsn = None  # 재연결 불가 — 그래도 예외 전파 없이 배치 보존
    n = len(collector._tick_buf)
    collector._flush()  # 예외 안 나야 함
    assert len(collector._tick_buf) == n  # 배치 유실 없이 보존

    # 커넥션 복구 후 flush 하면 저장된다
    collector._conn = conn
    collector._flush()
    assert count_ticks(conn) >= 1


# ----- 프로세스 재시작 durability — 디스크 스풀 -------------------------------
#
# 위 test_flush_survives_db_outage_and_preserves_batch 는 "프로세스가 살아있는
# 동안의" DB 순단만 다룬다. 그동안 버퍼는 메모리에만 있어서, DB 가 안 살아난
# 채로 프로세스 자체가 죽으면(OOM·재시작·서버 재부팅) 그 순간 버퍼에 있던
# 틱·호가가 전부 사라진다 — 복구 불가능한 데이터라 이 손실은 재현이 안 된다.
# spool_dir 를 주면 flush 실패 시 배치를 디스크에도 남기고, 다음 프로세스가
# 뜰 때 그걸 읽어 버퍼로 되살린다.


def test_flush_spools_batch_to_disk_on_persistent_failure(conn, tmp_path):
    """insert 가 계속 실패하면 배치를 spool 파일에도 남긴다(메모리 유실 대비)."""
    spool_dir = tmp_path / "spool"
    collector = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY,
        log=lambda m: None, spool_dir=spool_dir,
    )
    from scalp_it.realtime.collector import SeqAssigner, parse_real_message
    msg = {"trnm": "REAL", "data": [
        {"type": "0B", "item": "005930", "values": _tick_values()}]}
    ticks, _q, _v = parse_real_message(
        msg, TDAY, SeqAssigner(), received_at=datetime(2026, 8, 24, 9, 0, 1))
    collector._tick_buf.extend(ticks)

    class _DeadConn:
        def cursor(self):
            raise RuntimeError("server closed the connection unexpectedly")

    collector._conn = _DeadConn()
    collector._dsn = None
    collector._flush()

    spool_file = spool_dir / "ticks.jsonl"
    assert spool_file.exists()
    lines = spool_file.read_text().strip().splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["code"] == "005930"


def test_flush_spools_on_cold_start_when_conn_is_none(tmp_path):
    """conn=None 으로 시작(재연결도 실패)해도 spool 에는 쓴다.

    ``_DeadConn`` 을 쓰는 위 테스트들은 ``self._conn`` 이 non-None(죽은 객체)
    이라 insert 예외 경로를 타는데, 프로세스가 갓 떠서 아직 한 번도 연결
    못 했을 때는 ``self._conn`` 자체가 None 이다. 실전 통합 검증(2026-09-11)
    에서 이 경로가 그냥 조용히 넘어가고 spool 도 안 쓰는 버그로 드러났다 —
    이 상태로 프로세스가 죽으면 스풀 없이 버퍼가 통째로 사라진다.
    """
    spool_dir = tmp_path / "spool"
    collector = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=None, dsn="postgresql://x:x@127.0.0.1:1/x",
        store=True, trade_date=TDAY, log=lambda m: None, spool_dir=spool_dir,
    )
    from scalp_it.realtime.collector import SeqAssigner, parse_real_message
    msg = {"trnm": "REAL", "data": [
        {"type": "0B", "item": "005930", "values": _tick_values()}]}
    ticks, _q, _v = parse_real_message(
        msg, TDAY, SeqAssigner(), received_at=datetime(2026, 8, 24, 9, 0, 1))
    collector._tick_buf.extend(ticks)
    assert collector._conn is None

    collector._flush()  # 재연결 시도 -> 실패(127.0.0.1:1) -> conn 여전히 None

    spool_file = spool_dir / "ticks.jsonl"
    assert spool_file.exists(), "conn=None 콜드스타트에서도 spool 에 써야 한다"
    assert len(collector._tick_buf) == 1  # 메모리 버퍼도 그대로 보존


def test_flush_clears_spool_after_successful_insert(conn, tmp_path):
    """재연결 후 flush 가 성공하면 그 배치의 spool 파일은 지운다(중복 리플레이 방지)."""
    spool_dir = tmp_path / "spool"
    collector = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY,
        log=lambda m: None, spool_dir=spool_dir,
    )
    from scalp_it.realtime.collector import SeqAssigner, parse_real_message
    msg = {"trnm": "REAL", "data": [
        {"type": "0B", "item": "005930", "values": _tick_values()}]}
    ticks, _q, _v = parse_real_message(
        msg, TDAY, SeqAssigner(), received_at=datetime(2026, 8, 24, 9, 0, 1))
    collector._tick_buf.extend(ticks)

    class _DeadConn:
        def cursor(self):
            raise RuntimeError("server closed the connection unexpectedly")

    collector._conn = _DeadConn()
    collector._dsn = None
    collector._flush()
    assert (spool_dir / "ticks.jsonl").exists()

    collector._conn = conn
    collector._flush()
    assert count_ticks(conn) >= 1
    assert not (spool_dir / "ticks.jsonl").exists()


def test_collector_replays_pending_spool_on_construction(conn, tmp_path):
    """이전 프로세스가 죽기 직전 남긴 spool 파일을 새 인스턴스가 버퍼로 되살린다."""
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    row = {
        "code": "005930", "ts": "2026-08-24 09:00:01", "seq": 0,
        "price": 274500, "volume": -30, "side": None, "strength": 120.5,
        "cum_volume": 1000000, "best_bid": 274500, "best_ask": 274600, "raw": None,
    }
    (spool_dir / "ticks.jsonl").write_text(json.dumps(row) + "\n")

    collector = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY,
        log=lambda m: None, spool_dir=spool_dir,
    )
    assert len(collector._tick_buf) == 1
    assert collector._tick_buf[0]["code"] == "005930"

    # 되살린 걸 정상적으로 flush 할 수 있어야 한다(round-trip)
    collector._flush()
    assert count_ticks(conn) >= 1
    assert not (spool_dir / "ticks.jsonl").exists()


# ----- 스풀 append-only · 잘린 꼬리 (audit P1·A-10) ------------------------------
# 예전엔 매 flush 마다 버퍼 전체를 다시 썼다(O(T²), 비원자적). 이제는 새 꼬리만 append 하고,
# 파일은 늘 "아직 안 들어간 행 전부, 중복 없이"를 담는다.


class _DeadConnForSpool:
    def cursor(self):
        raise RuntimeError("server closed the connection unexpectedly")


def _spool_tick(sec: int) -> dict:
    from scalp_it.realtime.collector import SeqAssigner, parse_real_message

    values = {**_tick_values(), "20": f"0900{sec:02d}"}
    msg = {"trnm": "REAL", "data": [{"type": "0B", "item": "005930", "values": values}]}
    ticks, _q, _v = parse_real_message(
        msg, TDAY, SeqAssigner(), received_at=datetime(2026, 8, 24, 9, 0, sec))
    return ticks[0]


def _spool_lines(path):
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]


def _spool_collector(spool_dir, conn=None, logs=None):
    return KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY,
        log=(logs.append if logs is not None else (lambda m: None)), spool_dir=spool_dir,
    )


def test_spool_repeated_failures_do_not_duplicate_lines(tmp_path):
    spool_dir = tmp_path / "spool"
    c = _spool_collector(spool_dir, conn=_DeadConnForSpool())
    c._dsn = None
    c._tick_buf.append(_spool_tick(1))
    c._flush()
    c._flush()                       # 새 행 없이 또 실패 — 아무것도 덧붙이면 안 된다
    c._tick_buf.append(_spool_tick(2))
    c._flush()
    c._flush()
    rows = _spool_lines(spool_dir / "ticks.jsonl")
    assert [r["ts"] for r in rows] == [str(r["ts"]) for r in c._tick_buf]
    assert len(rows) == 2


def test_spool_cleared_after_success_then_appends_only_new_rows(conn, tmp_path, monkeypatch):
    """--dsn 없이 KR_QUANT_DB 로 재연결하는 경로 — 성공하면 파일·카운트가 비고, 다음 실패는 새 행만 쓴다."""
    spool_dir = tmp_path / "spool"
    monkeypatch.setenv("KR_QUANT_DB", str(tmp_path / "rt.db"))   # conn 픽스처와 같은 파일
    c = _spool_collector(spool_dir, conn=_DeadConnForSpool())
    c._tick_buf.extend([_spool_tick(1), _spool_tick(2)])
    c._flush()                       # 실패 → 스풀 2행, env DSN 으로 재연결
    assert len(_spool_lines(spool_dir / "ticks.jsonl")) == 2
    c._flush()                       # 재연결된 커넥션으로 성공
    assert c.ticks_stored == 2
    assert not (spool_dir / "ticks.jsonl").exists()
    assert c._spooled["_tick_buf"] == 0

    c._conn = _DeadConnForSpool()
    monkeypatch.delenv("KR_QUANT_DB")
    c._tick_buf.append(_spool_tick(3))
    c._flush()
    rows = _spool_lines(spool_dir / "ticks.jsonl")
    assert len(rows) == 1 and rows[0]["ts"] == str(_spool_tick(3)["ts"])


def test_spool_restart_restores_without_duplicating(conn, tmp_path):
    """되살린 행은 버퍼에도 파일에도 있다 — 재시작 뒤 실패가 그것을 다시 붙이면 안 된다."""
    spool_dir = tmp_path / "spool"
    first = _spool_collector(spool_dir, conn=_DeadConnForSpool())
    first._dsn = None
    first._tick_buf.extend([_spool_tick(1), _spool_tick(2)])
    first._flush()                   # 여기서 프로세스가 죽었다고 치자

    second = _spool_collector(spool_dir, conn=_DeadConnForSpool())
    second._dsn = None
    assert len(second._tick_buf) == 2
    second._tick_buf.append(_spool_tick(3))
    second._flush()
    second._flush()
    assert len(_spool_lines(spool_dir / "ticks.jsonl")) == 3

    second._conn = conn
    second._flush()
    assert count_ticks(conn) == 3
    assert second.ticks_stored == 3
    assert not (spool_dir / "ticks.jsonl").exists()


def test_spool_truncated_tail_is_skipped_and_rest_restored(conn, tmp_path):
    """쓰는 도중 죽어 마지막 줄이 잘려도 나머지는 살린다. 그 뒤 쓰기는 깨진 줄 뒤에 붙이지 않는다."""
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    good = [json.dumps(_spool_tick(1), default=str), json.dumps(_spool_tick(2), default=str)]
    (spool_dir / "ticks.jsonl").write_text("\n".join(good) + '\n{"code": "0059')

    logs: list[str] = []
    c = _spool_collector(spool_dir, conn=_DeadConnForSpool(), logs=logs)
    c._dsn = None
    assert len(c._tick_buf) == 2
    assert any("깨진 줄 1개" in m for m in logs)

    c._tick_buf.append(_spool_tick(3))
    c._flush()
    rows = _spool_lines(spool_dir / "ticks.jsonl")   # 모든 줄이 JSON 으로 읽혀야 한다
    assert len(rows) == 3
    assert not (spool_dir / "ticks.jsonl.tmp").exists()

    c._conn = conn
    c._flush()
    assert count_ticks(conn) == 3
    assert not (spool_dir / "ticks.jsonl").exists()


def test_spool_write_is_not_a_full_rewrite_per_flush():
    """정적 가드 — 매 flush 전체 재기록(write_text 미러)으로 되돌아가지 않게."""
    import inspect

    src = inspect.getsource(KiwoomRealtimeCollector._write_spool)
    assert 'open("a"' in src
    rew = inspect.getsource(KiwoomRealtimeCollector._rewrite_spool)
    assert "os.replace" in rew


# ----- 만쥬 §6 장중 돌발 재료 — 구독 종목 추가 --------------------------------

def test_build_reg_message_supports_incremental_add():
    """``refresh="1"`` = 기존 등록을 **유지**하고 추가(교체 아님).

    키움의 ``refresh`` 는 **기존등록유지여부**다 — 1 이 유지, 0 이 해제 후 등록.
    종전엔 0 으로 보냈고, 그 한 번의 추가가 그때까지 구독하던 종목을 전부 날렸다
    (2026-08-28 틱 실측: 종목별 마지막 틱 = 다음 추가 종목의 첫 틱, 초 단위 일치).
    """
    from scalp_it.realtime.collector import build_reg_message

    msg = build_reg_message(["000001"], ["0B", "0D"], "1", refresh="1")
    assert msg["refresh"] == "1"
    assert msg["data"][0]["item"] == ["000001"]


def test_add_codes_keeps_existing_registration():
    """장중 추가는 **기존 구독을 유지**해야 한다 — 배선까지 검사한다.

    ``build_reg_message`` 만 검사하면 호출부가 0 을 넘겨도 안 걸린다. 실제로 그렇게
    새서 2026-08-27~28 이틀치 수집이 무너졌다(08-28 09시 39종목 → 10시 5종목).
    """
    import asyncio
    import json

    from scalp_it.realtime.collector import KiwoomRealtimeCollector

    collector = KiwoomRealtimeCollector(token="t", codes=["000001"], dsn=None)
    ws = _FakeWS([], [], collector)
    collector._live_ws["1"] = (ws, ["000001"])

    ok, rejected = asyncio.run(collector.add_codes(["000002"]))

    assert ok == ["000002"] and rejected == []
    sent = json.loads(ws.sent[-1])
    assert sent["trnm"] == "REG"
    assert sent["refresh"] == "1", "0 이면 기존 구독이 통째로 날아간다"
    assert sent["data"][0]["item"] == ["000002"]
    assert collector._live_ws["1"][1] == ["000001", "000002"]


def test_pending_adds_respect_registration_limit():
    """등록 한도를 넘겨 추가하면 안 된다 — 넘기면 커넥션이 쪼개져 서로 kick 한다.

    2026-08-24 에 실제로 80종목을 단일 키로 넣었다가 30종목이 10:58 에 끊겼다.
    """
    from scalp_it.realtime.collector import plan_additions

    # 이미 49종목, 0B+0D 면 커넥션당 50 → 1자리만 남는다.
    have = [str(i).zfill(6) for i in range(49)]
    ok, rejected = plan_additions(have, ["900001", "900002"], ["0B", "0D"])
    assert ok == ["900001"]
    assert rejected == ["900002"]


def test_pending_adds_skip_already_subscribed():
    from scalp_it.realtime.collector import plan_additions

    have = ["000001", "000002"]
    ok, rejected = plan_additions(have, ["000001", "000003"], ["0B", "0D"])
    assert ok == ["000003"]
    assert rejected == []


def test_quote_levels_extracts_ten_levels():
    """0D 행 → ``(bids, asks)`` 10단 — 만쥬 §4-1 호가 두께 필터의 유일한 입력.

    2026-08-26: CLI 가 `on_quote(code, ts, bid1)` 로 **가격 하나만** 넘겨서 감지기의
    호가창이 프로덕션에서 영원히 비어 있었다. 그 결과 `--max-roundtrip-bp 20`(만쥬가
    **최우선**이라 한 필터)이 입력이 없어 무조건 통과로 돌았다 — cron 플래그가 켜져
    있는데 아무것도 안 거르는 상태였다.
    """
    from scalp_it.realtime.collector import quote_levels

    row = {"code": "000001"}
    for i in range(1, 11):
        row[f"bid{i}"] = 1000 - i
        row[f"bidqty{i}"] = 10 * i
        row[f"ask{i}"] = 1000 + i
        row[f"askqty{i}"] = 20 * i
    bids, asks = quote_levels(row)
    assert len(bids) == 10 and len(asks) == 10
    assert bids[0] == (999.0, 10.0)      # 매수1호가
    assert asks[0] == (1001.0, 20.0)     # 매도1호가


def test_quote_levels_skips_missing_or_zero():
    """잔량·가격이 없거나 0 인 단은 버린다 — 있는 것만 넘겨야 왕복충격이 맞는다."""
    from scalp_it.realtime.collector import quote_levels

    row = {"bid1": 1000, "bidqty1": 5, "bid2": None, "bidqty2": 3,
           "ask1": 1001, "askqty1": 0}
    bids, asks = quote_levels(row)
    assert bids == [(1000.0, 5.0)]
    assert asks == []


# ==================================================================== DualKeyCollector

class _FakeSubCollector:
    """add_codes/remove_codes 라우팅만 검증하는 최소 스텁 — 소켓은 안 탄다."""

    def __init__(self, *, capacity=2, already=()):
        self.code_capacity = capacity
        self.subscribed_codes = list(already)
        self.frames_seen = 1
        self.ticks_stored = 2
        self.quotes_stored = 3
        self.vi_stored = 0
        self.reconnects = 0
        self.n_connections = 1
        self.rejected_codes = []
        self.added_codes = []
        self.removed_codes = []
        self.stopped = False
        self.ran_with = None

    async def add_codes(self, codes):
        room = self.code_capacity - len(self.subscribed_codes)
        ok, rejected = list(codes[:max(room, 0)]), list(codes[max(room, 0):])
        self.subscribed_codes.extend(ok)
        self.added_codes.extend(ok)
        self.rejected_codes.extend(rejected)
        return ok, rejected

    async def remove_codes(self, codes):
        drop = [c for c in codes if c in self.subscribed_codes]
        for c in drop:
            self.subscribed_codes.remove(c)
        self.removed_codes.extend(drop)
        return drop

    def stop(self):
        self.stopped = True

    async def run(self, duration=None):
        self.ran_with = duration


def test_dual_key_add_codes_fills_primary_then_secondary():
    import asyncio

    a, b = _FakeSubCollector(capacity=2), _FakeSubCollector(capacity=2)
    dual = DualKeyCollector(a, b)
    added, rejected = asyncio.run(dual.add_codes(["005930", "000660", "035420"]))
    assert added == ["005930", "000660", "035420"]
    assert rejected == []
    assert a.subscribed_codes == ["005930", "000660"]
    assert b.subscribed_codes == ["035420"]


def test_dual_key_add_codes_skips_already_subscribed_on_either_side():
    import asyncio

    a = _FakeSubCollector(capacity=2, already=["005930"])
    b = _FakeSubCollector(capacity=2, already=["035420"])
    dual = DualKeyCollector(a, b)
    added, rejected = asyncio.run(dual.add_codes(["005930", "035420", "000660"]))
    assert added == ["000660"]           # 이미 A·B 각각에 있던 건 새로 안 붙는다
    assert rejected == []
    assert a.added_codes == ["000660"]   # A 에 자리(1개 남음)가 있으니 A 로 감


def test_dual_key_add_codes_reports_rejected_when_both_full():
    import asyncio

    a, b = _FakeSubCollector(capacity=1), _FakeSubCollector(capacity=1)
    dual = DualKeyCollector(a, b)
    added, rejected = asyncio.run(dual.add_codes(["005930", "000660", "035420"]))
    assert added == ["005930", "000660"]
    assert rejected == ["035420"]


def test_dual_key_remove_codes_finds_the_right_side():
    import asyncio

    a = _FakeSubCollector(already=["005930"])
    b = _FakeSubCollector(already=["035420"])
    dual = DualKeyCollector(a, b)
    removed = asyncio.run(dual.remove_codes(["035420", "999999"]))
    assert removed == ["035420"]
    assert a.subscribed_codes == ["005930"]
    assert b.subscribed_codes == []


def test_dual_key_stats_and_capacity_are_summed():
    a, b = _FakeSubCollector(capacity=2), _FakeSubCollector(capacity=3)
    dual = DualKeyCollector(a, b)
    assert dual.code_capacity == 5
    assert dual.frames_seen == 2
    assert dual.ticks_stored == 4
    assert dual.quotes_stored == 6
    assert dual.n_connections == 2


def test_dual_key_stop_stops_both():
    a, b = _FakeSubCollector(), _FakeSubCollector()
    DualKeyCollector(a, b).stop()
    assert a.stopped and b.stopped


def test_dual_key_run_gathers_both_with_same_duration():
    import asyncio

    a, b = _FakeSubCollector(), _FakeSubCollector()
    asyncio.run(DualKeyCollector(a, b).run(duration=5.0))
    assert a.ran_with == 5.0
    assert b.ran_with == 5.0


def test_dual_key_run_propagates_exception_from_either_side():
    import asyncio

    class _Boom(_FakeSubCollector):
        async def run(self, duration=None):
            raise RuntimeError("소켓 죽음")

    a, b = _Boom(), _FakeSubCollector()
    with pytest.raises(RuntimeError, match="소켓 죽음"):
        asyncio.run(DualKeyCollector(a, b).run(duration=5))
    assert b.ran_with == 5  # b 도 gather 로 같이 돌았다(예외는 나중에 raise)


# ------------------------------------------ 빈 목록으로 시작하는 커넥션(듀얼키 B)

def test_collector_with_no_codes_still_opens_one_connection():
    """듀얼키 B 는 장전 유니버스가 정원(50)보다 작으면 빈 목록으로 시작한다.

    빈 목록이라고 커넥션을 0개 만들면 LOGIN 자체가 없어 소켓이 안 열리고, 장중
    추가(add_codes)가 전부 조용히 거절된다 — 09-07~10 나흘 동안 정원이 100 이라
    믿었는데 실제론 50 이었다.
    """
    c = KiwoomRealtimeCollector("tok", [], store=False, log=lambda m: None)
    assert c.n_connections == 1


def test_empty_connection_logs_in_without_reg_and_accepts_adds():
    import asyncio

    logs: list[str] = []

    async def _run():
        collector = KiwoomRealtimeCollector("tok", [], store=False, trade_date=TDAY,
                                            log=logs.append)
        handshake = [json.dumps({"trnm": "LOGIN", "return_code": 0})]
        ws = _FakeWS(handshake, [], collector)

        async def fake_connect():
            return ws

        collector._connect = fake_connect
        await collector.run(duration=2.0)
        assert [json.loads(s)["trnm"] for s in ws.sent] == ["LOGIN"]   # REG 는 안 보낸다
        assert collector._live_ws["1"][1] == []
        added, rejected = await collector.add_codes(["000001", "000002"])
        assert added == ["000001", "000002"] and rejected == []
        reg = json.loads(ws.sent[-1])
        assert reg["trnm"] == "REG" and reg["refresh"] == "1"
        assert reg["data"][0]["item"] == ["000001", "000002"]

    asyncio.run(_run())
    assert any("LOGIN ok" in m for m in logs)


def test_add_codes_without_live_socket_says_so():
    """소켓이 안 붙었을 때의 거절도 로그에 남아야 한다 — 조용히 넘기면 못 본다."""
    import asyncio

    logs: list[str] = []
    c = KiwoomRealtimeCollector("tok", [], store=False, log=logs.append)
    added, rejected = asyncio.run(c.add_codes(["000001"]))
    assert added == [] and rejected == ["000001"]
    assert c.rejected_codes == ["000001"]
    assert any("소켓" in m for m in logs)


# ----- 정상 close · 비REAL 프레임 · PING 태스크 (audit A-03·A-04·A-14·A-15) ----------


class _ClosingWS(_FakeWS):
    """서버가 정상 close(1000) 한 소켓 — `async for` 가 예외 없이 끝나고 데몬을 멈추지 않는다."""

    close_code = 1000
    close_reason = "bye"

    async def _gen(self):
        for f in self._frames:
            yield f


def test_normal_server_close_is_a_logged_backed_off_reconnect():
    """예전엔 정상 close 뒤 로그·백오프·집계 없이 즉시 재접속하는 tight loop 였다."""
    import asyncio

    logs: list[str] = []
    sleeps: list[float] = []

    async def _run():
        collector = KiwoomRealtimeCollector("tok", ["005930"], store=False, trade_date=TDAY,
                                            flush_interval=0.2, log=logs.append)
        orig_sleep = collector._sleep_or_stop

        async def rec_sleep(seconds):
            sleeps.append(seconds)
            await orig_sleep(min(seconds, 0.05))

        collector._sleep_or_stop = rec_sleep
        handshake = [json.dumps({"trnm": "LOGIN", "return_code": 0}),
                     json.dumps({"trnm": "REG", "return_code": 0})]
        first = _ClosingWS(handshake, [], collector)
        second = _FakeWS(list(handshake), [], collector)   # 프레임 소진 후 stop
        sockets = [first, second]
        live_at_reconnect = []

        async def fake_connect():
            if sockets[0] is not first:
                live_at_reconnect.append(dict(collector._live_ws))
            return sockets.pop(0)

        collector._connect = fake_connect
        await collector.run(duration=5.0)
        assert not sockets, "정상 close 뒤 재접속하지 않았다"
        assert live_at_reconnect == [{}], "끊긴 뒤에도 죽은 소켓이 _live_ws 에 남았다"
        return collector

    collector = asyncio.run(_run())
    assert collector.reconnects == 1
    assert any("닫음" in m and "1000" in m for m in logs), logs
    assert 1.0 in sleeps, f"백오프 없이 재접속했다: {sleeps}"


def test_system_frame_is_logged():
    logs: list[str] = []
    c = KiwoomRealtimeCollector("tok", [], store=False, log=logs.append)
    c._handle_raw(None, json.dumps({"trnm": "SYSTEM", "code": "R10001",
                                    "message": "동일 App key 접속, 기존 세션 종료"}))
    assert any("[SYSTEM]" in m and "R10001" in m for m in logs)
    assert c.frames_seen == 0


def test_intraday_reg_rejection_is_logged_and_counted():
    """장중 REG 응답의 return_code≠0 을 버리지 않는다. 짝 없는 응답은 세기만 하고 구독 목록은 그대로."""
    import asyncio

    logs: list[str] = []
    c = KiwoomRealtimeCollector("tok", ["000001"], store=False, log=logs.append)
    ws = _FakeWS([], [], c)
    c._live_ws["1"] = (ws, ["000001"])
    ok, _rej = asyncio.run(c.add_codes(["000002"]))
    assert ok == ["000002"]

    c._handle_raw(ws, json.dumps({"trnm": "REG", "return_code": 0, "return_msg": ""}))
    assert c.reg_rejections == 0

    # 대기 배치가 이미 짝지어졌으므로 이 거절은 짝이 없다 — 세고 경보만, 목록은 그대로.
    c._handle_raw(ws, json.dumps({"trnm": "REG", "return_code": 1, "return_msg": "등록 한도 초과"}))
    assert c.reg_rejections == 1
    alert = [m for m in logs if "짝 없는" in m and "rc=1" in m]
    assert alert and "등록 한도 초과" in alert[0]
    assert c._live_ws["1"][1] == ["000001", "000002"]

    c._handle_raw(ws, json.dumps({"trnm": "REMOVE", "return_code": "105", "return_msg": "x"}))
    assert c.reg_rejections == 2


# ----- 장중 REG·REMOVE 응답 짝짓기 (issue #28, A-04 나머지) -----------------------------
# 실서버 스모크(docs/research/kiwoom-ws-reg-reply-smoke-2026-12-08.md): 응답은
# {"trnm","return_code","return_msg"} 뿐이고 요청마다 하나씩 순서대로 온다.

_REJECT_305005 = {
    "trnm": "REG", "return_code": 305005,
    "return_msg": "사용하지 않은 실시간 타입이 포함되어 있어서 실시간 등록에 실패했습니다. "
                  "(사용하지 않는 실시간 타입=ZZ)",
}


def _reply_collector(have):
    logs: list[str] = []
    c = KiwoomRealtimeCollector("tok", list(have), store=False, log=logs.append)
    ws = _FakeWS([], [], c)
    c._live_ws["1"] = (ws, list(have))
    return c, ws, logs


def test_rejected_reg_reply_reverts_that_batch():
    import asyncio

    c, ws, logs = _reply_collector(["000001"])
    ok, _ = asyncio.run(c.add_codes(["000002", "000003"]))
    assert ok == ["000002", "000003"]
    assert c.added_codes == ["000002", "000003"]

    c._handle_raw(ws, json.dumps(_REJECT_305005, ensure_ascii=False))
    assert c._live_ws["1"][1] == ["000001"]
    assert c.subscribed_codes == ["000001"]
    assert c.added_codes == []
    assert c.rejected_codes == ["000002", "000003"]
    assert c.reg_rejections == 1
    assert not c._pending_replies["1"]
    alert = [m for m in logs if "rc=305005" in m]
    assert alert and "000002" in alert[0] and "000003" in alert[0] and "되돌림" in alert[0]


def test_accepted_reg_reply_pops_pending_and_keeps_batch():
    import asyncio

    c, ws, _logs = _reply_collector(["000001"])
    asyncio.run(c.add_codes(["000002"]))
    assert list(c._pending_replies["1"]) == [("REG", ["000002"])]

    c._handle_raw(ws, json.dumps({"trnm": "REG", "return_code": 0, "return_msg": ""}))
    assert not c._pending_replies["1"]
    assert c._live_ws["1"][1] == ["000001", "000002"]
    assert c.added_codes == ["000002"]
    assert c.rejected_codes == [] and c.reg_rejections == 0


def test_replies_are_matched_in_order_only_second_batch_reverted():
    import asyncio

    c, ws, _logs = _reply_collector(["000001"])

    async def _two():
        await c.add_codes(["000002"])
        await c.add_codes(["000003", "000004"])

    asyncio.run(_two())
    assert [b for _t, b in c._pending_replies["1"]] == [["000002"], ["000003", "000004"]]

    c._handle_raw(ws, json.dumps({"trnm": "REG", "return_code": 0, "return_msg": ""}))
    c._handle_raw(ws, json.dumps(_REJECT_305005, ensure_ascii=False))
    assert c._live_ws["1"][1] == ["000001", "000002"]
    assert c.added_codes == ["000002"]
    assert c.rejected_codes == ["000003", "000004"]
    assert c.reg_rejections == 1
    assert not c._pending_replies["1"]


def test_unmatched_reply_changes_nothing():
    c, ws, logs = _reply_collector(["000001"])
    c.added_codes.append("000001")

    c._handle_raw(ws, json.dumps(_REJECT_305005, ensure_ascii=False))
    c._handle_raw(ws, json.dumps({"trnm": "REG", "return_code": 0, "return_msg": ""}))
    assert c._live_ws["1"][1] == ["000001"]
    assert c.added_codes == ["000001"]
    assert c.rejected_codes == []
    assert c.reg_rejections == 1   # 거절 응답 자체는 센다
    assert sum("짝 없는" in m for m in logs) == 2


def test_remove_rejection_does_not_readd():
    import asyncio

    c, ws, logs = _reply_collector(["000001", "000002"])
    dropped = asyncio.run(c.remove_codes(["000002"]))
    assert dropped == ["000002"]
    assert list(c._pending_replies["1"]) == [("REMOVE", ["000002"])]

    c._handle_raw(ws, json.dumps({"trnm": "REMOVE", "return_code": 1, "return_msg": "x"}))
    assert c._live_ws["1"][1] == ["000001"]
    assert c.removed_codes == ["000002"]
    assert c.rejected_codes == []
    assert c.reg_rejections == 1
    assert not c._pending_replies["1"]
    assert any("REMOVE 거절" in m and "000002" in m for m in logs)


def test_reg_reply_pairs_with_reg_even_after_a_remove():
    """REG·REMOVE 가 섞여 대기 중이면 같은 trnm 의 가장 오래된 것과 짝짓는다."""
    import asyncio

    c, ws, _logs = _reply_collector(["000001"])

    async def _mixed():
        await c.remove_codes(["000001"])
        await c.add_codes(["000002"])

    asyncio.run(_mixed())
    c._handle_raw(ws, json.dumps(_REJECT_305005, ensure_ascii=False))
    assert c._live_ws["1"][1] == []
    assert c.rejected_codes == ["000002"]
    assert list(c._pending_replies["1"]) == [("REMOVE", ["000001"])]


def test_failed_send_leaves_no_pending_reply():
    import asyncio

    class _BrokenWS(_FakeWS):
        async def send(self, data):
            raise ConnectionError("socket closed")

    c = KiwoomRealtimeCollector("tok", ["000001"], store=False, log=lambda m: None)
    ws = _BrokenWS([], [], c)
    c._live_ws["1"] = (ws, ["000001"])
    asyncio.run(c.add_codes(["000002"]))
    asyncio.run(c.remove_codes(["000001"]))
    assert not c._pending_replies["1"]
    assert c.added_codes == []
    assert c._live_ws["1"][1] == ["000001"]


def test_pending_replies_are_bounded():
    c, _ws, logs = _reply_collector([])
    for i in range(70):
        c._push_pending("1", "REG", [f"{i:06d}"])
    q = c._pending_replies["1"]
    assert q.maxlen == 64 and len(q) == 64
    assert q[0] == ("REG", ["000006"])   # 가장 오래된 6건이 밀려났다
    assert any("응답 대기" in m and "초과" in m for m in logs)


def test_reconnect_clears_pending_replies():
    import asyncio

    async def _run():
        collector = KiwoomRealtimeCollector("tok", ["005930"], store=False, trade_date=TDAY,
                                            flush_interval=0.2, log=lambda m: None)
        orig_sleep = collector._sleep_or_stop

        async def fast_sleep(seconds):
            await orig_sleep(min(seconds, 0.05))

        collector._sleep_or_stop = fast_sleep
        handshake = [json.dumps({"trnm": "LOGIN", "return_code": 0}),
                     json.dumps({"trnm": "REG", "return_code": 0})]
        first = _ClosingWS(handshake, [], collector)
        second = _FakeWS(list(handshake), [], collector)
        sockets = [first, second]
        pending_at_reconnect = []
        pending_before_close = []

        async def fake_connect():
            if sockets[0] is first:
                return sockets.pop(0)
            # 첫 소켓이 끊기기 전에 보낸 장중 REG 의 응답은 오지 않는다 — 대기열에 남아 있으면 안 된다.
            pending_at_reconnect.append(dict(collector._pending_replies))
            return sockets.pop(0)

        orig_listen = collector._listen

        async def listen_with_pending(ws):
            if ws is first:
                await collector.add_codes(["000660"])
                pending_before_close.append(list(collector._pending_replies["1"]))
            await orig_listen(ws)

        collector._listen = listen_with_pending
        collector._connect = fake_connect
        await collector.run(duration=5.0)
        assert not sockets
        assert pending_before_close == [[("REG", ["000660"])]]
        assert pending_at_reconnect == [{}]
        # 새 소켓은 빈 대기열로 시작한다(핸드셰이크 REG 는 대기열에 올리지 않는다).
        assert list(collector._pending_replies.get("1", [])) == []

    asyncio.run(_run())


def test_failed_intraday_send_is_recorded_as_rejected():
    import asyncio

    class _BrokenWS(_FakeWS):
        async def send(self, data):
            raise ConnectionError("socket closed")

    c = KiwoomRealtimeCollector("tok", ["000001"], store=False, log=lambda m: None)
    ws = _BrokenWS([], [], c)
    c._live_ws["1"] = (ws, ["000001"])
    added, rejected = asyncio.run(c.add_codes(["000001", "000002"]))
    assert added == [] and rejected == ["000002"]   # 이미 구독 중인 000001 은 거절이 아니다
    assert c.rejected_codes == ["000002"]
    assert c._live_ws["1"][1] == ["000001"]


def test_ping_reply_task_is_held_until_done():
    import asyncio

    async def _run():
        c = KiwoomRealtimeCollector("tok", [], store=False, log=lambda m: None)
        ws = _FakeWS([], [], c)
        ping = json.dumps({"trnm": "PING"})
        c._handle_raw(ws, ping)
        assert len(c._bg_tasks) == 1, "PING 응답 태스크 참조를 들고 있지 않다"
        for _ in range(3):
            await asyncio.sleep(0)
        assert ws.sent == [ping]
        assert not c._bg_tasks

    asyncio.run(_run())


# ----- quote_events — 0D 수신 전부 + 초 안 틱·호가 선후 ---------------------------


def _frame(*items):
    return {"trnm": "REAL", "data": [
        {"type": t, "item": "005930", "values": v} for t, v in items]}


def test_parse_real_message_orders_quotes_against_ticks_within_second():
    """같은 초의 틱·호가가 섞여 와도 qseq·ticks_before 로 수신 선후를 복원한다."""
    seq, qseq = SeqAssigner(), SeqAssigner()
    _, q1, _ = parse_real_message(_frame(("0D", _quote_values())), TDAY, seq, quote_seq=qseq)
    t, q2, _ = parse_real_message(
        _frame(("0B", _tick_values()), ("0B", _tick_values()), ("0D", _quote_values())),
        TDAY, seq, quote_seq=qseq)
    assert [r["seq"] for r in t] == [0, 1]
    assert (q1[0]["qseq"], q1[0]["ticks_before"]) == (0, 0)
    assert (q2[0]["qseq"], q2[0]["ticks_before"]) == (1, 2)


def test_parse_real_message_without_quote_seq_leaves_rows_unchanged():
    _, quotes, _ = parse_real_message(_frame(("0D", _quote_values())), TDAY, SeqAssigner())
    assert "qseq" not in quotes[0]
    assert "ticks_before" not in quotes[0]


def test_seq_assigner_count():
    s = SeqAssigner()
    ts = datetime(2026, 8, 24, 9, 30, 15)
    assert s.count("005930", ts) == 0
    s.next("005930", ts)
    s.next("005930", ts)
    assert s.count("005930", ts) == 2
    assert s.count("005930", datetime(2026, 8, 24, 9, 30, 16)) == 0


def test_collector_stores_every_quote_event_but_one_quote_per_second(conn):
    collector = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY, log=lambda m: None,
        quote_events=True,
    )
    for _ in range(3):
        collector._handle_raw(None, json.dumps(_frame(("0D", _quote_values()))))
    collector._flush()
    assert count_quotes(conn) == 1          # 초당 마지막 스냅샷(기존 그대로)
    assert count_quote_events(conn) == 3    # 수신 전부
    assert collector.quote_events_stored == 3
    rows = conn.execute("select qseq, recv_ts from quote_events order by qseq").fetchall()
    assert [r[0] for r in rows] == [0, 1, 2]
    assert all("." in r[1] for r in rows)  # 마이크로초 보존


def test_quote_events_off_by_env(conn, monkeypatch):
    monkeypatch.setenv("SCALP_QUOTE_EVENTS", "0")
    collector = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY, log=lambda m: None,
    )
    collector._handle_raw(None, json.dumps(_frame(("0D", _quote_values()))))
    collector._flush()
    assert count_quotes(conn) == 1
    assert count_quote_events(conn) == 0


def test_quote_events_failure_never_blocks_ticks(conn):
    """quote_events 테이블이 없어도 틱·호가는 저장되고, 연속 실패하면 스스로 꺼진다."""
    conn.execute("drop table quote_events")
    logs: list[str] = []
    collector = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY, log=logs.append,
        quote_events=True,
    )
    for _ in range(KiwoomRealtimeCollector._QEVENT_MAX_FAILURES):
        collector._handle_raw(None, json.dumps(_frame(("0B", _tick_values()), ("0D", _quote_values()))))
        collector._flush()
    assert count_ticks(conn) >= 1
    assert count_quotes(conn) == 1
    assert collector._quote_events_on is False
    assert collector._qevent_buf == []
    assert any("quote_events" in m and "끈다" in m for m in logs)
    assert collector._conn is conn  # 재연결로 틱 커넥션을 흔들지 않았다


def test_quote_events_buffer_capped_during_db_outage(conn, monkeypatch):
    collector = KiwoomRealtimeCollector(
        "tok", ["005930"], conn=conn, store=True, trade_date=TDAY, log=lambda m: None,
        quote_events=True,
    )
    monkeypatch.setattr(KiwoomRealtimeCollector, "_QEVENT_BUF_CAP", 2)
    for _ in range(5):
        collector._handle_raw(None, json.dumps(_frame(("0D", _quote_values()))))
    collector._flush_quote_events(db_ok=False)
    assert [r["qseq"] for r in collector._qevent_buf] == [3, 4]  # 최신만 남긴다


def test_reconnect_falls_back_to_env_dsn_when_no_dsn_given(tmp_path, monkeypatch):
    # 2026-10-12: --dsn 없이(KR_QUANT_DB 로) 붙은 scalp-pair-detect 가 DB 10초 재시작 뒤
    # 재연결을 한 번도 안 하고 15:20 까지 죽은 커넥션에 insert 했다.
    import sqlite3

    dead = sqlite3.connect(tmp_path / "old.db")
    dead.close()
    monkeypatch.setenv("KR_QUANT_DB", str(tmp_path / "new.db"))
    logs = []
    collector = KiwoomRealtimeCollector("tok", ["005930"], conn=dead, trade_date=TDAY, log=logs.append)
    assert collector._reconnect_db() is True
    assert collector._conn is not dead
    collector._conn.execute("select 1")

    monkeypatch.delenv("KR_QUANT_DB")
    assert collector._reconnect_db() is False
    assert any("재연결 불가" in m for m in logs)


# ------------------------------------------ 1h 원문 덤프(FID 실측 대조용)

def _vi_frame(code="005930", **values):
    return json.dumps({"trnm": "REAL", "data": [
        {"type": "0B", "item": code, "values": {"20": "093001", "10": "+1000", "15": "+1"}},
        {"type": "1h", "item": code, "name": "VI발동/해제", "values": values or {"9068": "1"}},
    ]})


def test_first_vi_items_are_dumped_raw_then_capped():
    """1h FID 가 추측이라 처음 몇 건은 원문 그대로 찍는다 — 그 뒤로는 조용히."""
    from scalp_it.realtime.collector import VI_RAW_DUMP_LIMIT

    logs: list[str] = []
    c = KiwoomRealtimeCollector("tok", ["005930"], store=False, trade_date=TDAY,
                                types=["0B", "0D", "1h"], log=logs.append)
    for i in range(VI_RAW_DUMP_LIMIT + 2):
        c._handle_raw(None, _vi_frame(**{"9068": str(i), "1223": "093001"}))
    dumps = [m for m in logs if m.startswith("[VI원문")]
    assert len(dumps) == VI_RAW_DUMP_LIMIT
    assert '"9068": "0"' in dumps[0] and '"type": "1h"' in dumps[0]
    assert f"[VI원문 {VI_RAW_DUMP_LIMIT}/{VI_RAW_DUMP_LIMIT}]" in dumps[-1]


def test_vi_dump_includes_items_the_parser_would_drop():
    """values 가 dict 가 아닌 1h 는 파서가 버린다 — 그래도 원문은 남아야 원인을 본다."""
    logs: list[str] = []
    c = KiwoomRealtimeCollector("tok", ["005930"], store=False, trade_date=TDAY,
                                log=logs.append)
    c._handle_raw(None, json.dumps({"trnm": "REAL", "data": [
        {"type": "1h", "item": "", "values": ["이상한", "모양"]}]}))
    assert any("이상한" in m for m in logs if m.startswith("[VI원문"))


def test_non_vi_frames_are_not_dumped():
    logs: list[str] = []
    c = KiwoomRealtimeCollector("tok", ["005930"], store=False, trade_date=TDAY,
                                log=logs.append)
    c._handle_raw(None, json.dumps({"trnm": "REAL", "data": [
        {"type": "0B", "item": "005930", "values": {"20": "093001", "10": "+1000"}}]}))
    assert not [m for m in logs if m.startswith("[VI원문")]
    assert c.vi_raw_dumped == 0


# ----- 장중 add_codes·remove_codes 직렬화 (audit A-11) ---------------------------------


class _YieldingWS:
    """send 마다 루프에 양보하는 가짜 소켓 — 실제 소켓처럼 REG 전송 중에 다른 태스크가 끼어든다."""

    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, data):
        import asyncio

        await asyncio.sleep(0)
        self.sent.append(json.loads(data))


def _replay(sent: list[dict], start: list[str]) -> list[str]:
    """보낸 REG·REMOVE 를 순서대로 재생해 서버가 보는 등록 목록을 복원한다."""
    subs = list(start)
    for msg in sent:
        items = msg["data"][0]["item"]
        if msg["trnm"] == "REG":
            subs.extend(items)
        elif msg["trnm"] == "REMOVE":
            subs = [c for c in subs if c not in items]
    return subs


def _live_collector(have: list[str], *, reg_limit: int = 8):
    """0B+0D·reg_limit 8 → 정원 4. 소켓은 양보하는 가짜, DB 는 안 쓴다."""
    c = KiwoomRealtimeCollector("tok", [], store=False, reg_limit=reg_limit, log=lambda m: None)
    ws = _YieldingWS()
    c._live_ws["1"] = (ws, list(have))
    return c, ws


def test_concurrent_add_codes_never_exceed_registration_limit():
    """두 태스크가 같은 빈자리를 보고 둘 다 REG 하면 한도를 넘는다(TOCTOU) — 락이 막는다."""
    import asyncio

    c, ws = _live_collector(["000001", "000002"])   # 정원 4 중 2 사용 → 2자리

    async def _go():
        return await asyncio.gather(c.add_codes(["100001", "100002"]),
                                    c.add_codes(["200001", "200002"]))

    (ok1, rej1), (ok2, rej2) = asyncio.run(_go())
    have = c._live_ws["1"][1]
    assert len(have) == c.code_capacity == 4
    assert ok1 == ["100001", "100002"] and rej1 == []      # 먼저 잡은 태스크가 2자리를 다 쓴다
    assert ok2 == [] and rej2 == ["200001", "200002"]       # 뒤 태스크는 줄어든 자리를 보고 거절
    assert c.rejected_codes == ["200001", "200002"]
    assert c.added_codes == ["100001", "100002"]
    assert [m["trnm"] for m in ws.sent] == ["REG"]           # 거절분은 REG 를 보내지 않는다
    assert _replay(ws.sent, ["000001", "000002"]) == have


def test_concurrent_add_codes_many_tasks_stay_within_limit():
    import asyncio

    c, ws = _live_collector([])

    async def _go():
        return await asyncio.gather(*(c.add_codes([f"{i:06d}"]) for i in range(10)))

    results = asyncio.run(_go())
    have = c._live_ws["1"][1]
    assert len(have) == 4 and len(set(have)) == 4
    assert sum(len(ok) for ok, _ in results) == 4
    assert sorted(c.rejected_codes) == sorted({f"{i:06d}" for i in range(10)} - set(have))
    assert sorted(_replay(ws.sent, [])) == sorted(have)


def test_remove_and_add_interleaving_stays_consistent():
    """정원이 꽉 찬 상태에서 해제와 추가가 겹쳐도 have 와 서버가 본 등록 목록이 같다."""
    import asyncio

    start = ["000001", "000002", "000003", "000004"]
    c, ws = _live_collector(start)

    async def _go():
        return await asyncio.gather(c.remove_codes(["000001"]),
                                    c.add_codes(["100001", "100002"]),
                                    c.remove_codes(["000002"]),
                                    c.add_codes(["200001"]))

    removed1, (ok1, rej1), removed2, (ok2, rej2) = asyncio.run(_go())
    have = c._live_ws["1"][1]
    # 태스크는 시작 순서대로 락을 잡는다: 해제 1 → 추가(1자리) → 해제 1 → 추가(1자리)
    assert removed1 == ["000001"] and removed2 == ["000002"]
    assert ok1 == ["100001"] and rej1 == ["100002"]
    assert ok2 == ["200001"] and rej2 == []
    assert len(have) == 4 and len(set(have)) == 4
    assert c.rejected_codes == ["100002"]
    assert _replay(ws.sent, start) == have


def test_add_codes_lock_survives_separate_event_loops():
    """수집기는 루프 밖에서 만들어진다 — 다른 asyncio.run 에서 다시 써도 락이 깨지지 않는다."""
    import asyncio

    c, _ = _live_collector([])

    async def _go(prefix):
        return await asyncio.gather(c.add_codes([f"{prefix}1"]), c.add_codes([f"{prefix}2"]))

    asyncio.run(_go("10000"))
    asyncio.run(_go("20000"))
    assert c._live_ws["1"][1] == ["100001", "100002", "200001", "200002"]


def test_dual_key_concurrent_adds_respect_each_side_and_never_double_subscribe():
    """듀얼키: 정원은 키마다 — 양쪽 다 한도를 넘지 않고, 한 종목이 A·B 양쪽에 붙지 않는다."""
    import asyncio

    a, ws_a = _live_collector(["000001", "000002", "000003"])   # A 1자리
    b, ws_b = _live_collector([])                                # B 4자리
    dual = DualKeyCollector(a, b)

    async def _go():
        return await asyncio.gather(dual.add_codes(["100001", "100002", "100003"]),
                                    dual.add_codes(["100003", "200001", "200002"]),
                                    dual.add_codes(["300001", "300002"]))

    results = asyncio.run(_go())
    have_a, have_b = a._live_ws["1"][1], b._live_ws["1"][1]
    assert len(have_a) <= 4 and len(have_b) <= 4
    assert not set(have_a) & set(have_b)
    assert len(have_a) + len(have_b) == 8
    added = [c for ok, _ in results for c in ok]
    rejected = [c for _, rej in results for c in rej]
    assert len(added) == len(set(added)) == 5
    assert rejected == ["300001", "300002"]   # 셋째 태스크 때는 A·B 모두 찼다
    assert _replay(ws_a.sent, ["000001", "000002", "000003"]) == have_a
    assert _replay(ws_b.sent, []) == have_b


# ------------------------------------------------- 재연결 중 구독 장부


def test_reconnecting_socket_keeps_its_seats():
    """끊긴 동안에도 자리는 차 있다 — 재연결 루프가 같은 목록을 다시 REG 한다."""
    c = KiwoomRealtimeCollector("T", ["000001"], store=False, log=lambda _m: None)
    assert c._live_ws == {}
    assert c.subscribed_codes == ["000001"]


def test_dual_key_does_not_double_register_during_a_reconnect():
    import asyncio

    a = KiwoomRealtimeCollector("A", ["000001"], store=False, log=lambda _m: None)
    b = _FakeSubCollector(capacity=5)
    added, rejected = asyncio.run(DualKeyCollector(a, b).add_codes(["000001", "000002"]))
    assert added == ["000002"] and rejected == []
    assert b.subscribed_codes == ["000002"], "A 가 다시 REG 할 종목을 B 에 또 붙이면 틱이 두 번 온다"


def test_remove_while_disconnected_drops_the_code_from_the_next_reg():
    import asyncio

    c = KiwoomRealtimeCollector("T", ["000001", "000002"], store=False, log=lambda _m: None)
    assert asyncio.run(c.remove_codes(["000001", "999999"])) == ["000001"]
    assert c._groups[0] == ["000002"]
    c._handshaking.add("1")                    # REG 가 이미 나갔을 수 있다
    assert asyncio.run(c.remove_codes(["000002"])) == []
    assert c._groups[0] == ["000002"]
