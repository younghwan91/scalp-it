"""``realtime.schemas`` 의 TypedDict 가 파서가 실제로 만드는 dict·저장 컬럼과 맞는지.

TypedDict 는 런타임 검증이 없으니, 키가 어긋나도 아무도 모른다. 여기서 세 쪽(스키마 · 파서 출력 ·
``store.*_COLUMNS``)을 맞물려 고정한다.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from scalp_it.realtime.collector import (
    KiwoomRealtimeCollector,
    SeqAssigner,
    parse_real_message,
)
from scalp_it.realtime.schemas import QuoteEventRow, QuoteRow, TickRow, ViRow
from scalp_it.realtime.store import QUOTE_COLUMNS, QUOTE_EVENT_COLUMNS, TICK_COLUMNS, VI_COLUMNS

TDAY = date(2026, 8, 24)

_TICK = {"20": "090001", "10": "+70000", "15": "-30", "13": "1000", "228": "101.5",
         "27": "70100", "28": "70000"}
_QUOTE = {"21": "090001", "41": "70100", "51": "70000", "61": "10", "71": "20",
          "121": "500", "125": "600"}
_VI = {"1223": "090001", "9068": "1", "1225": "1", "1221": "77000", "1236": "70000",
       "1238": "10.0", "1224": "090201"}


def _frame():
    return {"trnm": "REAL", "data": [
        {"type": "0B", "item": "005930", "values": dict(_TICK)},
        {"type": "0D", "item": "005930", "values": dict(_QUOTE)},
        {"type": "1h", "item": "005930", "values": dict(_VI)},
    ]}


def _all_keys(td) -> set[str]:
    return set(td.__required_keys__) | set(td.__optional_keys__)


def test_schema_keys_match_store_columns():
    assert set(TickRow.__required_keys__) == set(TICK_COLUMNS)
    assert not TickRow.__optional_keys__
    assert set(QuoteRow.__required_keys__) == set(QUOTE_COLUMNS)
    assert set(QuoteRow.__optional_keys__) == {"qseq", "ticks_before", "recv_ts"}
    assert set(QUOTE_EVENT_COLUMNS) <= set(QuoteEventRow.__required_keys__)
    assert set(QuoteEventRow.__required_keys__) == _all_keys(QuoteRow)
    assert set(ViRow.__required_keys__) == set(VI_COLUMNS)


def test_parser_output_keys_match_schemas():
    ticks, quotes, vis = parse_real_message(_frame(), TDAY, SeqAssigner(),
                                            received_at=datetime(2026, 8, 24, 9, 0, 1))
    assert len(ticks) == len(quotes) == len(vis) == 1
    assert set(ticks[0]) == set(TickRow.__required_keys__)
    assert set(quotes[0]) == set(QuoteRow.__required_keys__)   # quote_seq 없으면 선택 키 없음
    assert set(vis[0]) == set(ViRow.__required_keys__)
    assert isinstance(ticks[0]["ts"], datetime)


def test_parser_adds_quote_sequence_keys_when_asked():
    _, quotes, _ = parse_real_message(_frame(), TDAY, SeqAssigner(), quote_seq=SeqAssigner())
    assert set(quotes[0]) == set(QuoteRow.__required_keys__) | {"qseq", "ticks_before"}


def test_collector_quote_event_rows_are_complete():
    """수집기가 ``recv_ts`` 까지 붙이면 ``QuoteEventRow`` 의 키가 다 찬다."""
    c = KiwoomRealtimeCollector("tok", ["005930"], conn=None, store=False, trade_date=TDAY,
                                log=lambda m: None, quote_events=True)
    c._handle_raw(None, json.dumps(_frame()))
    assert len(c._qevent_buf) == 1
    assert set(c._qevent_buf[0]) == set(QuoteEventRow.__required_keys__)
    assert set(c._tick_buf[0]) == set(TickRow.__required_keys__)
    assert set(c._vi_buf[0]) == set(ViRow.__required_keys__)


def test_rows_are_plain_dicts_at_runtime():
    ticks, _, _ = parse_real_message(_frame(), TDAY, SeqAssigner())
    assert type(ticks[0]) is dict
