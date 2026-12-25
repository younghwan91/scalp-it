"""키움 WebSocket 실시간 데몬 — 0B(체결)·0D(호가) 를 받아 배치 저장한다.

프로토콜(20번 문서 실측):

1. connect ``wss://api.kiwoom.com:10000/api/dostk/websocket``
2. ``{"trnm":"LOGIN","token":"<기존 REST 토큰>"}`` → ``return_code=0``
3. ``{"trnm":"REG","grp_no":..,"refresh":"1","data":[{"item":[...],"type":["0B","0D"]}]}``
4. 장중 ``{"trnm":"REAL","data":[{"type":"0B","item":"005930","values":{"<FID>":..}}]}`` push
5. 키움이 ``{"trnm":"PING"}`` 을 보내면 그대로 되돌려줘야 연결이 유지된다.

한 커넥션 등록 한도 ≈ 100 건(종목×type). 0B+0D 면 종목당 2 건이라 커넥션당 ~50
종목, **0B+0D+1h(VI) 면 종목당 3 건이라 커넥션당 ~33종목**. 종목이 많으면 커넥션을
쪼갠다. 끊기면 재연결하고 **재REG** 한다.

.. warning::
   키움 WebSocket 은 **App key 당 동시 세션 1개**만 허용한다(장중 실측: 두 번째
   접속 시 ``SYSTEM R10001 "동일한 App key 로 접속 … 기존 세션은 종료"``). 같은
   키로 커넥션을 여러 개 열면 서로 kick·재연결을 반복하며 **thrash** 하고
   ``105110 (LOGIN 요청 건수 초과)`` 가 뜬다. 다커넥션이 필요하면 **App key 를
   커넥션 수만큼** 두거나, 한 커넥션에 담기는 종목 수(≤33, 3 type)로 줄여야 한다.

**FID 매핑은 표준값**(20번 문서)이고 장중 REAL 프레임으로 최종 대조해야 한다. 그
대비로 원문 ``values`` 를 ``raw`` 에 통째 저장한다 — 오매핑이어도 복구 가능하다.

파싱 함수(:func:`parse_real_message` 등)는 I/O 와 분리돼 있어 mock 프레임으로 단위
테스트한다. WebSocket 연결은 :meth:`KiwoomRealtimeCollector.run` 이 담당한다.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from typing import Any, ClassVar

from ..settings import CollectorSettings, DatabaseSettings
from .logutil import log_line
from .schemas import QuoteEventRow, QuoteRow, TickRow, ViRow

WS_URL = "wss://api.kiwoom.com:10000/api/dostk/websocket"
WS_URL_MOCK = "wss://mockapi.kiwoom.com:10000/api/dostk/websocket"

REG_LIMIT = 100  # 커넥션당 등록(종목×type) 한도 실측치

# ---- 수집 루프 상수 (값은 옮기기 전 리터럴 그대로. 설계: docs/design/typed-config-and-schemas.md)
#: flush 주기 기본값(초). 생성자 ``flush_interval`` 기본값이다.
DEFAULT_FLUSH_INTERVAL_S = 1.5
#: flush 주기 하한(초) — 더 짧게 주면 이 값으로 올린다.
_MIN_FLUSH_INTERVAL_S = 0.2
#: 재연결 백오프 상한 기본값(초). 시세 피드에서 백오프 1초는 결측 1초다(test_collector_reconnect).
DEFAULT_MAX_BACKOFF_S = 5.0
#: 재연결 백오프 시작값(초). 실패마다 2배, 붙으면 이 값으로 되돌린다.
_INITIAL_BACKOFF_S = 1.0
#: WS 핸드셰이크 타임아웃(초) — websockets 기본 10초를 그대로 쓰지 않는다(2026-10-02).
WS_OPEN_TIMEOUT_S = 5.0
#: LOGIN·REG 응답을 기다리는 시한(초). 사이에 온 PING 은 되돌려주며 계속 기다린다.
HANDSHAKE_REPLY_TIMEOUT_S = 10.0
#: 수집기 DB 커넥션에만 거는 statement_timeout(밀리초). 서버 쪽 락 대기에 걸린 insert 가 DB 스레드를
#: 영영 붙잡지 않고 실패(→ 스풀·재연결)로 끝나게 한다. adapters.db.connect 는 연구 스크립트도 써서 거기엔 안 건다.
DB_STATEMENT_TIMEOUT_MS = 30_000
#: 종료 flush 상한(초). 넘기면 남은 버퍼를 스풀에 남기고 나간다(_emergency_spool).
FINAL_FLUSH_TIMEOUT_S = 60.0
#: 진행 중 flush 가 flush 주기의 이 배수보다 오래 걸리면 한 번 경보를 찍는다.
_FLUSH_STALL_WARN_INTERVALS = 3
#: 제어 프레임(SYSTEM 등) 로그 한 줄의 최대 길이.
_CONTROL_LOG_MAXLEN = 300
#: 커넥션별 응답 대기(장중 REG·REMOVE) 상한 — 응답이 유실돼도 대기열이 끝없이 자라지 않게 한다.
_PENDING_REPLY_MAXLEN = 64

# --------------------------------------------------------------- FID 매핑(표준값)

# 0B 주식체결
FID_TRADE_TIME = "20"      # 체결시각 HHMMSS
FID_PRICE = "10"           # 현재가(체결가) — 부호는 전일대비 방향, 뗀다
FID_TRADE_QTY = "15"       # 체결량 — 부호 = 매수(+)/매도(-)
FID_ACC_QTY = "13"         # 누적거래량
FID_STRENGTH = "228"       # 체결강도
FID_BEST_ASK = "27"        # 최우선매도호가
FID_BEST_BID = "28"        # 최우선매수호가

# 0D 주식호가잔량
FID_QUOTE_TIME = "21"      # 호가시각 HHMMSS
FID_ASK_PX = [str(f) for f in range(41, 51)]    # 매도호가 1..10
FID_BID_PX = [str(f) for f in range(51, 61)]    # 매수호가 1..10
FID_ASK_QTY = [str(f) for f in range(61, 71)]   # 매도잔량 1..10
FID_BID_QTY = [str(f) for f in range(71, 81)]   # 매수잔량 1..10
FID_TOT_ASK_QTY = "121"    # 총매도잔량
FID_TOT_BID_QTY = "125"    # 총매수잔량

TYPE_TRADE = "0B"
TYPE_QUOTE = "0D"
TYPE_VI = "1h"             # VI(변동성완화장치) 발동/해제

# 1h VI발동/해제 — FID 매핑은 키움 문서(koapy realtype ``1h`` = "VI발동/해제") 기준.
# **장중 REAL 프레임으로 아직 최종 대조하지 못했다**(VI 는 드문 이벤트라 프로브에서
# 안 잡힘). REG(1h) return_code=0 로 타입 수용은 확인. 원문은 ``raw`` 에 통째 보존해
# 오매핑이어도 되살린다. csv 확정 = koapy fid.csv 에 이름이 있는 FID, 추측 = 90xx 계열.
FID_VI_CODE = "9001"          # 종목코드 (csv 확정)
FID_VI_KIND = "9068"         # VI발동구분(발동/해제) — 추측(90xx, csv 미수록)
FID_VI_APPLY = "1225"        # VI적용구분(정적/동적/정적&동적) (csv 확정)
FID_VI_TRIGGER_PRICE = "1221"  # 발동가격 (csv 확정)
FID_VI_TRIGGER_TIME = "1223"   # 매매체결처리시각=발동시각 HHMMSS (csv 확정)
FID_VI_RELEASE_TIME = "1224"   # VI해제시각 HHMMSS (csv 확정)
FID_VI_BASE_STATIC = "1236"    # 정적기준가격 (csv 확정)
FID_VI_BASE_DYNAMIC = "1237"   # 동적기준가격 (csv 확정)
FID_VI_GAP_STATIC = "1238"     # 정적괴리율 (csv 확정)
FID_VI_GAP_DYNAMIC = "1239"    # 동적괴리율 (csv 확정)

#: 프로세스마다 처음 받은 1h 아이템 몇 건을 원문 그대로 로그에 남긴다 — 위 FID 를
#: 실측으로 대조할 유일한 근거다(2026-10-12 1h 구독을 켜며 추가). 파서가 버리는 모양
#: (item 이 비었거나 values 가 dict 가 아님)도 그대로 찍히도록 파싱 **전**에 덤프한다.
#: 상한을 둬서 VI 가 몰리는 날에도 로그가 불어나지 않는다. FID 확정 뒤엔 0 으로.
VI_RAW_DUMP_LIMIT = 3
_VI_RAW_DUMP_MAXLEN = 2000


# --------------------------------------------------------------- 파싱 헬퍼


def _clean(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _abs_int(value: Any) -> int | None:
    """부호 붙은 값을 절댓값 정수로. 부호는 방향 표시라 뗀다. 빈 값은 None."""
    text = _clean(value).lstrip("+-")
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _signed_int(value: Any) -> tuple[int | None, int | None]:
    """체결량처럼 부호가 **의미 있는** 값. (절댓값, 부호+1/-1) 을 준다.

    부호 없이 오면(예: 상승 체결을 +로 안 붙이는 경우) 기본 +1 로 본다.
    """
    text = _clean(value)
    if not text.lstrip("+-"):
        return None, None
    sign = -1 if text.startswith("-") else 1
    return _abs_int(text), sign


def _to_float(value: Any) -> float | None:
    text = _clean(value)
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_hhmmss(value: Any, trade_date: date) -> datetime | None:
    """``HHMMSS`` (또는 ``HHMMSSmmm``) 를 그날 날짜와 합쳐 naive datetime 으로.

    키움 시각은 KST 이고 DB ``timestamp`` 도 tz 없는 KST 라 naive 로 둔다.
    """
    text = _clean(value)
    if not text.isdigit() or len(text) < 6:
        return None
    hh, mm, ss = int(text[0:2]), int(text[2:4]), int(text[4:6])
    if hh > 23 or mm > 59 or ss > 59:
        return None
    # KST naive — DB timestamp 도 tz 없는 KST 라 프로젝트 표준을 따른다.
    return datetime(trade_date.year, trade_date.month, trade_date.day, hh, mm, ss)  # noqa: DTZ001


class SeqAssigner:
    """같은 ``(code, ts)`` 초 안에서 수신 순서대로 ``seq`` 를 매긴다.

    틱 PK 가 ``(code, ts, seq)`` 라 같은 초에 여러 체결이 오면 구분자가 필요하다.
    ts 가 바뀌면 그 종목의 카운터를 0 부터 다시 센다.
    """

    def __init__(self) -> None:
        self._last: dict[str, datetime] = {}
        self._seq: dict[str, int] = {}

    def next(self, code: str, ts: datetime) -> int:
        if self._last.get(code) != ts:
            self._last[code] = ts
            self._seq[code] = 0
        else:
            self._seq[code] += 1
        return self._seq[code]

    def count(self, code: str, ts: datetime) -> int:
        """이 종목의 ``ts`` 초에 지금까지 매긴 번호 수(= 그 초에 받은 건수). 없으면 0."""
        if self._last.get(code) != ts:
            return 0
        return self._seq[code] + 1


# --------------------------------------------------------------- 프레임 파싱


def parse_tick_values(
    code: str, values: dict, trade_date: date, seq_assigner: SeqAssigner
) -> TickRow | None:
    """0B ``values`` 한 건을 ``ticks`` 행으로. 체결시각을 못 읽으면 None."""
    ts = _parse_hhmmss(values.get(FID_TRADE_TIME), trade_date)
    if ts is None:
        return None
    qty, side = _signed_int(values.get(FID_TRADE_QTY))
    return {
        "code": code,
        "ts": ts,
        "seq": seq_assigner.next(code, ts),
        "price": _abs_int(values.get(FID_PRICE)),
        "volume": qty,
        "side": side,
        "strength": _to_float(values.get(FID_STRENGTH)),
        "cum_volume": _abs_int(values.get(FID_ACC_QTY)),
        "best_bid": _abs_int(values.get(FID_BEST_BID)),
        "best_ask": _abs_int(values.get(FID_BEST_ASK)),
        "raw": values,
    }


def parse_quote_values(code: str, values: dict, trade_date: date) -> QuoteRow | None:
    """0D ``values`` 한 건을 ``quotes`` 행으로. 호가시각을 못 읽으면 None."""
    ts = _parse_hhmmss(values.get(FID_QUOTE_TIME), trade_date)
    if ts is None:
        return None
    row: dict[str, Any] = {"code": code, "ts": ts, "raw": values}
    for i in range(10):
        row[f"ask{i + 1}"] = _abs_int(values.get(FID_ASK_PX[i]))
        row[f"bid{i + 1}"] = _abs_int(values.get(FID_BID_PX[i]))
        row[f"askqty{i + 1}"] = _abs_int(values.get(FID_ASK_QTY[i]))
        row[f"bidqty{i + 1}"] = _abs_int(values.get(FID_BID_QTY[i]))
    row["total_ask_qty"] = _abs_int(values.get(FID_TOT_ASK_QTY))
    row["total_bid_qty"] = _abs_int(values.get(FID_TOT_BID_QTY))
    row["vi_flag"] = None  # VI 는 1h 타입. 0D 에 실려 오면 장중 확인 후 매핑.
    return row


def _vi_type(value: Any) -> str:
    """FID 9068(VI발동구분) → '발동'/'해제'. 인코딩 미확인이라 방어적으로 매핑한다.

    값이 비면 대부분의 프레임이 발동이므로 '발동' 으로 본다(raw 로 되살릴 수 있다).
    """
    text = _clean(value)
    if not text:
        return "발동"
    if "해제" in text or text == "2":
        return "해제"
    if "발동" in text or text == "1":
        return "발동"
    return text


def _vi_kind(value: Any) -> str | None:
    """FID 1225(VI적용구분) → '정적'/'동적'/'정적동적'. 못 읽으면 원문 그대로."""
    text = _clean(value)
    if not text:
        return None
    mapping = {"1": "정적", "2": "동적", "3": "정적동적"}
    if text in mapping:
        return mapping[text]
    has_static = "정적" in text
    has_dynamic = "동적" in text
    if has_static and has_dynamic:
        return "정적동적"
    if has_static:
        return "정적"
    if has_dynamic:
        return "동적"
    return text


def _first_int(*values: Any) -> int | None:
    for v in values:
        got = _abs_int(v)
        if got is not None:
            return got
    return None


def parse_vi_values(
    code: str, values: dict, trade_date: date, received_at: datetime | None = None
) -> ViRow | None:
    """1h ``values`` 한 건을 ``vi_events`` 행으로.

    발동시각(FID 1223)을 못 읽으면 ``received_at`` (수신 시각)으로 대체한다. 둘 다
    없으면 None. 원문은 ``raw`` 에 통째 보존한다(FID 미확정 대비).
    """
    ts = _parse_hhmmss(values.get(FID_VI_TRIGGER_TIME), trade_date)
    if ts is None:
        ts = received_at
    if ts is None:
        return None
    release_raw = _clean(values.get(FID_VI_RELEASE_TIME))
    return {
        "code": code,
        "ts": ts,
        "vi_type": _vi_type(values.get(FID_VI_KIND)),
        "vi_kind": _vi_kind(values.get(FID_VI_APPLY)),
        "base_price": _first_int(
            values.get(FID_VI_BASE_STATIC), values.get(FID_VI_BASE_DYNAMIC)
        ),
        "trigger_price": _abs_int(values.get(FID_VI_TRIGGER_PRICE)),
        "gap_rate": _to_float(values.get(FID_VI_GAP_STATIC))
        if _to_float(values.get(FID_VI_GAP_STATIC)) is not None
        else _to_float(values.get(FID_VI_GAP_DYNAMIC)),
        "release_time": release_raw or None,
        "raw": values,
    }


def parse_real_message(
    message: Any,
    trade_date: date,
    seq_assigner: SeqAssigner,
    received_at: datetime | None = None,
    quote_seq: SeqAssigner | None = None,
) -> tuple[list[TickRow], list[QuoteRow], list[ViRow]]:
    """REAL 프레임(문자열 또는 dict)을 ``(ticks, quotes, vi_events)`` 로 파싱한다.

    REAL 이 아니거나 data 가 없으면 빈 세 리스트. 알 수 없는 type 은 무시한다.
    ``received_at`` 은 VI 발동시각 FID 결손 시 대체할 수신 시각이다.

    ``quote_seq`` 를 주면 호가 행마다 ``qseq``(같은 초 0D 수신 순서)와 ``ticks_before``
    (그 전에 받은 같은 초 틱 수)를 붙인다 — ``quote_events`` 가 초 안 선후를 복원하는
    열쇠다. 프레임 안 item 순서대로 틱 ``seq`` 와 함께 매기므로 선후가 정확하다.
    """
    msg = json.loads(message) if isinstance(message, (str, bytes)) else message
    if not isinstance(msg, dict) or msg.get("trnm") != "REAL":
        return [], [], []
    ticks: list[TickRow] = []
    quotes: list[QuoteRow] = []
    vis: list[ViRow] = []
    for item in msg.get("data") or []:
        if not isinstance(item, dict):
            continue
        code = _clean(item.get("item"))
        values = item.get("values")
        if not code or not isinstance(values, dict):
            continue
        rtype = _clean(item.get("type"))
        if rtype == TYPE_TRADE:
            row = parse_tick_values(code, values, trade_date, seq_assigner)
            if row is not None:
                ticks.append(row)
        elif rtype == TYPE_QUOTE:
            row = parse_quote_values(code, values, trade_date)
            if row is not None:
                if quote_seq is not None:
                    row["qseq"] = quote_seq.next(code, row["ts"])
                    row["ticks_before"] = seq_assigner.count(code, row["ts"])
                quotes.append(row)
        elif rtype == TYPE_VI:
            row = parse_vi_values(code, values, trade_date, received_at)
            if row is not None:
                vis.append(row)
    return ticks, quotes, vis


# --------------------------------------------------------------- 메시지 빌더


def chunk_codes(codes: Sequence[str], per_conn: int) -> list[list[str]]:
    """종목을 커넥션당 최대 ``per_conn`` 개로 쪼갠다(중복 제거·순서 보존)."""
    seen: set[str] = set()
    uniq: list[str] = []
    for c in codes:
        c = _clean(c)
        if c and c not in seen:
            seen.add(c)
            uniq.append(c)
    per_conn = max(1, int(per_conn))
    return [uniq[i : i + per_conn] for i in range(0, len(uniq), per_conn)]


def codes_per_connection(types: Sequence[str], *, reg_limit: int = REG_LIMIT) -> int:
    """type 개수로 커넥션당 종목 수를 계산한다(0B+0D → 50)."""
    n = max(1, len(types))
    return max(1, reg_limit // n)


def build_login_message(token: str) -> dict:
    return {"trnm": "LOGIN", "token": token}


def build_reg_message(
    codes: Sequence[str], types: Sequence[str], grp_no: str, *, refresh: str = "1"
) -> dict:
    return {
        "trnm": "REG",
        "grp_no": str(grp_no),
        "refresh": str(refresh),
        "data": [{"item": list(codes), "type": list(types)}],
    }


def build_remove_message(
    codes: Sequence[str], types: Sequence[str], grp_no: str
) -> dict:
    """구독 해제 메시지. ``REG`` 와 모양이 같고 ``trnm`` 만 다르다.

    자리를 비우는 용도다 — 커넥션당 등록 한도(:data:`REG_LIMIT`)가 있어서, 장중에
    시장 전체를 훑어 새 대장을 붙이려면 식은 종목을 내려야 한다. 해제를 못 하면
    자리가 차는 순간부터 그날 나머지 대장을 영영 못 본다.
    """
    return {
        "trnm": "REMOVE",
        "grp_no": str(grp_no),
        "refresh": "0",
        "data": [{"item": list(codes), "type": list(types)}],
    }


def quote_levels(row: Mapping[str, Any]) -> tuple[list[tuple[float, float]],
                                                  list[tuple[float, float]]]:
    """0D 행 → ``(bids, asks)`` — 각 원소가 ``(가격, 잔량)``, 1호가부터.

    만쥬 §4-1 이 **최우선**이라 한 호가 두께 필터(`max_roundtrip_bp`)의 유일한 입력이다.
    2026-08-26 까지 CLI 가 `on_quote(code, ts, bid1)` 로 **가격 하나만** 넘겨서 감지기
    호가창이 프로덕션에서 늘 비어 있었고, 그래서 그 필터가 입력 없음 → 무조건 통과로
    돌았다. cron 플래그는 켜져 있는데 아무것도 안 거르는 상태였다.

    가격이나 잔량이 없거나 0 인 단은 버린다 — 없는 물량을 소진 계산에 넣으면 왕복
    충격이 실제보다 낙관적으로 나온다.
    """
    bids: list[tuple[float, float]] = []
    asks: list[tuple[float, float]] = []
    for i in range(1, 11):
        for key, qkey, out in (("bid", "bidqty", bids), ("ask", "askqty", asks)):
            px, qty = row.get(f"{key}{i}"), row.get(f"{qkey}{i}")
            if px and qty:
                out.append((float(px), float(qty)))
    return bids, asks


def plan_additions(
    subscribed: Sequence[str], wanted: Sequence[str], types: Sequence[str],
    *, reg_limit: int = REG_LIMIT,
) -> tuple[list[str], list[str]]:
    """장중에 더 구독할 종목을 한도 안에서 고른다 → ``(추가할 것, 거절된 것)``.

    만쥬 §6("돌발 뉴스가 나오면 즉각 관련 종목 매수")을 하려면 장전 유니버스에 없던
    종목을 **장중에** 구독해야 한다. 그런데 등록 한도(커넥션당 종목×type ≈ 100)를
    넘기면 수집기가 커넥션을 쪼개고, 같은 App key 로 둘을 열면 서로 kick 한다 —
    2026-08-24 에 80종목을 넣었다가 **30종목이 10:58 에 끊겨** 하루의 3분의 2를 잃었다.

    그래서 조용히 넘기지 않고 **거절 목록을 돌려준다**. 호출부가 그걸 남겨야 나중에
    "자리가 없어서 못 봤다"를 셀 수 있다.
    """
    have = list(dict.fromkeys(str(c) for c in subscribed))
    room = max(0, codes_per_connection(types, reg_limit=reg_limit) - len(have))
    seen = set(have)
    ok: list[str] = []
    rejected: list[str] = []
    for code in dict.fromkeys(str(c) for c in wanted):
        if code in seen:
            continue
        seen.add(code)
        if len(ok) < room:
            ok.append(code)
        else:
            rejected.append(code)
    return ok, rejected


class _LoopLock:
    """지금 도는 이벤트 루프에 묶인 ``asyncio.Lock`` — 루프 안에서 처음 쓸 때 만든다.

    수집기는 루프 밖(``run_live``)에서 만들어지고 ``asyncio.run`` 안에서 쓰인다. 락이
    한 번 경합하면 그 루프에 묶이므로, 루프가 바뀌면(테스트의 ``asyncio.run`` 반복 등)
    새로 만든다. 한 스레드에서 두 루프가 동시에 돌 수는 없어 교체가 보유 중인 락을 깨지 않는다.
    """

    def __init__(self) -> None:
        self._lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def get(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._loop is not loop:
            self._lock = asyncio.Lock()
            self._loop = loop
        return self._lock


#: 행 내용 탓에 몇 번을 다시 넣어도 똑같이 실패하는 SQLSTATE 계열 — 22 데이터 예외, 23 제약 위반,
#: 42 문법·스키마(없는 컬럼 등). 08(연결)·53(자원)·57(관리자 종료) 같은 나머지는 순단으로 본다.
_POISON_SQLSTATE_CLASSES = ("22", "23", "42")


def _is_poison_error(exc: BaseException) -> bool:
    """insert 예외가 **결정적**(같은 행이면 매번 실패)인가 — 그러면 재연결·재시도가 아니라 격리 대상이다.

    순단(OperationalError·InterfaceError·끊긴 소켓)은 False — 기존대로 보존·스풀·재연결한다.
    psycopg2 는 지연·선택 임포트한다(테스트·sqlite 전용 환경엔 없을 수 있다). sqlite3 예외도 같은 계열로 본다.
    """
    code = getattr(exc, "pgcode", None) or getattr(exc, "sqlstate", None)
    if isinstance(code, str) and len(code) >= 2:
        return code[:2] in _POISON_SQLSTATE_CLASSES
    # 행을 SQL 인자로 바꾸는 단계(store 의 int()·row["seq"] 등)에서 난 오류 — 스풀에서 되살린 이상한 행.
    if isinstance(exc, (KeyError, ValueError, TypeError)):
        return True
    if isinstance(exc, sqlite3.ProgrammingError) and "closed" in str(exc).lower():
        return False   # "Cannot operate on a closed database" — 커넥션 문제다
    if isinstance(exc, (sqlite3.DataError, sqlite3.IntegrityError, sqlite3.ProgrammingError)):
        return True
    try:
        import psycopg2
    except ImportError:
        return False
    return isinstance(exc, (psycopg2.DataError, psycopg2.IntegrityError, psycopg2.ProgrammingError))


# --------------------------------------------------------------- 데몬


class KiwoomRealtimeCollector:
    """LOGIN→REG→listen→파싱→배치 insert. 재연결·재REG·graceful flush."""

    def __init__(
        self,
        token: str,
        codes: Sequence[str],
        *,
        conn: Any = None,
        dsn: str | None = None,
        types: Sequence[str] = (TYPE_TRADE, TYPE_QUOTE),
        url: str = WS_URL,
        per_conn: int | None = None,
        flush_interval: float = DEFAULT_FLUSH_INTERVAL_S,
        store: bool = True,
        trade_date: date | None = None,
        on_frame: Callable[[dict], None] | None = None,
        reg_limit: int = REG_LIMIT,
        max_backoff: float = DEFAULT_MAX_BACKOFF_S,
        log: Callable[[str], None] | None = None,
        spool_dir: str | Path | None = None,
        quote_events: bool | None = None,
    ) -> None:
        self._token = token
        self._types = list(types)
        self._url = url
        self._conn = conn
        self._dsn = dsn  # DB 순단 시 재연결용
        self._store = store
        self._flush_interval = max(_MIN_FLUSH_INTERVAL_S, float(flush_interval))
        self._trade_date = trade_date or date.today()  # noqa: DTZ011 — KST naive, 프로젝트 표준
        self._on_frame = on_frame
        self._max_backoff = max_backoff
        # 운영 로그엔 시각 접두(A-13) — 끊김·insert 실패가 언제였는지 로그만으로 안다.
        self._log = log or log_line

        self._reg_limit = int(reg_limit)   # 장중 추가(add_codes)가 한도를 알아야 한다
        if per_conn is None:
            per_conn = codes_per_connection(types, reg_limit=reg_limit)
        # 빈 목록이어도 커넥션 하나는 연다 — 듀얼키 B 는 장전 유니버스가 정원보다
        # 작으면 빈 손으로 시작하는데, 커넥션이 0개면 LOGIN 이 없어 장중 추가가
        # 전부 조용히 거절된다(09-07~10 정원 100 이라 믿었는데 실제 50).
        self._groups = chunk_codes(codes, per_conn) or [[]]

        self._seq = SeqAssigner()
        # quote_events — 0D 수신 전부(초당 마지막만 남기는 quotes 와 별개). 부가 수집이라
        # 실패가 틱·호가 경로에 번지지 않게 격리한다(_flush_quote_events). 끄려면
        # SCALP_QUOTE_EVENTS=0 — 코드 되돌림 없이 다음 런처부터.
        if quote_events is None:
            quote_events = CollectorSettings.from_env().quote_events
        self._quote_events_on = bool(quote_events)
        self._qseq = SeqAssigner()
        self._qevent_buf: list[QuoteEventRow] = []
        self._qevent_failures = 0
        self._tick_buf: list[TickRow] = []
        self._quote_buf: list[QuoteRow] = []
        self._vi_buf: list[ViRow] = []
        self._stop = asyncio.Event()

        # DB 순단이 "프로세스 생존 중"이면 위 버퍼 재시도로 충분하지만, 그동안
        # 프로세스 자체가 죽으면(재시작·OOM·서버 재부팅) 메모리 버퍼는 통째로
        # 사라진다 — 틱은 그 순간 못 받으면 영영 복구 불가능이라 이 손실은
        # 특히 위험하다(2026-09-11, DB 를 이 수집기와 다른 호스트로 옮기기 전
        # 선행 조건). spool_dir 를 주면 flush 실패마다 그 시점 버퍼를 통째로
        # 디스크에 미러링하고, 다음 프로세스가 뜰 때 그걸 읽어 버퍼로 되살린다.
        self._spool_dir = Path(spool_dir) if spool_dir else None
        # 버퍼마다 "앞에서부터 몇 행이 이미 spool 파일에 있나" — 실패 때 새 꼬리만 append 한다(_write_spool).
        self._spooled: dict[str, int] = {}
        # 스풀 파일 조작(DB 스레드)과 종료 시 비상 스풀(루프 스레드, _emergency_spool)이 겹치지 않게 한다.
        # 비상 스풀 뒤에는 fenced 가 켜져 DB 스레드가 파일을 더 건드리지 않는다.
        self._spool_lock = threading.Lock()
        self._spool_fenced = False
        if self._spool_dir:
            self._load_spool()

        # DB I/O(insert·스풀·재연결)는 루프 밖 전용 스레드 하나에서 돈다(#25, audit P10) — 느린 DB 가
        # 프레임 수신·PING 응답을 막지 않게. 스레드가 하나뿐이고 flush 도 한 번에 하나라 `_conn` 을
        # 두 스레드가 동시에 쓰는 일은 없다. sqlite 커넥션은 만든 스레드 밖에서 쓰면 거부하므로
        # (check_same_thread) 처음 받은 커넥션이 sqlite 면 예전처럼 루프 스레드에서 바로 쓴다 —
        # 로컬 파일이라 네트워크 지연도 없다. 한 번 정한 방식은 바꾸지 않는다(재연결로 만든 커넥션도
        # 같은 스레드에서 쓰이게).
        self._offload_db = not isinstance(conn, sqlite3.Connection)
        self._db_pool: ThreadPoolExecutor | None = None
        # 진행 중인 flush(루프 스레드의 future). None 이 아니면 다음 flush 는 그것이 끝나고
        # 결과가 버퍼에 반영될 때까지 기다린다(single-flight).
        self._flush_pending: asyncio.Future | None = None
        self._flush_started = 0.0        # 진행 중 flush 를 시작한 monotonic 시각(지연 경보용)
        self._stall_warned = False       # 그 flush 에 지연 경보를 이미 찍었나
        # statement_timeout 을 건 커넥션 — 바뀌면(재연결·테스트 교체) 다음 flush 가 다시 건다.
        self._prepared_conn: Any = None
        self._own_conn = False   # _conn 을 이 수집기가 만들었나(재연결) — 그러면 바꿀 때·끝날 때 닫는다

        # 통계
        self.frames_seen = 0
        self.ticks_stored = 0
        self.quotes_stored = 0
        self.quote_events_stored = 0
        self.vi_stored = 0
        self.vi_raw_dumped = 0   # VI_RAW_DUMP_LIMIT 까지 찍은 1h 원문 수
        self.reconnects = 0
        # 장중 구독 추가(만쥬 §6)용 — grp_no → (소켓, 그 커넥션의 종목 목록).
        self._live_ws: dict[str, tuple[Any, list[str]]] = {}
        self._handshaking: set[str] = set()   # LOGIN·REG 응답을 기다리는 커넥션(grp_no)
        self.added_codes: list[str] = []      # 장중에 붙인 종목(집계·복기용)
        self.rejected_codes: list[str] = []   # 못 붙인 종목(자리 없음·전송 실패·키움 REG 거절)
        self.removed_codes: list[str] = []    # 자리를 비우려 내린 종목
        # 장중 REG·REMOVE 에 키움이 return_code≠0 으로 답한 횟수(짝 없는 응답 포함).
        self.reg_rejections = 0
        # grp_no → 응답을 기다리는 장중 (trnm, 배치) FIFO. 키움 응답엔 종목 목록·grp_no 가 없지만 요청마다
        # 하나씩 순서대로 온다(실서버 스모크: docs/research/kiwoom-ws-reg-reply-smoke-2026-12-08.md).
        # 그래서 같은 trnm 의 가장 오래된 대기 항목과 짝짓는다. 거절된 REG 배치는 have·added_codes 에서 되돌린다.
        self._pending_replies: dict[str, deque[tuple[str, list[str]]]] = {}
        # 장중 add_codes·remove_codes 직렬화(audit A-11). 대장스캔·수집채움·돌발재료 태스크가 따로
        # 부르는데, 빈자리 계산과 have 반영 사이에 `await ws.send` 가 있어 둘이 같은 빈자리를 보고
        # 둘 다 REG 하면 등록 한도를 넘는다. 정원은 App key(이 인스턴스)마다라 락도 인스턴스마다 둔다.
        self._sub_lock = _LoopLock()
        # PING 응답 태스크 — 참조를 들고 있어야 GC 되지 않고, 실패도 회수된다.
        self._bg_tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------- 공개 API

    @property
    def n_connections(self) -> int:
        return len(self._groups)

    def stop(self) -> None:
        self._stop.set()

    async def run(self, duration: float | None = None) -> None:
        """모든 커넥션 태스크 + flush 태스크를 띄운다. ``duration`` 초 뒤 종료.

        ``duration`` 이 None 이면 :meth:`stop` 이 호출될 때까지 돈다.
        """
        tasks = [asyncio.create_task(self._connection_loop(i, g))
                 for i, g in enumerate(self._groups)]
        flusher = asyncio.create_task(self._flush_loop())
        try:
            if duration is not None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=duration)
            else:
                await self._stop.wait()
        finally:
            self._stop.set()
            for t in tasks:
                t.cancel()
            flusher.cancel()
            for t in [*tasks, flusher]:
                with contextlib.suppress(asyncio.CancelledError):
                    await t
            # graceful: 남은 버퍼를 마저 쓴다. 취소된 flusher 의 I/O 가 아직 돌고 있으면 그것이 끝나고
            # 반영될 때까지 기다린 뒤 새로 flush 하므로, 연결 태스크가 멈춘 지금 버퍼 전부가 대상이다.
            # 상한을 둔다 — DB 가 걸려 있으면 영영 안 끝난다. 넘기면 버퍼 전부를 스풀에 남기고 나간다.
            try:
                await asyncio.wait_for(self._flush_async(), timeout=FINAL_FLUSH_TIMEOUT_S)
            except asyncio.TimeoutError:
                self._emergency_spool(f"종료 flush 가 {FINAL_FLUSH_TIMEOUT_S:.0f}초 안에 안 끝남")
            self._shutdown_db_pool()
            self._log(
                f"종료 · 프레임 {self.frames_seen:,} · 틱 {self.ticks_stored:,} · "
                f"호가 {self.quotes_stored:,} · 호가이벤트 {self.quote_events_stored:,} · "
                f"VI {self.vi_stored:,} · "
                f"재연결 {self.reconnects}"
            )

    # ------------------------------------------------------------- 내부

    async def _connect(self):
        """websockets 로 연결한다. 지연 임포트라 파싱 테스트는 websockets 불필요."""
        import websockets

        # ping_interval=None: 키움 WS 는 자체 PING(trnm) 을 쓴다 — 라이브러리 핑을 켜면 끊긴다.
        # open_timeout: 기본 10초를 그대로 쓰면 죽은 엔드포인트에 매번 10초를 버린다.
        #   2026-10-02 에 핸드셰이크 타임아웃 27회 + 백오프 30초가 겹쳐 2~7분 공백이 85개 생겼다.
        return await websockets.connect(self._url, ping_interval=None, max_size=None,
                                        open_timeout=WS_OPEN_TIMEOUT_S)

    async def _connection_loop(self, idx: int, codes: list[str]) -> None:
        grp_no = str(idx + 1)
        backoff = _INITIAL_BACKOFF_S
        while not self._stop.is_set():
            try:
                ws = await self._connect()
            except Exception as exc:  # noqa: BLE001
                self._log(f"[conn{grp_no}] 연결 실패: {exc} — {backoff:.0f}s 후 재시도")
                await self._sleep_or_stop(backoff)
                backoff = min(self._max_backoff, backoff * 2)
                continue
            try:
                async with ws:
                    self._handshaking.add(grp_no)
                    try:
                        await self._login_and_reg(ws, grp_no, codes)
                    finally:
                        self._handshaking.discard(grp_no)
                    backoff = _INITIAL_BACKOFF_S  # 성공적으로 붙었으면 백오프 리셋
                    # 장중 추가(만쥬 §6)를 보내려면 살아 있는 소켓이 필요하다.
                    self._live_ws[grp_no] = (ws, codes)
                    self._pending_replies[grp_no] = deque(maxlen=_PENDING_REPLY_MAXLEN)
                    await self._listen(ws)
                    # 서버의 정상 close(1000·1001)는 `async for` 를 예외 없이 끝낸다. 예전엔 여기서 곧장
                    # 루프 맨 위로 돌아가 로그·백오프·재연결 집계 없이 즉시 재접속했다 — 같은 키로 밀려난
                    # 두 프로세스가 서로를 무한히 밀어내는 tight loop 다(audit A-03). 끊김으로 다룬다.
                    if not self._stop.is_set():
                        raise ConnectionError(
                            f"서버가 연결을 닫음(code={getattr(ws, 'close_code', None)}, "
                            f"reason={getattr(ws, 'close_reason', None)!r})")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — 어떤 끊김도 재연결로 흡수
                if self._stop.is_set():
                    break
                # 죽은 소켓을 남기면 백오프 동안 장중 추가가 거기로 send 한다(A-15). 비우면 add_codes 가
                # "소켓 미연결"로 거절·기록한다. 종목 목록(codes)은 이 루프가 들고 있어 재REG 에 그대로 쓴다.
                self._live_ws.pop(grp_no, None)
                # 끊긴 소켓에 보낸 요청의 응답은 오지 않는다 — 남겨 두면 새 소켓의 응답과 어긋나게 짝지어진다.
                self._pending_replies.pop(grp_no, None)
                self.reconnects += 1
                self._log(f"[conn{grp_no}] 끊김: {exc} — {backoff:.0f}s 후 재연결·재REG")
                await self._sleep_or_stop(backoff)
                backoff = min(self._max_backoff, backoff * 2)

    @property
    def subscribed_codes(self) -> list[str]:
        """이 수집기가 등록한 종목 — 장중에 붙고 떨어진 결과가 반영된 값이다.

        수집 슬롯 채우기가 "자리가 남았나"를, 듀얼키가 "저쪽에 이미 있나"를 판단하는 근거다.
        **재연결 중에도 비우지 않는다** — 재연결 루프가 같은 목록을 그대로 다시 REG 하므로 자리는
        계속 차 있다. 빈 목록을 주면 듀얼키가 같은 종목을 다른 키에 또 붙여, 복귀 뒤 틱이 두 번
        들어온다(큰손 체결 수·매도 폭탄 합계가 부푼다).
        """
        return list(self._subscription()[1])

    def _subscription(self) -> tuple[str, list[str]]:
        """장중에 붙이고 내리는 대상 — ``(grp_no, 종목 목록)``. 목록은 재연결 루프와 같은 객체다."""
        if self._live_ws:
            grp_no = min(self._live_ws)
            return grp_no, self._live_ws[grp_no][1]
        return "1", self._groups[0]

    @property
    def code_capacity(self) -> int:
        """커넥션 하나에 담기는 종목 수 — 등록 한도 ÷ type 개수(0B+0D → 50)."""
        return codes_per_connection(self._types, reg_limit=self._reg_limit)

    async def add_codes(self, codes: Sequence[str]) -> tuple[list[str], list[str]]:
        """장중 구독 추가 — 빈자리 계산 → REG 전송 → have 반영을 락 하나로 묶는다(A-11)."""
        async with self._sub_lock.get():
            return await self._add_codes_locked(codes)

    async def remove_codes(self, codes: Sequence[str]) -> list[str]:
        """장중 구독 해제 — add_codes 와 같은 락으로 직렬화한다(A-11)."""
        async with self._sub_lock.get():
            return await self._remove_codes_locked(codes)

    async def _add_codes_locked(self, codes: Sequence[str]) -> tuple[list[str], list[str]]:
        """장중에 종목을 구독에 **추가**한다 → ``(추가된 것, 거절된 것)``. ``_sub_lock`` 안에서만 부른다.

        만쥬 §6 — "예상치 못한 돌발 뉴스가 나오면 즉각 관련 종목 매수". 장전에 고른
        유니버스에 그 종목이 없으면 구독조차 없어서 감시를 못 한다.

        ``refresh="1"`` 로 보낸다 — 키움의 ``refresh`` 는 **기존등록유지여부**라
        1 이 유지(추가), 0 이 해제 후 등록(교체)이다. 종전엔 0 으로 보냈고, 그래서
        장중 추가 한 번이 **그때까지 구독하던 종목을 전부 날렸다**.

        2026-08-28 틱 실측이 그대로 보여준다 — 종목별 마지막 틱이 다음 추가 종목의
        첫 틱과 **초 단위로 일치**한다(09:02:59 에 12종목이 동시에 끊기고 430690
        하나만 남는 식). 그날 09시 39종목이던 것이 10시엔 5종목, 이후 종일 3~8종목
        이었다. 08-27 도 11시 이후 1~2종목으로 무너졌다(장중 추가가 없던 08-26 은
        49종목이 종일 유지됐다 — 대조군).

        한도를 넘는 건 거절하고 목록으로 돌려준다(조용히 넘기면 왜 못 봤는지 모른다).
        """
        if not self._live_ws:
            rejected = list(codes)
            self._log(f"소켓 미연결 — 거절 {len(rejected)}종목: {', '.join(rejected[:5])}")
            self.rejected_codes.extend(rejected)
            return [], rejected
        # 첫 커넥션에만 붙인다 — 여러 커넥션은 같은 키에서 서로 kick 하므로 애초에
        # 단일 커넥션으로 운영하는 게 전제다.
        grp_no = min(self._live_ws)
        ws, have = self._live_ws[grp_no]
        ok, rejected = plan_additions(have, codes, self._types,
                                      reg_limit=self._reg_limit)
        if rejected:
            self._log(f"[conn{grp_no}] 구독 자리 없음 — 거절 {len(rejected)}종목: "
                      f"{', '.join(rejected[:5])}")
            self.rejected_codes.extend(rejected)
        if not ok:
            return [], rejected
        # 응답 대기 등록과 반영을 send 앞에 둔다 — send 가 양보하는 사이 응답이 먼저 처리돼도
        # 되돌릴 대상(have·added_codes)이 이미 있어야 거절이 반영된다.
        entry = self._push_pending(grp_no, "REG", ok)
        have.extend(ok)
        self.added_codes.extend(ok)
        try:
            await ws.send(json.dumps(
                build_reg_message(ok, self._types, grp_no, refresh="1")))
        except Exception as exc:  # noqa: BLE001 — 추가 실패로 수집을 죽이지 않는다
            # 못 붙인 것도 거절이다 — 기록하지 않으면 커버리지 거절 집계에서 빠진다(A-15).
            self._drop_pending(grp_no, entry)
            self._revert_added(have, ok)
            self._log(f"[conn{grp_no}] 장중 REG 추가 실패 — 거절 {len(ok)}종목: {exc}")
            self.rejected_codes.extend(ok)
            return [], [*rejected, *ok]
        self._log(f"[conn{grp_no}] 장중 구독 추가 {len(ok)}종목: {', '.join(ok)}")
        return ok, rejected

    async def _remove_codes_locked(self, codes: Sequence[str]) -> list[str]:
        """장중에 종목 구독을 **해제**한다 → 실제로 내린 것. ``_sub_lock`` 안에서만 부른다.

        등록 한도가 있어 새 대장을 붙이려면 식은 종목을 내려야 한다. 실패해도
        수집을 죽이지 않는다 — 자리를 못 비웠을 뿐이고, 그러면 다음 추가가 거절될
        뿐이다(거절은 이미 기록으로 남는다).
        """
        if not codes:
            return []
        if not self._live_ws:
            return self._forget_codes(codes)
        grp_no = min(self._live_ws)
        ws, have = self._live_ws[grp_no]
        drop = [c for c in codes if c in have]
        if not drop:
            return []
        entry = self._push_pending(grp_no, "REMOVE", drop)
        try:
            await ws.send(json.dumps(build_remove_message(drop, self._types, grp_no)))
        except Exception as exc:  # noqa: BLE001 — 해제 실패로 수집을 죽이지 않는다
            self._drop_pending(grp_no, entry)
            self._log(f"[conn{grp_no}] 장중 REMOVE 실패: {exc}")
            return []
        for c in drop:
            have.remove(c)
        self.removed_codes.extend(drop)
        self._log(f"[conn{grp_no}] 장중 구독 해제 {len(drop)}종목: {', '.join(drop)}")
        return drop

    def _forget_codes(self, codes: Sequence[str]) -> list[str]:
        """소켓이 없을 때의 해제 — 다음 REG 목록에서 빼면 끝난다(보낼 곳이 없다).

        핸드셰이크 중이면 이미 옛 목록으로 REG 가 나갔을 수 있어 건드리지 않는다. 그때 목록에서만
        빼면 키움에는 등록된 채 남아 정원 계산이 어긋난다 — 빈 목록을 돌려 다음 바퀴에 맡긴다.
        """
        if self._handshaking:
            return []
        grp_no, have = self._subscription()
        drop = [c for c in dict.fromkeys(codes) if c in have]
        for c in drop:
            have.remove(c)
        if drop:
            self.removed_codes.extend(drop)
            self._log(f"[conn{grp_no}] 재연결 대기 중 구독 해제 {len(drop)}종목: {', '.join(drop)}")
        return drop

    def _push_pending(self, grp_no: str, trnm: str, batch: Sequence[str]) -> tuple[str, list[str]]:
        """장중 REG·REMOVE 를 보내기 직전에 응답 대기열에 올린다(핸드셰이크 REG 는 올리지 않는다)."""
        q = self._pending_replies.setdefault(grp_no, deque(maxlen=_PENDING_REPLY_MAXLEN))
        if len(q) == q.maxlen:
            self._log(f"[경보][conn{grp_no}] 응답 대기 {q.maxlen}건 초과 — 가장 오래된 {q[0][0]} 대기를 버린다")
        entry = (trnm, list(batch))
        q.append(entry)
        return entry

    def _drop_pending(self, grp_no: str, entry: tuple[str, list[str]]) -> None:
        """보내지 못한 요청의 대기 항목을 지운다 — 응답이 오지 않으므로 남기면 다음 응답과 어긋난다."""
        q = self._pending_replies.get(grp_no)
        if q is not None:
            with contextlib.suppress(ValueError):
                q.remove(entry)

    def _pop_pending(self, grp_no: str | None, trnm: str) -> tuple[str, list[str]] | None:
        """같은 trnm 의 가장 오래된 대기 항목을 꺼낸다. 없으면 None(짝 없는 응답)."""
        q = self._pending_replies.get(grp_no) if grp_no is not None else None
        if not q:
            return None
        for i, entry in enumerate(q):
            if entry[0] == trnm:
                del q[i]
                return entry
        return None

    def _revert_added(self, have: list[str], batch: Sequence[str]) -> None:
        """장중 추가 배치를 have·added_codes 에서 되돌린다(added_codes 는 마지막 출현 하나씩)."""
        for c in batch:
            if c in have:
                have.remove(c)
            for i in range(len(self.added_codes) - 1, -1, -1):
                if self.added_codes[i] == c:
                    del self.added_codes[i]
                    break

    @staticmethod
    async def _recv_reply(ws, *, timeout: float = HANDSHAKE_REPLY_TIMEOUT_S) -> dict:
        """``return_code`` 가 실린 응답이 올 때까지 받는다. **중간에 오는 PING 은 되돌려준다.**

        2026-10-02 로그에 `REG 실패: {'trnm': 'PING'}` 이 찍혔다 — 핸드셰이크 응답을 recv() 한 번으로
        받던 탓에 그 사이 도착한 키움 PING 을 응답으로 오인해 끊고 재연결하고 다시 REG 했다.
        재연결마다 REG 를 하므로 이 오인이 끊김을 증폭시킨다(그날 끊김 185회 · 분커버 52%).
        """
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError("핸드셰이크 응답 시한 초과")
            raw = await asyncio.wait_for(ws.recv(), timeout=left)
            msg = json.loads(raw)
            if msg.get("trnm") == "PING":
                await ws.send(raw if isinstance(raw, str) else json.dumps(msg))
                continue
            if "return_code" in msg:
                return msg
            # REAL 등 다른 프레임은 아직 처리할 상태가 아니다 — 버리고 응답을 더 기다린다.

    async def _login_and_reg(self, ws, grp_no: str, codes: list[str]) -> None:
        await ws.send(json.dumps(build_login_message(self._token)))
        login = await self._recv_reply(ws)
        if int(login.get("return_code", -1)) != 0:
            raise RuntimeError(f"LOGIN 실패: {login}")
        if not codes:
            self._log(f"[conn{grp_no}] LOGIN ok · 0종목 — 장중 추가 대기")
            return
        await ws.send(json.dumps(build_reg_message(codes, self._types, grp_no)))
        reg = await self._recv_reply(ws)
        if int(reg.get("return_code", -1)) != 0:
            raise RuntimeError(f"REG 실패: {reg}")
        self._log(f"[conn{grp_no}] LOGIN·REG ok · {len(codes)}종목 × {self._types}")

    async def _listen(self, ws) -> None:
        async for raw in ws:
            if self._stop.is_set():
                break
            self._handle_raw(ws, raw)

    def _handle_raw(self, ws, raw: Any) -> None:
        try:
            msg = json.loads(raw)
        except (ValueError, TypeError):
            return
        trnm = msg.get("trnm") if isinstance(msg, dict) else None
        if trnm == "PING":
            # 키움 keep-alive. 받은 그대로 돌려줘야 연결이 유지된다.
            task = asyncio.create_task(ws.send(raw))
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_task_done)
            return
        if trnm != "REAL":
            self._handle_control(ws, msg)
            return
        self.frames_seen += 1
        if self.vi_raw_dumped < VI_RAW_DUMP_LIMIT:
            self._dump_vi_raw(msg)
        if self._on_frame is not None:
            self._on_frame(msg)
        # VI 발동시각 FID 결손 대비 수신 시각(naive KST) 을 넘긴다.
        now = datetime.now()  # noqa: DTZ005 — KST naive, 프로젝트 표준
        ticks, quotes, vis = parse_real_message(
            msg, self._trade_date, self._seq, received_at=now,
            quote_seq=self._qseq if self._quote_events_on else None,
        )
        self._tick_buf.extend(ticks)
        self._quote_buf.extend(quotes)
        if self._quote_events_on and quotes:
            for q in quotes:
                q["recv_ts"] = now
            self._qevent_buf.extend(quotes)
        self._vi_buf.extend(vis)

    def _bg_task_done(self, task: asyncio.Task) -> None:
        self._bg_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()   # 회수하지 않으면 "Task exception was never retrieved" 만 남는다
        if exc is not None and self._log:
            self._log(f"PING 응답 전송 실패: {exc}")

    def _handle_control(self, ws, msg: Any) -> None:
        """REAL 이 아닌 프레임 — 조용히 버리지 않고 의미 있는 것만 남긴다(A-03·A-04).

        - ``SYSTEM``: 키움 세션 통지(R10001 "동일 App key 접속, 기존 세션 종료" 등). 곧 끊김이 뒤따르므로 원인을 남긴다.
        - 장중 ``REG``·``REMOVE`` 응답: 그 소켓 grp 의 대기열에서 같은 trnm 의 가장 오래된 배치와 짝짓는다
          (응답엔 종목 목록이 없지만 요청마다 하나씩 순서대로 온다 — 실서버 스모크
          ``docs/research/kiwoom-ws-reg-reply-smoke-2026-12-08.md``). ``return_code`` ≠ 0 이면 경보 로그 +
          :attr:`reg_rejections`, REG 면 그 배치를 ``have``·``added_codes`` 에서 되돌리고 ``rejected_codes`` 에 넣는다.
          REMOVE 거절은 되돌리지 않는다(다시 붙이지 않는다). 짝 없는 응답은 로그만 남기고 아무것도 바꾸지 않는다.
        - 주의: 키움은 없는 종목·형식이 틀린 종목도 ``return_code=0`` 으로 받는다. 잘못된 구독은 거절이 아니라
          REAL 프레임이 오지 않는 것으로 드러난다 — 여기서 잡는 것은 type 수준·서버 거절뿐이다.
        """
        if not isinstance(msg, dict):
            return
        trnm = msg.get("trnm")
        if trnm == "SYSTEM":
            text = json.dumps(msg, ensure_ascii=False, default=str)
            self._log(f"[SYSTEM] {text[:_CONTROL_LOG_MAXLEN]}")
            return
        rc = str(msg.get("return_code", "0")).strip()
        ok = rc in ("0", "")
        grp_no = next((g for g, (w, _c) in self._live_ws.items() if w is ws), None)
        if trnm not in ("REG", "REMOVE"):
            if not ok:
                self._log(f"[경보][conn{grp_no}] {trnm} 거절 rc={rc} {msg.get('return_msg', '')!s}")
            return
        entry = self._pop_pending(grp_no, trnm)
        if not ok:
            self.reg_rejections += 1
        if entry is None:
            level = "[경보]" if not ok else ""
            self._log(f"{level}[conn{grp_no}] 짝 없는 {trnm} 응답 rc={rc} "
                      f"{msg.get('return_msg', '')!s} — 구독 목록은 바꾸지 않는다")
            return
        if ok:
            return
        batch = entry[1]
        if trnm == "REG" and grp_no is not None:
            self._revert_added(self._live_ws[grp_no][1], batch)
            self.rejected_codes.extend(batch)
            tail = f" — 배치 {len(batch)}종목 되돌림: {', '.join(batch[:10])}"
        else:
            tail = f" — 배치 {len(batch)}종목({', '.join(batch[:10])})은 구독 목록에서 이미 뺐다"
        self._log(f"[경보][conn{grp_no}] {trnm} 거절 rc={rc} {msg.get('return_msg', '')!s}{tail}")

    def _dump_vi_raw(self, msg: dict) -> None:
        """REAL 프레임의 1h 아이템을 원문 그대로 로그에 남긴다(상한 VI_RAW_DUMP_LIMIT)."""
        for item in msg.get("data") or []:
            if self.vi_raw_dumped >= VI_RAW_DUMP_LIMIT:
                return
            if not isinstance(item, dict) or _clean(item.get("type")) != TYPE_VI:
                continue
            self.vi_raw_dumped += 1
            text = json.dumps(item, ensure_ascii=False, default=str)
            if len(text) > _VI_RAW_DUMP_MAXLEN:
                text = text[:_VI_RAW_DUMP_MAXLEN] + " …(잘림)"
            self._log(f"[VI원문 {self.vi_raw_dumped}/{VI_RAW_DUMP_LIMIT}] {text}")

    async def _flush_loop(self) -> None:
        while not self._stop.is_set():
            await self._sleep_or_stop(self._flush_interval)
            await self._flush_async()

    def _reconnect_db(self) -> bool:
        """DB 순단 후 커넥션 재생성. 실패해도 예외를 삼키고 False.

        ``dsn`` 을 안 받았으면 ``KR_QUANT_DB`` 로 붙는다 — 처음 접속과 같은 규칙이다.
        예전엔 ``self._dsn`` 이 없으면 **조용히** False 였는데, 크론의 ``scalp-pair-detect`` 는
        ``--dsn`` 없이 환경변수로 붙어서 재연결을 한 번도 안 했다: 2026-10-12 13:59:37 DB 가
        OOM 으로 10초 재시작되자 15:20 종료까지 죽은 커넥션에 2,682번 insert 하다 실패했고,
        틱·호가는 스풀에만, quote_events 는 메모리 상한에서 잘려 유실됐다.
        """
        target = DatabaseSettings.from_env().resolve(self._dsn)
        if not target:
            if self._log:
                self._log("DB 재연결 불가: dsn·KR_QUANT_DB 둘 다 없다")
            return False
        from .store import connect as _db_connect
        try:
            new = _db_connect(target)
        except Exception as exc:  # noqa: BLE001 — 재연결 실패는 다음 flush 에서 재시도
            if self._log:
                self._log(f"DB 재연결 실패: {exc}")
            return False
        old, self._conn = self._conn, new
        if old is not None and old is not new and self._own_conn:
            # 옛 커넥션을 닫는다 — 안 닫으면 순단마다 서버 쪽 세션·소켓이 하나씩 쌓인다. 이미 죽었으면 무시.
            # 호출부가 넘긴 처음 커넥션은 닫지 않는다 — 호출부가 끝에 그것으로 집계(cli_tick)하고 닫는다.
            with contextlib.suppress(Exception):
                old.close()
        self._own_conn = True
        self._prepare_conn()
        return True

    def _prepare_conn(self) -> None:
        """수집기 커넥션에 ``statement_timeout`` 을 건다(PG 만). 실패해도 삼킨다 — 그 커넥션은 곧 insert 가
        실패해 재연결된다. 서버 쪽 락 대기에 걸린 insert 가 DB 스레드를 영영 붙잡으면 flush 가 멈추고 아무것도
        스풀되지 않는다 — 시한이 있으면 그것이 평소의 실패(스풀·재연결) 경로가 된다.
        """
        conn = self._conn
        if conn is None or conn is self._prepared_conn:
            return
        from .store import is_postgres

        if not is_postgres(conn):
            self._prepared_conn = conn
            return
        try:
            cur = conn.cursor()
            try:
                cur.execute(f"SET statement_timeout = {int(DB_STATEMENT_TIMEOUT_MS)}")
            finally:
                cur.close()
            conn.commit()
            self._prepared_conn = conn
        except Exception as exc:  # noqa: BLE001 — 죽은 커넥션이면 다음 insert 가 재연결한다
            with contextlib.suppress(Exception):
                conn.rollback()
            if self._log:
                self._log(f"statement_timeout 설정 실패: {exc}")

    _SPOOL_FILES: ClassVar[dict[str, str]] = {
        "_tick_buf": "ticks.jsonl",
        "_quote_buf": "quotes.jsonl",
        "_vi_buf": "vi.jsonl",
    }

    def _spool_path(self, buf_attr: str) -> Path | None:
        if not self._spool_dir:
            return None
        return self._spool_dir / self._SPOOL_FILES[buf_attr]

    #: ``_spooled`` 값 — 파일 내용을 모른다(append 실패·깨진 줄 복구 뒤). 다음 쓰기에서 통째로 다시 쓴다.
    _SPOOL_DIRTY: ClassVar[int] = -1

    @staticmethod
    def _spool_text(rows: Sequence[dict]) -> str:
        return "".join(json.dumps(row, default=str) + "\n" for row in rows)

    def _write_spool(self, buf_attr: str, buf: list[dict]) -> None:
        """아직 안 들어간 버퍼를 spool 파일에 미러링한다 — **새로 붙은 꼬리만 append** 한다.

        불변식: 파일은 늘 ``buf[:self._spooled[buf_attr]]`` 와 같다("지금 안 들어간 것 전부", 중복 없음).
        버퍼는 뒤로만 자라고 insert 성공 때만 앞에서 그 스냅숏 길이만큼 지워지며(:meth:`_apply_flush`)
        그때 :meth:`_clear_spool` 이 파일과 카운트를 함께 지운다. ``buf`` 로는 flush 스냅숏(그 시점 버퍼
        전체의 복사본)이 온다 — 지난 스냅숏은 지금 버퍼의 앞부분이므로 ``done <= len(buf)`` 다.
        시작 때 되살린 행은 이미 파일에 있으므로 :meth:`_load_spool` 이 카운트를 그 길이로 잡는다.

        예전엔 매 flush(1.5초)마다 버퍼 전체를 다시 직렬화해 덮어썼다 — DB 순단 T초 동안 누적 O(T²)
        작업이 이벤트 루프를 막았고(audit P1), 비원자적 쓰기라 도중에 죽으면 파일이 깨졌다(A-10).
        파일 상태를 모르면(:data:`_SPOOL_DIRTY`) tmp 에 쓰고 ``os.replace`` 로 통째로 바꾼다.
        """
        path = self._spool_path(buf_attr)
        if path is None:
            return
        with self._spool_lock:
            if self._spool_fenced:   # 종료 비상 스풀이 파일을 넘겨받았다(_emergency_spool)
                return
            done = self._spooled.get(buf_attr, 0)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                if done < 0 or done > len(buf):
                    self._rewrite_spool(path, buf)
                elif done < len(buf):
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(self._spool_text(buf[done:]))
                self._spooled[buf_attr] = len(buf)
            except OSError as exc:
                # 일부만 써졌을 수 있다 — 다음 번에 통째로 다시 써서 불변식을 되찾는다.
                self._spooled[buf_attr] = self._SPOOL_DIRTY
                if self._log:
                    self._log(f"spool 쓰기 실패({buf_attr}): {exc}")

    def _rewrite_spool(self, path: Path, rows: Sequence[dict]) -> None:
        """파일을 ``rows`` 로 원자적으로 바꾼다(tmp + ``os.replace``). 비면 지운다."""
        if not rows:
            path.unlink(missing_ok=True)
            return
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(self._spool_text(rows), encoding="utf-8")
        os.replace(tmp, path)

    def _clear_spool(self, buf_attr: str) -> None:
        path = self._spool_path(buf_attr)
        if path is None:
            return
        with self._spool_lock:
            if self._spool_fenced:   # 비상 스풀 파일을 지우면 안 된다(_emergency_spool)
                return
            try:
                path.unlink(missing_ok=True)
                self._spooled[buf_attr] = 0
            except OSError as exc:
                # 이미 들어간 행이 파일에 남았다 — 다음 쓰기에서 통째로 다시 써서 중복을 없앤다.
                self._spooled[buf_attr] = self._SPOOL_DIRTY
                if self._log:
                    self._log(f"spool 삭제 실패({buf_attr}): {exc}")

    def _emergency_spool(self, reason: str) -> None:
        """루프 스레드에서, 종료 flush 가 시한 안에 안 끝났을 때 — 버퍼 전부를 스풀 파일로 통째로 쓴다.

        DB 스레드가 아직 걸려 있으니 그 결과는 반영되지 않는다. 버퍼에는 진행 중 스냅숏(반영 전이라 아직
        앞부분에 있다)과 그 뒤 행이 모두 있으므로, 버퍼 전체 = "들어갔다고 확인 못 한 행 전부"다. 파일을 넘겨받은
        뒤(fenced)에는 DB 스레드가 스풀을 더 건드리지 않는다 — 늦게 성공한 insert 가 지우거나 덧붙이지 못한다.
        그 경우 다음 프로세스가 이미 들어간 행을 다시 넣지만 insert 는 충돌 시 무시·덮어쓰기라 멱등이다(유실보다 낫다).
        quote_events 는 예전처럼 스풀하지 않는다.
        """
        if self._log:
            self._log(f"[경보] {reason} — DB 스레드를 두고 버퍼를 스풀에 남긴다")
        with self._spool_lock:
            self._spool_fenced = True
            for buf_attr in self._SPOOL_FILES:
                rows = list(getattr(self, buf_attr))
                path = self._spool_path(buf_attr)
                if path is None:
                    if rows and self._log:
                        self._log(f"[경보] spool_dir 없음 — {buf_attr} {len(rows)}건을 남기지 못한다")
                    continue
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    self._rewrite_spool(path, rows)
                    if rows and self._log:
                        self._log(f"비상 spool({buf_attr}): {len(rows)}건 → {path}")
                except OSError as exc:
                    if self._log:
                        self._log(f"비상 spool 쓰기 실패({buf_attr}): {exc}")

    def _rollback_quietly(self) -> None:
        with contextlib.suppress(Exception):
            self._conn.rollback()

    def _isolate_poison(
        self, buf_attr: str, insert_fn: Any, batch: list[dict], exc: BaseException,
    ) -> tuple[bool, int, list[dict]]:
        """결정적 insert 오류 — 배치를 반씩 쪼개 넣어 범인 행만 격리 파일로 빼고 나머지는 넣는다(A-09).

        예전엔 모든 오류를 순단으로 봐서 불량 행 하나가 섞인 배치가 flush 마다 실패·재연결·스풀을 영원히
        반복했고 버퍼는 계속 자랐다. 쪼개는 도중 순단이 나면 거기서 멈춘다: 이미 들어간 행·격리한 행만 빼고
        나머지는 순서대로 버퍼에 남겨 기존 순단 경로(스풀·재연결)로 넘긴다.

        DB 스레드에서 돈다(#25) — 버퍼·통계는 건드리지 않고 ``(성공 여부, 저장 건수, 남길 행)`` 을 돌려준다.
        루프 스레드의 :meth:`_apply_flush` 가 버퍼 앞의 배치 자리를 "남길 행"으로 바꾸고 건수를 더한다.
        """
        self._rollback_quietly()
        stored = 0
        poison: list[tuple[dict, str]] = []
        pending: list[dict] = []           # 아직 안 들어간(판정도 못 한) 행 — 원래 순서
        transient: list[BaseException] = []

        def _bisect(lo: int, hi: int, err: BaseException) -> None:
            nonlocal stored
            if hi - lo == 1:
                poison.append((batch[lo], f"{type(err).__name__}: {err}"))
                return
            mid = (lo + hi) // 2
            for a, b in ((lo, mid), (mid, hi)):
                if transient:
                    pending.extend(batch[a:b])
                    continue
                try:
                    stored += insert_fn(self._conn, batch[a:b])
                except Exception as sub:  # noqa: BLE001 — 분류해서 쪼개거나 순단으로 넘긴다
                    self._rollback_quietly()
                    if _is_poison_error(sub):
                        _bisect(a, b, sub)
                    else:
                        transient.append(sub)
                        pending.extend(batch[a:b])

        _bisect(0, len(batch), exc)
        self._quarantine(buf_attr, poison)

        # 버퍼에서 배치 자리는 pending 으로 바뀐다(_apply_flush). 그 뒤에 붙은 행은 아직 파일에 없으니
        # 파일 = pending 이면 "파일 == 버퍼 앞부분" 이 지켜진다 — 앞에서 행이 빠졌으므로 통째로 다시 쓴다(#19).
        if pending:
            self._spooled[buf_attr] = self._SPOOL_DIRTY
            self._write_spool(buf_attr, pending)
        else:
            self._clear_spool(buf_attr)
        if self._log:
            self._log(f"[경고] insert 결정적 오류({buf_attr}): 배치 {len(batch)}건 중 {stored}건 저장, "
                      f"{len(poison)}건 격리, {len(pending)}건 보류: {exc}")
        if transient:
            if self._log:
                self._log(f"insert 실패({buf_attr}), 격리 도중 순단 — 남은 {len(pending)}건 보존·재연결 시도: "
                          f"{transient[0]}")
            self._reconnect_db()
            return False, stored, pending
        return True, stored, pending

    def _quarantine_path(self, buf_attr: str) -> Path | None:
        if not self._spool_dir:
            return None
        return self._spool_dir / f"quarantine-{self._SPOOL_FILES[buf_attr]}"

    def _quarantine(self, buf_attr: str, poison: Sequence[tuple[dict, str]]) -> None:
        """격리 행을 스풀 옆 ``quarantine-<버퍼>.jsonl`` 에 **덧붙인다**(덮지 않는다). 버리지 않는다.

        한 줄 = ``{"at", "error", "row"}`` — 원인을 고친 뒤 ``row`` 만 다시 넣으면 된다. 파일을 못 쓰면
        (스풀 폴더 없음·디스크 오류) 행 원문을 로그에 남긴다 — 어느 쪽으로든 사라지지 않게.
        """
        if not poison:
            return
        at = datetime.now().isoformat(timespec="seconds")  # noqa: DTZ005 — KST naive, 프로젝트 표준
        lines = "".join(
            json.dumps({"at": at, "error": err, "row": row}, default=str) + "\n"
            for row, err in poison
        )
        path = self._quarantine_path(buf_attr)
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(lines)
                if self._log:
                    self._log(f"[경고] 불량 행 {len(poison)}건 격리 → {path}")
                return
            except OSError as exc:
                if self._log:
                    self._log(f"격리 파일 쓰기 실패({path}): {exc} — 행 원문을 로그에 남긴다")
        if self._log:
            for ln in lines.splitlines():
                self._log(f"[격리 {buf_attr}] {ln}")

    def _load_spool(self) -> None:
        """이전 프로세스가 flush 못 하고 남긴 spool 을 버퍼로 되살린다.

        아직 지우지 않는다 — 이 프로세스도 flush 전에 죽으면 다음 번이 또
        읽어야 하므로, 실제로 DB 에 들어가고 나서(``_clear_spool``)만 지운다.

        깨진 줄(쓰는 도중 프로세스가 죽어 잘린 꼬리)은 건너뛰고 나머지를 살린다. 예전엔 한 줄 때문에 파일
        전체를 복구하지 않았고, 그 "보존한" 파일은 첫 flush 에서 덮이거나 지워져 통째로 사라졌다(A-10).
        깨진 줄이 있거나 끝 개행이 없으면 그 뒤에 append 하면 안 되므로 다음 쓰기에서 통째로 다시 쓴다.
        """
        for buf_attr in self._SPOOL_FILES:
            path = self._spool_path(buf_attr)
            if path is None or not path.exists():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                # 읽지 못한 파일을 다음 쓰기가 덮지 않게 옆으로 치워 둔다(손으로 복구할 몫).
                aside = path.with_name(f"{path.name}.unreadable-{int(time.time())}")
                try:
                    os.replace(path, aside)
                    moved = f"{aside.name} 로 옮겨 보존"
                except OSError:
                    self._spooled[buf_attr] = self._SPOOL_DIRTY
                    moved = "옮기지도 못함"
                if self._log:
                    self._log(f"spool 복구 실패({buf_attr}), {moved}: {exc}")
                continue
            rows: list[dict] = []
            bad = 0
            for ln in text.splitlines():
                if not ln.strip():
                    continue
                try:
                    row = json.loads(ln)
                except json.JSONDecodeError:
                    bad += 1
                    continue
                if isinstance(row, dict):
                    rows.append(row)
                else:
                    bad += 1
            buf = getattr(self, buf_attr)
            buf.extend(rows)
            clean = bad == 0 and (not text or text.endswith("\n"))
            self._spooled[buf_attr] = len(buf) if clean else self._SPOOL_DIRTY
            if self._log and bad:
                self._log(f"[경고] spool 복구({buf_attr}): 깨진 줄 {bad}개 건너뜀")
            if self._log and rows:
                self._log(f"spool 복구({buf_attr}): {len(rows)}건 되살림")

    #: DB 로 가는 버퍼 → (store 의 insert 함수 이름, 저장 건수 통계). 순서가 곧 insert 순서다.
    _DB_BUFS: ClassVar[tuple[tuple[str, str, str], ...]] = (
        ("_tick_buf", "insert_ticks", "ticks_stored"),
        ("_quote_buf", "insert_quotes", "quotes_stored"),
        ("_vi_buf", "insert_vi_events", "vi_stored"),
    )

    # flush 는 세 단계다(#25, audit P10). 예전엔 1.5초마다 이벤트 루프 안에서 insert 를 동기로 불러서,
    # DB 가 느린 만큼(체크포인트·순단 직전) 프레임 수신과 PING 응답이 멈췄다.
    #   1) 루프 스레드: 버퍼마다 지금까지 쌓인 행을 복사한다(_take_flush_snapshot). 버퍼는 그대로 둔다.
    #   2) DB 스레드: 복사본으로 insert·스풀·재연결만 한다(_flush_io). 버퍼·통계는 건드리지 않는다.
    #   3) 루프 스레드: 성공한 버퍼에서 앞의 스냅숏 길이만큼 지우고 통계를 더한다(_apply_flush).
    # 버퍼 앞을 지우는 곳은 3) 뿐이고 flush 는 한 번에 하나라, 3) 시점의 buf[:len(스냅숏)] 은 스냅숏과
    # 같다 — 그사이 _handle_raw 가 붙인 행은 그 뒤에 그대로 남는다(유실·중복·순서 뒤바뀜 없음).
    # 순단으로 실패하면 버퍼를 아예 안 건드리므로 "되돌려 넣기"가 필요 없다. 불량 행 격리(#31) 뒤에는
    # 배치 자리를 아직 못 넣은 행으로 바꾼다 — 역시 앞부분만 바뀌고 뒤에 붙은 행은 그대로다.

    def _take_flush_snapshot(self) -> dict[str, list[dict]]:
        """루프 스레드에서 — 버퍼마다 지금 쌓인 행의 복사본. quote_events 가 꺼져 있으면 빈 목록."""
        snap: dict[str, list[dict]] = {
            attr: list(getattr(self, attr)) for attr, _fn, _counter in self._DB_BUFS}
        snap["_qevent_buf"] = list(self._qevent_buf) if self._quote_events_on else []
        return snap

    def _flush_io(self, snap: Mapping[str, list[dict]]) -> dict[str, Any]:
        """DB 스레드에서 — 스냅숏을 insert 하고(실패하면 스풀·재연결) 결과만 돌려준다.

        DB 순단에 견딘다: insert 가 실패하면 배치는 버퍼에 그대로 남고(유실 방지), spool_dir 가 있으면
        디스크에도 미러링해 프로세스가 죽어도 살아남게 하고, 커넥션을 재생성해 다음 flush 에서 재시도한다.
        결과: 버퍼마다 :meth:`_insert_or_spool` 의 튜플, ``_qevent_buf`` 는 :meth:`_insert_quote_events_io` 결과.
        """
        from . import store

        if self._conn is None:
            self._reconnect_db()
        self._prepare_conn()
        res: dict[str, Any] = {}
        for attr, fn_name, _counter in self._DB_BUFS:
            if self._spool_fenced:
                # 종료 비상 스풀 뒤 — 버퍼는 이미 스풀에 있다. 더 넣지 않고 빨리 끝낸다.
                res[attr] = (False, 0, None)
                continue
            try:
                res[attr] = self._insert_or_spool(attr, getattr(store, fn_name), snap[attr])
            except Exception as exc:  # noqa: BLE001 — 예상 못 한 예외: 이 버퍼만 실패로, 나머지는 계속
                # 스풀 파일이 어디까지 써졌는지 모른다 — 다음 쓰기에서 통째로 다시 쓴다(원자적).
                self._spooled[attr] = self._SPOOL_DIRTY
                if self._log:
                    self._log(f"[경보] flush 예외({attr}) — 버퍼는 그대로 두고 다음 flush 에서 재시도: {exc}")
                res[attr] = (False, 0, None)
        db_ok = res["_tick_buf"][0] and res["_quote_buf"][0]
        try:
            res["_qevent_buf"] = self._insert_quote_events_io(snap["_qevent_buf"], db_ok=db_ok)
        except Exception as exc:  # noqa: BLE001 — 부가 수집: 들고만 있는다(상한 자르기)
            if self._log:
                self._log(f"quote_events flush 예외: {exc}")
            res["_qevent_buf"] = ("held", None) if snap["_qevent_buf"] else None
        return res

    def _insert_or_spool(
        self, buf_attr: str, insert_fn: Any, batch: list[dict],
    ) -> tuple[bool, int, list[dict] | None]:
        """한 버퍼의 스냅숏을 insert → ``(성공 여부, 저장 건수, 배치 자리에 남길 행)``.

        남길 행이 None 이면 버퍼를 그대로 둔다(순단: 스풀에 미러링·재연결하고 다음 flush 에서 재시도).
        성공이면 ``[]``(배치를 지운다), 불량 행 격리 뒤면 아직 못 넣은 행(:meth:`_isolate_poison`).
        """
        if not batch:
            return True, 0, []
        if self._conn is None:
            # 콜드 스타트(아직 한 번도 연결 못 함)나 재연결이 방금 또 실패한
            # 경우 — insert 를 시도할 커넥션 자체가 없다. 그렇다고 그냥
            # 넘어가면 spool_dir 가 있어도 디스크에 안 쓰여서, 이 상태로
            # 프로세스가 죽으면 스풀도 못 건진 채 버퍼가 통째로 날아간다
            # (실전 통합 테스트 2026-09-11 에서 발견 — 단위 테스트는 전부
            # `self._conn` 에 죽은 커넥션 객체를 넣어 검증해서 이 None
            # 경로를 못 잡았다). insert 실패와 동일하게 스풀에 미러링한다.
            self._write_spool(buf_attr, batch)
            return False, 0, None
        try:
            n = insert_fn(self._conn, batch)
        except Exception as exc:  # noqa: BLE001 — DB 순단: 배치 보존 후 재연결
            if _is_poison_error(exc):   # 같은 행이면 매번 실패 — 재시도 대신 격리(A-09)
                return self._isolate_poison(buf_attr, insert_fn, batch, exc)
            if self._log:
                self._log(f"insert 실패({buf_attr}), 배치 {len(batch)}건 보존·재연결 시도: {exc}")
            self._write_spool(buf_attr, batch)
            self._reconnect_db()  # 버퍼는 그대로 두어 다음 flush 에서 재시도(순서 유지)
            return False, 0, None
        self._clear_spool(buf_attr)
        return True, n, []

    def _apply_flush(self, snap: Mapping[str, list[dict]], res: Mapping[str, Any]) -> None:
        """루프 스레드에서 — insert 된 스냅숏만큼 버퍼 앞을 지우고 통계를 더한다."""
        for attr, _fn, counter in self._DB_BUFS:
            _ok, stored, keep = res[attr]
            if keep is not None:
                # 배치(= 버퍼 앞 len(스냅숏) 행) 자리를 남길 행으로 바꾼다. 그 뒤에 붙은 행은 그대로다.
                getattr(self, attr)[: len(snap[attr])] = keep
            # keep 이 None(순단)이면 버퍼(스냅숏 + 그 뒤 새 행)를 그대로 두고 다음 flush 에서 재시도한다.
            setattr(self, counter, getattr(self, counter) + stored)
        self._apply_quote_events(len(snap["_qevent_buf"]), res["_qevent_buf"])

    def _flush(self) -> None:
        """flush 한 번을 **호출한 스레드에서** 끝까지 한다(테스트·sqlite 루프 안 경로).

        이벤트 루프 안에서는 :meth:`_flush_async` 를 쓴다. DB 스레드의 flush 가 진행 중이면 같은
        커넥션을 동시에 쓰게 되므로 거부한다.
        """
        if not self._store:
            self._tick_buf.clear()
            self._quote_buf.clear()
            self._qevent_buf.clear()
            self._vi_buf.clear()
            return
        if self._flush_pending is not None:
            raise RuntimeError("DB 스레드의 flush 가 진행 중이다 — _flush_async 로 기다려라")
        snap = self._take_flush_snapshot()
        self._apply_flush(snap, self._flush_io(snap))

    async def _flush_async(self) -> None:
        """flush 한 번 — DB I/O 는 루프 밖 전용 스레드에서, 버퍼 반영은 루프 스레드에서.

        single-flight: 앞 flush 가 아직 돌면(취소된 flusher 가 남긴 것 포함) 그것이 끝나고 반영될 때까지
        기다린다. 반영은 I/O future 의 콜백이 하므로, 이 코루틴이 취소돼도 I/O 결과는 버려지지 않는다.
        """
        while self._flush_pending is not None:
            await self._await_flush(self._flush_pending)
        if not self._store or not self._offload_db:
            self._flush()
            return
        loop = asyncio.get_running_loop()
        snap = self._take_flush_snapshot()
        done: asyncio.Future = loop.create_future()
        self._flush_pending = done
        self._flush_started = time.monotonic()
        self._stall_warned = False
        try:
            io = loop.run_in_executor(self._db_executor(), self._flush_io, snap)
        except BaseException:
            self._flush_pending = None
            done.set_result(None)
            raise

        def _finish(fut: asyncio.Future) -> None:
            try:
                if fut.cancelled():
                    self._log("flush I/O 취소됨 — 버퍼는 그대로 두고 다음 flush 에서 재시도")
                elif fut.exception() is not None:
                    # 스풀·격리가 어디까지 됐는지 모른다 — 다음 쓰기가 파일을 통째로 다시 쓰게 한다.
                    for buf_attr in self._SPOOL_FILES:
                        self._spooled[buf_attr] = self._SPOOL_DIRTY
                    self._log(f"flush I/O 예외 — 버퍼는 그대로 두고 다음 flush 에서 재시도: "
                              f"{fut.exception()}")
                else:
                    self._apply_flush(snap, fut.result())
                if self._stall_warned:
                    self._log(f"flush 지연 해소 — "
                              f"{time.monotonic() - self._flush_started:.1f}초 걸림")
            finally:
                self._flush_pending = None
                if not done.done():
                    done.set_result(None)

        io.add_done_callback(_finish)
        await self._await_flush(done)

    async def _await_flush(self, fut: asyncio.Future) -> None:
        """진행 중 flush 를 기다린다. flush 주기의 N배를 넘기면 경보를 한 번(그 flush 당 한 번) 찍는다.

        DB 가 걸리면 flush 루프는 여기서 조용히 멈춘다 — 그 사이 행은 메모리에만 쌓이므로 드러내야 한다.
        끝나면 :meth:`_flush_async` 의 콜백이 "지연 해소"를 찍는다.
        """
        limit = self._flush_interval * _FLUSH_STALL_WARN_INTERVALS
        left = max(0.0, limit - (time.monotonic() - self._flush_started))
        try:
            await asyncio.wait_for(asyncio.shield(fut), timeout=left)
            return
        except asyncio.TimeoutError:
            pass
        if not self._stall_warned:
            self._stall_warned = True
            self._log(f"[경보] flush 가 {time.monotonic() - self._flush_started:.1f}초째 안 끝남"
                      f"(주기 {self._flush_interval:g}초) — DB 지연·락 대기 의심. 버퍼 "
                      f"틱 {len(self._tick_buf):,} · 호가 {len(self._quote_buf):,}")
        await asyncio.shield(fut)

    def _db_executor(self) -> ThreadPoolExecutor:
        """DB 전용 스레드 하나(지연 생성). 작업은 제출 순서대로 한 번에 하나씩 돈다."""
        if self._db_pool is None:
            self._db_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="collector-db")
        return self._db_pool

    def _shutdown_db_pool(self) -> None:
        # 진행 중인 I/O 가 남았으면(종료 flush 자체가 취소된 경우) 스레드를 그대로 둔다 — 끝나면 반영되고,
        # 인터프리터 종료 때 합류한다. 여기서 기다리면 이벤트 루프가 막힌다.
        if self._flush_pending is not None:
            return
        conn, own = self._conn, self._own_conn
        if own:
            # 재연결로 만든 커넥션은 이 수집기 몫이라 여기서 닫는다. 그 커넥션을 만든 스레드에서 닫는다
            # (sqlite 는 다른 스레드에서 닫기를 거부한다) — DB 스레드가 있으면 거기에 마지막 작업으로 넣는다.
            self._conn = None
            self._own_conn = False

        def _close() -> None:
            with contextlib.suppress(Exception):
                conn.close()

        if self._db_pool is not None:
            if own and conn is not None:
                self._db_pool.submit(_close)
            self._db_pool.shutdown(wait=False)
            self._db_pool = None
        elif own and conn is not None:
            _close()

    #: DB 순단 동안 들고 있을 quote_events 상한 — 스풀하지 않으므로 메모리만 지킨다.
    #: 09-10 기준 키 하나 하루 ~170만 건(초당 ~70건)이라 20만 건 ≈ 45분.
    _QEVENT_BUF_CAP = 200_000
    #: DB 는 멀쩡한데(틱·호가 insert 성공) quote_events 만 연속 실패하면 끈다.
    _QEVENT_MAX_FAILURES = 3

    def _flush_quote_events(self, *, db_ok: bool) -> None:
        """quote_events 배치 insert — **틱·호가 경로와 격리**한다.

        실패해도 스풀·재연결을 하지 않는다(그건 틱 경로 몫이고, 여기서 재연결하면 틱
        커넥션을 흔든다). 트랜잭션만 롤백하고 버퍼는 상한까지 들고 있다가 다음 flush 에
        재시도한다. 틱·호가는 들어갔는데 이것만 연속 실패하면(테이블·권한 문제) 이 프로세스
        에서는 끄고 크게 한 번 남긴다 — 틱 수집이 부가 수집 때문에 흔들리면 본말전도다.

        flush 안에서는 I/O(:meth:`_insert_quote_events_io`, DB 스레드)와 반영
        (:meth:`_apply_quote_events`, 루프 스레드)으로 나뉘어 돈다. 이 메서드는 둘을 이어 부른다.
        """
        batch = list(self._qevent_buf) if self._quote_events_on else []
        self._apply_quote_events(len(batch), self._insert_quote_events_io(batch, db_ok=db_ok))

    def _insert_quote_events_io(self, batch: list[dict], *, db_ok: bool) -> tuple[str, Any] | None:
        """DB 스레드에서 — ``None``(할 일 없음)·``("held", None)``·``("ok", 건수)``·``("fail", 예외)``."""
        if not batch:
            return None
        if self._conn is None or not db_ok:
            return ("held", None)
        from .store import insert_quote_events

        try:
            return ("ok", insert_quote_events(self._conn, batch))
        except Exception as exc:  # noqa: BLE001 — 부가 수집: 틱 경로로 번지지 않게
            with contextlib.suppress(Exception):
                self._conn.rollback()
            return ("fail", exc)

    def _apply_quote_events(self, n: int, outcome: tuple[str, Any] | None) -> None:
        """루프 스레드에서 — quote_events 결과를 버퍼·통계에 반영한다(상한 자르기 포함)."""
        if outcome is None:
            return
        kind, value = outcome
        buf = self._qevent_buf
        if kind == "ok":
            del buf[:n]
            self.quote_events_stored += value
            self._qevent_failures = 0
            return
        if kind == "fail":
            self._qevent_failures += 1
        if len(buf) > self._QEVENT_BUF_CAP:
            del buf[: len(buf) - self._QEVENT_BUF_CAP]
        if kind != "fail":
            return
        if self._qevent_failures >= self._QEVENT_MAX_FAILURES:
            self._quote_events_on = False
            buf.clear()
            if self._log:
                self._log(f"[경보] quote_events insert {self._qevent_failures}회 연속 실패 — "
                          f"이 프로세스에서 끈다(틱·호가 수집은 계속): {value}")
        elif self._log:
            self._log(f"quote_events insert 실패({self._qevent_failures}): {value}")

    async def _sleep_or_stop(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)


class DualKeyCollector:
    """App key 두 개로 :class:`KiwoomRealtimeCollector` 두 개를 나란히 굴린다.

    App key 는 동시 세션 1개라 정원(≈50종목, 0B+0D)이 키 하나에 묶인다(모듈
    docstring 참고). 두 번째 키를 받으면 커넥션을 하나 더 열어 정원을 두 배로
    늘릴 수 있다 — 같은 키로 커넥션을 늘리면 서로 kick 하지만, 키가 다르면
    독립된 세션이라 문제없다.

    두 인스턴스가 받은 프레임은 **같은 `on_frame` 콜백**으로 흘러야 한다(둘 다
    같은 `PairDetector`/`RiskGuard`/`OrderExecutor` 를 보게) — 그건 생성하는
    쪽(:func:`scalp_it.cli_pair_detect.run_live`)의 책임이고, 이 클래스는 두
    인스턴스를 하나처럼 보이게 감싸기만 한다. `KiwoomRealtimeCollector` 를 쓰는
    호출부(`add_codes`·`remove_codes`·`subscribed_codes`·`code_capacity`·`run`·
    `stop`·`frames_seen`·`ticks_stored` 등)와 같은 인터페이스를 낸다 — 드롭인
    교체라 워처 함수(`_watch_leader_scan` 등)는 수정이 필요 없다.
    """

    def __init__(self, primary: KiwoomRealtimeCollector, secondary: KiwoomRealtimeCollector) -> None:
        self._a = primary
        self._b = secondary
        # 겹침 검사(have)와 A→B 넘김 사이에도 await 가 있다 — 두 태스크가 같은 종목을 A·B 양쪽에
        # 붙이지 않게 래퍼 단위로도 직렬화한다. 정원 한도 자체는 각 수집기의 락이 지킨다(바깥→안 순서 고정).
        self._sub_lock = _LoopLock()

    # ------------------------------------------------------------- 통계(합산)

    @property
    def frames_seen(self) -> int:
        return self._a.frames_seen + self._b.frames_seen

    @property
    def ticks_stored(self) -> int:
        return self._a.ticks_stored + self._b.ticks_stored

    @property
    def quotes_stored(self) -> int:
        return self._a.quotes_stored + self._b.quotes_stored

    @property
    def quote_events_stored(self) -> int:
        return self._a.quote_events_stored + self._b.quote_events_stored

    @property
    def vi_stored(self) -> int:
        return self._a.vi_stored + self._b.vi_stored

    @property
    def reconnects(self) -> int:
        return self._a.reconnects + self._b.reconnects

    @property
    def n_connections(self) -> int:
        return self._a.n_connections + self._b.n_connections

    @property
    def rejected_codes(self) -> list[str]:
        return [*self._a.rejected_codes, *self._b.rejected_codes]

    @property
    def added_codes(self) -> list[str]:
        return [*self._a.added_codes, *self._b.added_codes]

    @property
    def removed_codes(self) -> list[str]:
        return [*self._a.removed_codes, *self._b.removed_codes]

    # ------------------------------------------------------------- 구독 관리

    @property
    def subscribed_codes(self) -> list[str]:
        return [*self._a.subscribed_codes, *self._b.subscribed_codes]

    @property
    def code_capacity(self) -> int:
        """두 커넥션 정원의 합."""
        return self._a.code_capacity + self._b.code_capacity

    async def add_codes(self, codes: Sequence[str]) -> tuple[list[str], list[str]]:
        """이미 구독 중인 건 제외하고, A 먼저 채우고 남으면 B 로 넘긴다."""
        async with self._sub_lock.get():
            have = set(self.subscribed_codes)
            new = [str(c) for c in dict.fromkeys(codes) if str(c) not in have]
            if not new:
                return [], []
            added_a, rejected_a = await self._a.add_codes(new)
            if not rejected_a:
                return added_a, []
            added_b, rejected_b = await self._b.add_codes(rejected_a)
            return [*added_a, *added_b], rejected_b

    async def remove_codes(self, codes: Sequence[str]) -> list[str]:
        """각 종목이 실제로 붙어있는 쪽(A 또는 B)에서 내린다."""
        async with self._sub_lock.get():
            removed_a = await self._a.remove_codes(codes)
            remaining = [c for c in codes if c not in removed_a]
            removed_b = await self._b.remove_codes(remaining) if remaining else []
            return [*removed_a, *removed_b]

    # ------------------------------------------------------------- 실행

    def stop(self) -> None:
        self._a.stop()
        self._b.stop()

    async def run(self, duration: float | None = None) -> None:
        """두 커넥션을 동시에 돌린다. 하나가 죽어도 나머지는 계속(``return_exceptions``).

        완전히 독립된 세션이라 한쪽의 재연결·REG 실패가 다른 쪽 구독을 건드리지
        않는다 — 키를 나눈 목적 자체가 이 격리다.
        """
        results = await asyncio.gather(
            self._a.run(duration=duration), self._b.run(duration=duration),
            return_exceptions=True,
        )
        for r in results:
            if isinstance(r, Exception):
                raise r


async def dry_run(
    token: str,
    codes: Sequence[str],
    *,
    types: Sequence[str] = (TYPE_TRADE, TYPE_QUOTE),
    url: str = WS_URL,
    max_frames: int = 20,
    timeout: float = 30.0,
    log: Callable[[str], None] | None = None,
) -> int:
    """구독만 하고 저장하지 않는다. REAL 프레임 몇 개를 찍고 종료.

    장 마감 후엔 REAL push 가 없어 프레임 0 으로 끝날 수 있다 — 그래도 LOGIN·REG
    성공 여부는 확인된다(연결·인증·구독 경로 검증). 파싱된 요약도 같이 찍는다.
    반환값은 본 REAL 프레임 수.
    """
    log = log or (lambda m: print(m, flush=True))
    import websockets

    seq = SeqAssigner()
    seen = 0
    first_group = chunk_codes(codes, codes_per_connection(types))[0]
    log(f"dry-run: {len(first_group)}종목 구독 · {types} · {url}")
    async with websockets.connect(url, ping_interval=None, max_size=None) as ws:
        await ws.send(json.dumps(build_login_message(token)))
        login = json.loads(await ws.recv())
        log(f"LOGIN return_code={login.get('return_code')}")
        if int(login.get("return_code", -1)) != 0:
            return -1
        await ws.send(json.dumps(build_reg_message(first_group, types, "1")))
        reg = json.loads(await ws.recv())
        log(f"REG return_code={reg.get('return_code')} ({len(first_group)}종목)")
        if int(reg.get("return_code", -1)) != 0:
            return -1
        deadline = time.monotonic() + timeout
        while seen < max_frames and time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=deadline - time.monotonic())
            except asyncio.TimeoutError:
                break
            msg = json.loads(raw)
            if msg.get("trnm") == "PING":
                await ws.send(raw)
                continue
            if msg.get("trnm") != "REAL":
                continue
            seen += 1
            ticks, quotes, vis = parse_real_message(
                msg, date.today(), seq, received_at=datetime.now()  # noqa: DTZ011,DTZ005
            )
            log(f"  REAL #{seen}: 틱 {len(ticks)} · 호가 {len(quotes)} · VI {len(vis)}"
                f" · raw={json.dumps(msg, ensure_ascii=False)[:200]}")
    log(f"dry-run 종료 · REAL 프레임 {seen} (0 이면 장중 아님 — 연결·인증·구독만 검증)")
    return seen
