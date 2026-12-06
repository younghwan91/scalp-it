"""실시간 행 스키마 — 파싱(``collector.parse_*``) → 버퍼·스풀 → 저장(``store.insert_*``) 경계의 dict 모양.

``TypedDict`` 는 런타임에 **그냥 dict** 다. 이 모듈은 키와 값 타입을 문서·정적 검사용으로 적을 뿐,
핫 패스에 변환·검증을 넣지 않는다(초당 수백 프레임을 받는 경로라 dataclass 로 바꾸지 않는다).
키 목록은 ``store.TICK_COLUMNS`` 등과 ``tests/test_realtime_schemas.py`` 가 맞물려 고정한다.

``ts`` 는 파싱 직후 naive KST ``datetime`` 이다. 다만 DB 순단 뒤 스풀(jsonl, ``default=str``)에서
되살린 행은 ``ts``·``recv_ts`` 가 ISO 문자열이고 ``store._bind_ts`` 가 둘 다 받는다 — 그래서
``datetime | str`` 로 적는다.

``from __future__ import annotations`` 를 쓰지 않는다 — ``TypedDict`` 의 필수/선택 키 판별
(``__required_keys__``)이 실제 타입 객체를 봐야 정확하다.
"""

from datetime import datetime
from typing import Any, TypedDict

__all__ = ["QuoteEventRow", "QuoteRow", "TickRow", "ViRow"]

Timestamp = datetime | str


class TickRow(TypedDict):
    """0B(체결) 한 건 → ``ticks``. ``collector.parse_tick_values`` 가 만든다."""

    code: str
    ts: Timestamp
    seq: int                    # 같은 (code, ts) 안 수신 순서 — PK 일부
    price: int | None           # 부호(전일 대비 방향)를 뗀 체결가
    volume: int | None          # 체결량 절댓값
    side: int | None            # +1 매수 / -1 매도 (FID 15 부호)
    strength: float | None      # 체결강도
    cum_volume: int | None
    best_bid: int | None
    best_ask: int | None
    raw: dict[str, Any]         # FID → 원문 값(store 가 JSON 텍스트로 저장)


class _QuoteBase(TypedDict):
    """0D(호가) 공통 키 — 10호가는 넓은 컬럼(``ask1..10``·``bid1..10``·``askqty``·``bidqty``)."""

    code: str
    ts: Timestamp
    ask1: int | None
    ask2: int | None
    ask3: int | None
    ask4: int | None
    ask5: int | None
    ask6: int | None
    ask7: int | None
    ask8: int | None
    ask9: int | None
    ask10: int | None
    bid1: int | None
    bid2: int | None
    bid3: int | None
    bid4: int | None
    bid5: int | None
    bid6: int | None
    bid7: int | None
    bid8: int | None
    bid9: int | None
    bid10: int | None
    askqty1: int | None
    askqty2: int | None
    askqty3: int | None
    askqty4: int | None
    askqty5: int | None
    askqty6: int | None
    askqty7: int | None
    askqty8: int | None
    askqty9: int | None
    askqty10: int | None
    bidqty1: int | None
    bidqty2: int | None
    bidqty3: int | None
    bidqty4: int | None
    bidqty5: int | None
    bidqty6: int | None
    bidqty7: int | None
    bidqty8: int | None
    bidqty9: int | None
    bidqty10: int | None
    total_ask_qty: int | None
    total_bid_qty: int | None
    vi_flag: int | None         # 늘 None — VI 는 1h 타입으로 따로 온다
    raw: dict[str, Any]


class QuoteRow(_QuoteBase, total=False):
    """0D 한 건 → ``quotes`` (초당 마지막 스냅샷으로 upsert).

    선택 키는 ``quote_events`` 가 켜졌을 때만 붙는다: ``qseq``·``ticks_before`` 는
    ``parse_real_message(quote_seq=...)`` 가, ``recv_ts`` 는 수집기 ``_handle_raw`` 가 붙인다.
    """

    qseq: int                   # 같은 (code, ts) 안 0D 수신 순서
    ticks_before: int           # 이 호가 전에 받은 같은 (code, ts) 틱 수
    recv_ts: Timestamp          # 로컬 수신 시각(마이크로초)


class QuoteEventRow(_QuoteBase):
    """``quote_events`` 에 들어가는 0D 한 건 — :class:`QuoteRow` 와 **같은 dict 객체**이고 선택 키가 다 찼다.

    ``raw``·``vi_flag`` 는 들고 있지만 ``store.insert_quote_events`` 는 쓰지 않는다.
    """

    qseq: int
    ticks_before: int
    recv_ts: Timestamp


class ViRow(TypedDict):
    """1h(VI 발동·해제) 한 건 → ``vi_events``. ``collector.parse_vi_values`` 가 만든다."""

    code: str
    ts: Timestamp               # 발동시각(FID 1223), 없으면 수신 시각
    vi_type: str                # '발동' / '해제' (또는 못 읽은 원문)
    vi_kind: str | None         # '정적' / '동적' / '정적동적'
    base_price: int | None
    trigger_price: int | None
    gap_rate: float | None
    release_time: str | None    # HHMMSS 원문
    raw: dict[str, Any]
