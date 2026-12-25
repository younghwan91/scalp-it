"""키움 실계좌 **주문** 어댑터 — 주문 HTTP 호출은 이 파일에만 존재한다.

시세 조회(``kiwoom.py``)와 분리한다. 이 모듈은 **실계좌에 진짜 주문을 낼 수 있는**
유일한 코드라, 안전 가드를 코드 레벨 불변으로 박아 둔다.

확인한 사실 (2026-08-25 실호출 — 조회 API 만, 주문은 스키마만)
==========================================================

* **토큰**: ``kiwoom.py`` 와 동일 (``/oauth2/token``, 응답 키 ``token``).
* **계좌번호 자동조회**: ``ka00001`` (계좌번호조회), 경로 ``/api/dostk/acnt``,
  빈 바디. 응답 ``acctNo`` (10자리). 사용자가 손으로 안 넣게 이걸로 얻는다.
  (주문 바디에는 계좌번호가 **안 들어간다** — 토큰이 계좌에 묶여 있다. 조회는
  로깅·확인용.)
* **잔고/보유**: ``kt00018`` (계좌평가잔고내역요청), ``/api/dostk/acnt``, 바디
  ``{qry_tp:"1", dmst_stex_tp:"KRX"}``. 보유는 ``acnt_evlt_remn_indv_tot`` 리스트,
  종목코드 필드 ``stk_cd`` 는 **'A' 접두**가 붙어 온다("A000010"). 6자리로 정규화.
* **현재가**: ``ka10001`` (주식기본정보요청), ``/api/dostk/stkinfo``, 바디
  ``{stk_cd}``. 응답 ``cur_prc`` 는 부호 붙은 값이라 ``strip_sign`` 으로 뗀다.
* **미체결**: ``ka10075`` (미체결요청), ``/api/dostk/acnt``, 바디
  ``{all_stk_tp:"0", trde_tp:"0", stex_tp:"0"}``. 리스트 키 ``oso``.

주문 API (키움 문서 + younghwan91/kiwoom-client 래퍼로 확인, 실호출 안 함)
====================================================================

* 경로는 셋 다 ``/api/dostk/ordr``. api-id 로 구분한다.
* **현금 매수 지정가**: ``kt10000``. **현금 매도 지정가**: ``kt10001``.
  **취소**: ``kt10003``.
* 매수/매도 바디: ``{dmst_stex_tp, stk_cd, ord_qty, ord_uv, trde_tp}``.
  - ``dmst_stex_tp`` 거래소구분 = ``"KRX"`` (기본). "NXT"/"SOR" 가능.
  - ``stk_cd`` 종목코드(6자리). ``ord_qty`` 주문수량(문자열). ``ord_uv`` 주문단가.
  - ``trde_tp`` 매매구분 = ``"0"`` 보통(=지정가). "3"=시장가. 우리는 **지정가만**.
* 취소 바디(공식 스펙 kt10003, krx-quant-core ``cancel_body`` 0.9.0+):
  ``{dmst_stex_tp, orig_ord_no, stk_cd, cncl_qty}`` — 원주문번호 필수, ``cncl_qty="0"`` 이면 잔량 전부.
  0.7.0 까지의 ``{org_ord_no, ord_qty}`` 바디는 실취소 14건이 모두 ``return_code == 2`` 였다.
* 성공 응답: ``return_code=0`` + ``ord_no`` (주문번호).

안전 가드 (코드 레벨 불변)
========================

1. **보유 종목 하드 차단** — 운영자가 환경변수 ``SCALP_HELD_STOCK_CODES``(쉼표 구분
   6자리 코드)로 적은 종목엔 어떤 주문도 못 나간다. **fail-closed**: 변수가 없거나 비면
   :func:`held_stock_codes` 가 :class:`HeldStockConfigError` 를 던져 가드·클라이언트가
   만들어지지 않는다(빈 차단 목록으로 도는 일이 없다). 계좌를 조회하면
   현재 보유 전체를 블록리스트에 **동적 병합**한다(:meth:`refresh_blocklist_from_account`).
2. **화이트리스트** — 등록 쌍의 후속주 코드만 허용. 비어 있지 않으면 그 외 전부 차단.
3. **수량 상한** — 주문당 ``max_qty``(기본 1주), 하드캡 ``max_qty_hard_cap``(10)는
   설정으로도 못 넘는다.
4. **가격 범위** — 참조가(현재가) 대비 ``price_band_pct``(±3%) 밖 지정가 거부.
5. **횟수 상한** — 종목당(``max_orders_per_code``)·일일(``max_orders_total``).

**dry-run 이 기본.** :meth:`submit` 은 ``live=True`` 를 명시해야만 진짜 POST 한다.
아니면 "이런 주문을 낼 것"만 만들어 반환·로깅하고 네트워크를 안 탄다.

주문 POST 는 **자동 재시도하지 않는다** — 통과했는지 모르는 주문을 다시 보내면 이중
발주 위험. 조회(read) 만 401 갱신 1회 재시도한다.

순수 부분은 krx-quant-core 에 있다
==================================

주문 값 객체(``OrderIntent``·``OrderResult``)·가드 판정(``OrderGuardConfig``·
``OrderGuard``)·취소 바디·프로토콜 상수·``normalize_code`` 는 daytrade-it 과 함께 쓰는
``krx_quant_core.execution``/``market.codes`` 로 옮겼다(판정 순서·사유 문자열까지 동일).
이 파일에는 **계좌에 묶인 것**(보유 종목 차단 목록 — 환경변수)과 **HTTP 전송**만 남는다. 기존 이름은
전부 여기서 그대로 import 된다.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, ClassVar, NamedTuple

import httpx
from krx_quant_core.execution import OrderBlocked as _CoreOrderBlocked
from krx_quant_core.execution import OrderGuard, OrderResult, cancel_body, evaluate_order
from krx_quant_core.execution import OrderGuardConfig as _CoreOrderGuardConfig
from krx_quant_core.execution import OrderIntent as _CoreOrderIntent

# 경로·api-id·바디 값은 kiwoom_spec 이 정본이다(실주문 확인 여부가 값 옆에 적혀 있다).
# 여기서 안 쓰는 이름(BUY/SELL_API_ID·TRDE_TP_LIMIT·KIWOOM_MOCK_BASE)도 기존 import 경로를
# 살리려고 재노출한다.
from krx_quant_core.execution.kiwoom_spec import (  # noqa: F401
    ACCOUNT_NO_API_ID,
    ACCOUNT_PATH,
    BALANCE_API_ID,
    BALANCE_ROWS_KEY,
    BUY_API_ID,
    CANCEL_API_ID,
    DEFAULT_EXCHANGE,
    KIWOOM_MOCK_BASE,
    ORDER_PATH,
    PRICE_API_ID,
    SELL_API_ID,
    STKINFO_PATH,
    TRDE_TP_LIMIT,
    UNFILLED_API_ID,
    UNFILLED_ROWS_KEY,
)

# 매수·매도 판별 필드 규칙의 정본은 코어다(사본 금지). 아직 공개 이름이 없어 그대로 가져온다.
from krx_quant_core.execution.kiwoom_broker import _side_from_row
from krx_quant_core.market.codes import normalize_code

# 환경변수 이름·읽기의 정본은 settings 다. 이름은 기존 import 경로(``kiwoom_order.HELD_CODES_ENV``)로도
# 계속 노출한다.
from ..settings import HELD_CODES_ENV, HELD_NAMES_ENV, HeldStockSettings  # noqa: F401 — 이름 재노출
from .kiwoom import (
    KIWOOM_BASE,
    KiwoomClient,
    KiwoomError,
    strip_sign,
)

__all__ = [
    "HELD_CODES_ENV",
    "HeldStockConfigError",
    "KiwoomOrderClient",
    "OrderBlocked",
    "OrderGuardConfig",
    "OrderIntent",
    "OrderLogSink",
    "OrderResult",
    "held_stock_codes",
    "normalize_code",
]

_JSON_CT = "application/json;charset=UTF-8"


class HeldStockConfigError(KiwoomError):
    """보유 종목 차단 목록(``SCALP_HELD_STOCK_CODES``)이 없거나 잘못됐다 — fail-closed."""


def held_stock_codes(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    """환경변수에서 하드 차단 종목 코드를 읽는다. 없거나 비었거나 형식이 틀리면 예외.

    빈 차단 목록으로 실주문 경로가 도는 것을 막는 fail-closed 문이다. 호출 때마다 읽는다.
    """
    raw = HeldStockSettings.from_env(environ).codes_raw.strip()
    if not raw:
        raise HeldStockConfigError(
            f"{HELD_CODES_ENV} 가 비어 있다 — 보유 종목 차단 목록 없이는 주문 클라이언트를 만들지 않는다"
            "(쉼표 구분 6자리 코드. 운영 호스트는 ~/.config/scalp-it/held.env)"
        )
    codes: set[str] = set()
    for tok in raw.replace(",", " ").split():
        bare = tok.upper().removeprefix("A")
        code = normalize_code(tok)
        if not (bare.isdigit() and len(bare) <= 6 and len(code) == 6):
            raise HeldStockConfigError(f"{HELD_CODES_ENV} 에 6자리 코드가 아닌 값이 있다")
        codes.add(code)
    if not codes:  # "," 처럼 토큰이 하나도 없는 값 — 빈 차단 목록은 허용하지 않는다
        raise HeldStockConfigError(f"{HELD_CODES_ENV} 에 코드가 하나도 없다")
    return frozenset(codes)


class _HeldCodes:
    """``always_blocked`` 용 디스크립터 — 클래스 속성을 읽을 때마다 환경변수를 확인한다."""

    def __get__(self, obj: object, owner: type | None = None) -> frozenset[str]:
        return held_stock_codes()


class _HeldNames(Mapping[str, str]):
    """종목명 표시용 선택 매핑(``SCALP_HELD_STOCK_NAMES``). 없으면 빈 매핑 — 차단과 무관."""

    @staticmethod
    def _load() -> dict[str, str]:
        out: dict[str, str] = {}
        for item in HeldStockSettings.from_env().names_raw.split(","):
            code, _, name = item.partition(":")
            code = normalize_code(code)
            if code and name.strip():
                out[code] = name.strip()
        return out

    def __getitem__(self, key: str) -> str:
        return self._load()[key]

    def __iter__(self):
        return iter(self._load())

    def __len__(self) -> int:
        return len(self._load())


HELD_STOCK_NAMES: Mapping[str, str] = _HeldNames()


class OrderBlocked(_CoreOrderBlocked, KiwoomError):
    """안전 가드가 주문을 막았다. 실계좌 사고 방지의 마지막 벽.

    코어 예외이면서 기존 ``except KiwoomError`` 에도 계속 잡힌다(다중상속).
    """


# --------------------------------------------------------------------- 설정

class OrderGuardConfig(_CoreOrderGuardConfig):
    """주문 안전 가드 파라미터. 보수적 기본값(코어와 같음) + **보유 종목 상시 차단(환경변수)**.

    코어는 블록리스트 기본이 비어 있고 ``always_blocked`` 를 무조건 병합한다. 여기서
    그걸 환경변수 :data:`HELD_CODES_ENV` 로 채운다(보유 종목은 무슨 설정을 줘도 빠지지
    않는다). 변수가 없거나 비면 **설정 객체 생성 자체가 예외**다(fail-closed).
    """

    always_blocked: ClassVar[frozenset[str]] = _HeldCodes()  # type: ignore[assignment]


# --------------------------------------------------------------------- 주문

class OrderIntent(_CoreOrderIntent):
    """낼(또는 낼 뻔한) 주문 하나. 종목명 표시는 선택 환경변수 표를 쓴다."""

    code_names: ClassVar[Mapping[str, str]] = HELD_STOCK_NAMES

    def api_id(self) -> str:
        # 코어는 키움 예외를 몰라 ValueError 를 던진다 — 기존 호출부 계약대로 KiwoomError 로.
        try:
            return super().api_id()
        except ValueError as exc:
            raise KiwoomError(str(exc)) from None


# --------------------------------------------------------------------- 백그라운드 잔고

#: 신규 진입이 가능한 구간의 백그라운드 잔고 갱신 주기(초). 키움 TR 한도(약 1회/초)의 절반 아래.
HOLDINGS_REFRESH_INTERVAL_S = 2.0
#: 신규 진입이 없는 구간(장 전·진입 마감 후·킬 발동)의 갱신 주기(초).
HOLDINGS_IDLE_INTERVAL_S = 30.0
#: 백그라운드 ``kt00018`` 한 번의 httpx timeout(초). 주문 POST 타임아웃과는 별개다.
HOLDINGS_REFRESH_TIMEOUT_S = 2.0
#: 연속 실패 때 지수 백오프 상한(초).
HOLDINGS_MAX_BACKOFF_S = 30.0
#: 이만큼 연속 실패하면 통지한다(복구 때도 통지).
HOLDINGS_FAIL_NOTICE_AFTER = 3


def holdings_backoff_s(fails: int, interval: float, cap: float = HOLDINGS_MAX_BACKOFF_S) -> float:
    """연속 실패 ``fails``(1부터) 뒤 다음 조회까지 쉴 시간 — interval·2·4·… 배, 상한 ``cap``."""
    return min(float(cap), float(interval) * 2 ** max(0, int(fails) - 1))


class _HoldingsSnapshot(NamedTuple):
    """마지막 **성공** 잔고 스냅샷 한 장. 스레드 간에 튜플 하나로 통째로 바꿔 끼운다(원자적).

    ``at`` 은 조회를 **시작한** 단조 시각이다(끝난 시각이 아니다) — 나이를 늘 크게 잰다(보수적).
    조회 실패는 스냅샷을 바꾸지 않고 사유만 따로 남긴다.
    """

    at: float
    rows: tuple[dict[str, Any], ...]


# --------------------------------------------------------------------- 클라이언트

class KiwoomOrderClient:
    """실계좌 주문 클라이언트. 안전 가드 통과분만, 그것도 ``live=True`` 라야 발주.

    토큰·httpx 는 :class:`~scalp_it.adapters.kiwoom.KiwoomClient` 를 그대로 재사용한다
    (인증 로직 중복 방지). 주문 POST 는 여기서만, 재시도 없이 한 번.
    """

    def __init__(
        self,
        appkey: str,
        secretkey: str,
        *,
        guard: OrderGuardConfig | None = None,
        client: httpx.Client | None = None,
        base_url: str = KIWOOM_BASE,
        sleep: float = 0.1,
        sleeper: Callable[[float], None] | None = None,
        on_order: Callable[[OrderResult], None] | None = None,
        clock: Callable[[], datetime] | None = None,
        verify_holdings_before_order: bool = True,
        holdings_ttl: float = 5.0,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        held_stock_codes()  # fail-closed: 차단 목록 없이는 클라이언트를 만들지 않는다
        self._auth = KiwoomClient(
            appkey, secretkey, client=client, base_url=base_url, sleep=0.0, sleeper=sleeper
        )
        self._client = self._auth._client
        self._base = base_url.rstrip("/")
        self._sleep = sleep
        self._sleeper = sleeper or time.sleep
        self._on_order = on_order
        #: 마지막 실발주·취소 POST 의 시각 — ``{"sent_at": µs, "post_ms": 왕복}``. 대기열 체결
        #: 모델의 주문 지연(hftbacktest ``IntpOrderLatency`` 식)을 실측 분포로 넣기 위해 남긴다.
        #: dry-run·차단이면 None(POST 가 없었다).
        self.last_timing: dict[str, Any] | None = None
        self._clock = clock or (lambda: datetime.now())  # noqa: DTZ005 — KST naive
        # 가드 판정 상태(설정 + 매수 전용 동적 차단 + 일일 횟수 카운터)는 코어 OrderGuard 가
        # 들고 있다. 시계는 이 클라이언트의 naive KST 시계를 그대로 넘긴다.
        #
        # N-1: 실시간 보유 동적 병합은 **매수(buy)에만** 적용하는 별도 집합
        # (OrderGuard.dynamic_buy_block). guard.blocklist(하드 보유 종목+설정)는 양방향 차단이지만,
        # 우리가 방금 매수해 보유가 된 후속주까지 거기에 넣으면 그 종목의 **청산 매도**까지
        # 막혀 실포지션이 무감시로 방치된다.
        self._order_guard = OrderGuard(
            guard or OrderGuardConfig(), clock=self._clock, code_names=HELD_STOCK_NAMES
        )
        self._account_no: str | None = None
        # 세션 시작 때 계좌 보유(:meth:`refresh_blocklist_from_account`). 불타기 예외(#27)가
        # 절대 풀지 않는 매수 차단이다 — 실행기가 연 포지션일 수 없는, 원래 들고 있던 종목.
        self._startup_held: frozenset[str] = frozenset()
        # 주문 직전 실시간 잔고조회로 보유종목 매수를 이중차단(fail-closed).
        self._verify_holdings = bool(verify_holdings_before_order)
        self._holdings_ttl = float(holdings_ttl)
        self._holdings_cache: list[dict[str, Any]] | None = None
        self._holdings_at: float = 0.0
        self._mono = monotonic or time.monotonic
        # 백그라운드 잔고 갱신(감사 A-07). 켜져 있으면 프레임 경로(submit·is_filled)는 HTTP 를
        # 타지 않고 이 스냅샷만 읽는다. 꺼져 있으면(기본) 예전처럼 동기 조회한다.
        self._bg_snapshot: _HoldingsSnapshot | None = None
        self._bg_error: str | None = None
        self._bg_thread: threading.Thread | None = None
        self._bg_stop = threading.Event()
        self._bg_wake = threading.Event()
        self._bg_gen = 0
        self._bg_interval = HOLDINGS_REFRESH_INTERVAL_S
        self._bg_max_age = float(holdings_ttl)

    @property
    def guard(self) -> OrderGuardConfig:
        """현재 가드 설정(장중 화이트리스트 병합분 포함)."""
        return self._order_guard.config

    @guard.setter
    def guard(self, config: OrderGuardConfig) -> None:
        self._order_guard.config = config

    # ----- 인증/HTTP ---------------------------------------------------------

    @property
    def token(self) -> str:
        return self._auth.token

    def _headers(self, api_id: str) -> dict[str, str]:
        return {
            "Content-Type": _JSON_CT,
            "authorization": f"Bearer {self.token}",
            "api-id": api_id,
        }

    def _read(self, path: str, api_id: str, body: dict, what: str,
              timeout: float | None = None) -> dict:
        """조회(read) 호출. 401 이면 토큰 1회 갱신 후 재시도. **주문엔 안 씀.**

        ``timeout`` 을 주면 이 호출만 그 httpx timeout 으로 보낸다(백그라운드 잔고 갱신용).
        """
        for attempt in range(2):
            if self._sleep:
                self._sleeper(self._sleep)
            extra: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
            resp = self._client.post(self._base + path, headers=self._headers(api_id), json=body,
                                     **extra)
            if resp.status_code == 401 and attempt == 0:
                self._auth.refresh_token()
                continue
            if resp.status_code >= 400:
                raise KiwoomError(f"{what} HTTP {resp.status_code}: {resp.text[:200]}")
            payload = resp.json()
            code = payload.get("return_code")
            if code is not None and int(code) != 0:
                raise KiwoomError(f"{what} 실패: return_code={code} {payload.get('return_msg')}")
            return payload
        raise KiwoomError(f"{what} 재시도 소진")

    # ----- 계좌/보유/현재가 --------------------------------------------------

    def account_number(self) -> str:
        """``ka00001`` 로 계좌번호 자동조회(캐시). 사용자가 손으로 안 넣게."""
        if self._account_no is None:
            payload = self._read(ACCOUNT_PATH, ACCOUNT_NO_API_ID, {}, "계좌번호 조회")
            self._account_no = str(payload.get("acctNo") or "").strip()
            if not self._account_no:
                raise KiwoomError("계좌번호 조회 응답에 acctNo 가 없다.")
        return self._account_no

    def masked_account(self) -> str:
        """로그·출력용 마스킹 계좌번호(비밀 노출 금지)."""
        no = self._account_no or ""
        if len(no) <= 4:
            return "****"
        return no[:4] + "*" * (len(no) - 4)

    def holdings(self, *, force: bool = False) -> list[dict[str, Any]]:
        """``kt00018`` 보유 종목 리스트. 코드는 6자리로 정규화. TTL 캐시.

        백그라운드 갱신이 켜져 있으면(``force`` 아님) HTTP 를 타지 않는다 — 마지막 성공 스냅샷이
        묵음 한도(:attr:`holdings_max_age`) 안이면 그것을, 아니면(묵음·성공 없음)
        :class:`KiwoomError` 를 던진다.
        호출부(``is_filled``·매수 직전 가드)는 이 예외를 이미 fail-safe/fail-closed 로 다룬다.
        """
        if not force and self.holdings_refresher_running:
            return list(self._fresh_snapshot_rows())
        now = self._mono()
        if (not force and self._holdings_cache is not None
                and (now - self._holdings_at) < self._holdings_ttl):
            return self._holdings_cache
        out = self._fetch_holdings()
        self._holdings_cache = out
        self._holdings_at = now
        return out

    def _fetch_holdings(self, *, timeout: float | None = None) -> list[dict[str, Any]]:
        """``kt00018`` 한 번 조회해 정규화한다(캐시 안 건드림)."""
        payload = self._read(
            ACCOUNT_PATH, BALANCE_API_ID, {"qry_tp": "1", "dmst_stex_tp": "KRX"}, "잔고 조회",
            timeout=timeout,
        )
        rows = payload.get(BALANCE_ROWS_KEY) or []
        out: list[dict[str, Any]] = []
        for row in rows:
            code = normalize_code(row.get("stk_cd"))
            if not code:
                continue
            out.append({
                "code": code,
                "name": str(row.get("stk_nm") or "").strip(),
                "qty": strip_sign(row.get("rmnd_qty")),
                "sellable": strip_sign(row.get("trde_able_qty")),
                "cur_prc": strip_sign(row.get("cur_prc")),
            })
        return out

    # ----- 백그라운드 잔고 갱신 (감사 A-07) -----------------------------------
    #
    # 왜: 매수 직전 잔고조회가 WebSocket on_frame 안에서 동기로 돌아, 키움 REST 가 느리면
    # (httpx timeout 30초) 틱 수신·PING 이 그만큼 멈췄다. 이제 데몬 스레드가 조회해 **마지막
    # 성공 스냅샷**을 바꿔 끼우고, 프레임 경로(가드·is_filled)는 그것만 읽는다(HTTP 0회).
    #
    # 주기: 신규 진입이 가능한 구간(``active()`` True)엔 ``interval``(2초), 아니면
    # ``idle_interval``(30초). 키움 TR 한도(약 1회/초, 버스트 2)의 절반 아래다. 매수 신호 때
    # 스냅샷이 ``interval`` 보다 묵었으면 가드가 즉시 갱신을 요청한다(가드는 기다리지 않는다).
    # 실패가 이어지면 지수 백오프(최대 30초), ``fail_notice_after`` 번 연속이면 통지·복구 때 통지.
    #
    # 묵음 한도(staleness bound) ``max_age`` — 마지막 **성공** 조회의 **시작** 시각 기준:
    #   기본 = interval + 2 × (조회 전 sleep + 백그라운드 조회 timeout) + 1초 여유
    #        = 2 + 2 × (0.1 + 2.0) + 1 = 7.2초.
    # 정상 운행에서 스냅샷 나이는 "직전 조회 시간 + interval + 지금 조회 시간" 을 넘지 않으므로
    # 조회가 timeout 안에 끝나는 한 한도에 닿지 않는다(톱니 모양 거짓 차단이 없다). 조회 한 번
    # 실패(429·타임아웃)는 마지막 성공 스냅샷을 지우지 않는다 — 한도 안이면 그대로 판정한다.
    # 한도를 넘었거나 성공 스냅샷이 아직 없으면 예전 "조회 실패"와 같은 사유로 매수를 거부한다
    # (fail-closed). 갱신 스레드가 죽거나 멈춰도 스냅샷이 묵어 가드가 닫힌다.
    #
    # 왜 안전한가: 이 가드는 "이미 보유한 종목을 또 사는" 사고를 막는 이중방어다. 보유가 바뀌는
    # 길은 체결뿐이고, 환경변수 보유 종목은 이 스냅샷과 무관하게 늘 막힌다. 예전 동기 경로도
    # 5초 TTL 캐시로 판정했다 — 한도를 7.2초로 늘린 대가는 "7초 안에 손으로 산 종목에 같은 신호"
    # 라는 좁은 틈이고, 얻는 것은 정상 운행의 거짓 차단 제거와 프레임 경로의 REST 제거다.
    # 주문 POST 는 여전히 호출 스레드에서 기존 타임아웃으로 한 번만 나간다(여기서 안 바꾼다).

    @property
    def holdings_refresher_running(self) -> bool:
        """갱신을 켰고 아직 안 껐다. 스레드가 죽었어도 True — 스냅샷이 묵어 가드가 닫힌다."""
        return self._bg_thread is not None

    @property
    def holdings_max_age(self) -> float:
        """백그라운드 스냅샷 묵음 한도(초). 갱신이 꺼져 있으면 동기 캐시 TTL."""
        return self._bg_max_age if self.holdings_refresher_running else self._holdings_ttl

    def refresh_holdings_snapshot(self, *, timeout: float | None = None,
                                  gen: int | None = None) -> bool:
        """잔고를 한 번 조회해 성공이면 스냅샷을 바꿔 끼운다. 실패는 사유만 남긴다(스냅샷 유지).

        ``gen`` 이 현재 세대와 다르면(그사이 멈춤·재시작) 결과를 버린다 — 늦게 끝난 조회가
        멈춘 뒤의 상태를 덮지 않게.
        """
        gen = self._bg_gen if gen is None else gen
        started = self._mono()
        try:
            rows = tuple(self._fetch_holdings(timeout=timeout))
        except Exception as exc:  # noqa: BLE001 — 어떤 실패든 사유로 남긴다(가드는 나이로 닫힌다)
            if gen == self._bg_gen:
                self._bg_error = f"{type(exc).__name__}: {exc}"
            return False
        if gen == self._bg_gen:
            self._bg_snapshot = _HoldingsSnapshot(started, rows)
            self._bg_error = None
        return True

    def request_holdings_refresh(self) -> None:
        """갱신 스레드를 깨워 곧 조회하게 한다. 기다리지 않는다(프레임 경로에서 불러도 된다)."""
        self._bg_wake.set()

    def start_holdings_refresher(
        self,
        interval: float = HOLDINGS_REFRESH_INTERVAL_S,
        *,
        idle_interval: float = HOLDINGS_IDLE_INTERVAL_S,
        timeout: float = HOLDINGS_REFRESH_TIMEOUT_S,
        max_age: float | None = None,
        max_backoff: float = HOLDINGS_MAX_BACKOFF_S,
        fail_notice_after: int = HOLDINGS_FAIL_NOTICE_AFTER,
        active: Callable[[], bool] | None = None,
        notice: Callable[[str], None] | None = None,
    ) -> None:
        """백그라운드 잔고 갱신 데몬 스레드를 띄운다(이미 돌면 무시).

        방금 동기로 받은 잔고(``holdings_ttl`` 안)가 있으면 첫 스냅샷으로 쓴다 — 기동 직후
        첫 갱신 전 매수 신호가 괜히 막히지 않게. 없으면 첫 성공 전까지 매수는 막힌다.
        """
        if self.holdings_refresher_running:
            return
        interval = max(0.01, float(interval))
        idle_interval = max(interval, float(idle_interval))
        floor = interval + 2 * (self._sleep + float(timeout))
        self._bg_max_age = floor + 1.0 if max_age is None else float(max_age)
        self._bg_interval = interval
        def _stderr(text: str) -> None:
            print(text, file=sys.stderr, flush=True)

        say = notice or _stderr
        self._bg_snapshot = None
        self._bg_error = None
        if (self._holdings_cache is not None
                and (self._mono() - self._holdings_at) < self._holdings_ttl):
            self._bg_snapshot = _HoldingsSnapshot(self._holdings_at, tuple(self._holdings_cache))
        self._bg_gen += 1
        gen = self._bg_gen
        stop = self._bg_stop = threading.Event()
        wake = self._bg_wake = threading.Event()

        def _active() -> bool:
            if active is None:
                return True
            try:
                return bool(active())
            except Exception:  # noqa: BLE001 — 판정 실패면 빠른 쪽(안전한 쪽)
                return True

        def _say(text: str) -> None:
            try:
                say(text)
            except Exception as exc:  # noqa: BLE001 — 통지 실패가 갱신을 멈추면 안 된다
                print(f"[주문] 잔고 갱신 통지 실패: {exc} — {text}", file=sys.stderr, flush=True)

        def _loop() -> None:
            fails = 0
            try:
                while not stop.is_set() and gen == self._bg_gen:
                    ok = self.refresh_holdings_snapshot(timeout=timeout, gen=gen)
                    if stop.is_set() or gen != self._bg_gen:
                        return
                    if ok:
                        if fails >= fail_notice_after:
                            _say(f"[주문] 잔고 갱신 복구 — 연속 실패 {fails}회 뒤 성공")
                        fails = 0
                        wait = interval if _active() else idle_interval
                        wake.wait(wait)
                        wake.clear()
                    else:
                        fails += 1
                        if fails == fail_notice_after:
                            _say(f"[주문][경보] 잔고 갱신 {fails}회 연속 실패: {self._bg_error}"
                                 f" — 스냅샷이 {self._bg_max_age:.1f}초를 넘기면 매수는 거부된다")
                        # 실패 중엔 매수 신호가 깨워도 백오프를 지킨다(브로커를 두드리지 않는다).
                        stop.wait(holdings_backoff_s(fails, interval, max_backoff))
                        wake.clear()
            except BaseException as exc:  # noqa: BLE001 — 스레드 죽음을 보이게 한다
                _say(f"[주문][경보] 잔고 갱신 스레드 종료: {exc!r} — 스냅샷이 묵어 매수는 거부된다")

        self._bg_thread = threading.Thread(target=_loop, name="kiwoom-holdings", daemon=True)
        self._bg_thread.start()

    def stop_holdings_refresher(self, timeout: float = 5.0) -> None:
        """갱신 스레드를 멈춘다. 이후 조회는 예전처럼 동기 경로로 돌아간다.

        조회가 ``timeout`` 보다 오래 걸려 join 이 먼저 끝나도, 세대가 바뀌어 늦은 결과는 버려진다.
        """
        self._bg_gen += 1
        self._bg_stop.set()
        self._bg_wake.set()
        t = self._bg_thread
        if t is not None:
            t.join(timeout)
        self._bg_thread = None
        self._bg_snapshot = None
        self._bg_error = None

    def _fresh_snapshot_rows(self) -> tuple[dict[str, Any], ...]:
        """묵음 한도 안의 마지막 성공 스냅샷 행. 아니면 :class:`KiwoomError`(호출부가 fail-closed).

        스냅샷이 ``interval`` 보다 묵었으면 갱신을 요청한다(기다리지 않는다).
        """
        snap = self._bg_snapshot
        err = self._bg_error
        tail = f" (마지막 조회 오류: {err})" if err else ""
        if snap is None:
            self.request_holdings_refresh()
            raise KiwoomError(f"백그라운드 잔고 스냅샷이 아직 없다{tail}")
        age = self._mono() - snap.at
        if age >= self._bg_interval:
            self.request_holdings_refresh()
        if age >= self._bg_max_age:
            raise KiwoomError(
                f"백그라운드 잔고 스냅샷이 {age:.1f}초 묵었다(한도 {self._bg_max_age:.1f}초){tail}")
        return snap.rows

    def _preorder_holdings_guard(self, intent: OrderIntent) -> str | None:
        """매수 직전 실시간 잔고조회로 보유종목을 이중차단. **fail-closed**.

        조회가 실패(타임아웃·에러)하면 주문을 거부한다 — fail-open(조회 실패 →
        주문 강행)이면 이중방어가 무의미. 조회 성공분은 블록리스트에 병합한다.

        백그라운드 갱신이 켜져 있으면 HTTP 없이 스냅샷만 읽는다. 성공 스냅샷이 없거나
        묵음 한도(:attr:`holdings_max_age`)를 넘었으면 같은 "잔고조회 실패 → fail-closed" 사유로
        거부한다.
        """
        if not self._verify_holdings or intent.side != "buy":
            return None
        try:
            held = {h["code"] for h in self.holdings()}
        except (KiwoomError, httpx.HTTPError, ValueError, KeyError) as exc:
            return f"주문 직전 잔고조회 실패 → fail-closed 로 주문 거부: {exc}"
        # N-1: 동적 보유분은 **매수 전용** 집합에 병합(guard.blocklist 를 건드리지 않는다).
        return self._order_guard.holdings_reason(intent, held)

    def _own_add_on_reason(self, intent: OrderIntent, ref_price: float | None,
                           own_qty: int) -> str | None:
        """실행기 자신의 포지션에 대한 불타기 추가매수 판정(#27). None 이면 통과.

        추가매수 종목은 정의상 이미 보유 중이라 일반 경로(:meth:`_preorder_holdings_guard`)는
        늘 막는다. 이 경로는 그 종목 **하나만** 보유 차단에서 빼되, 아래를 전부 만족할 때만이다.

        1. 환경변수 보유 종목·설정 블록리스트(``guard.blocklist``)가 아니다 — 양방향 절대 차단.
        2. 세션 시작 때 계좌에 있던 종목이 아니다(:meth:`refresh_blocklist_from_account`) — 절대 차단.
        3. 잔고 스냅샷이 신선하다(묵음·조회 실패면 일반 경로와 같은 사유로 fail-closed).
        4. 계좌의 그 종목 수량이 실행기가 들고 있다고 믿는 수량(``own_qty``)과 **정확히 같다** —
           다르면 손으로 산(또는 외부) 주식이 섞였거나 장부가 어긋난 것이므로 막는다.

        "이 실행기가 오늘 연 포지션의 추가매수" 라는 사실 자체는 호출부(:class:`OrderExecutor`
        ``_maybe_pyramid``)만 안다 — 그 밖의 매수는 이 경로를 타지 않는다. 다른 보유 종목은
        평소처럼 매수 차단 집합에 병합하고, 나머지 판정(화이트리스트·수량·가격·횟수)은 코어
        :func:`evaluate_order` 그대로다.
        """
        og = self._order_guard
        code = intent.code
        if code in og.config.blocklist:
            return self.guard_reason(intent, ref_price)   # "블록리스트 차단" — 예외 없음
        if not self._verify_holdings:
            # 잔고 검증이 꺼져 있으면 일반 경로가 실시간 보유 차단을 하지 않는다 — 예전 그대로.
            return self._preorder_holdings_guard(intent) or self.guard_reason(intent, ref_price)
        if code in self._startup_held:
            return f"불타기 예외 불가 — 세션 시작 때 이미 보유한 종목(매수 차단) — {code}"
        try:
            rows = self.holdings()
            acct_qty = sum(int(h.get("qty") or 0) for h in rows if h["code"] == code)
            others = {h["code"] for h in rows} - {code}
        except (KiwoomError, httpx.HTTPError, ValueError, KeyError) as exc:
            return f"주문 직전 잔고조회 실패 → fail-closed 로 주문 거부: {exc}"
        if acct_qty != int(own_qty):
            return (f"불타기 예외 불가 — 계좌 보유 {acct_qty}주 ≠ 실행기 보유 {int(own_qty)}주"
                    f"(수동·외부 보유 혼입 또는 장부 불일치 의심, 매수 차단) — {code}")
        if others:
            og.block_buys(others)
        og.observe_day()
        return evaluate_order(
            intent, ref_price, og.config,
            dynamic_buy_block=og.dynamic_buy_block - {code},
            orders_total=og.count_total, orders_by_code=og.count_by_code,
            code_names=HELD_STOCK_NAMES,
        )

    def allow_codes(self, codes: Sequence[str]) -> None:
        """장중에 붙은 종목을 주문 화이트리스트에 더한다.

        대장 스캔·돌발재료로 감시에 들어온 종목은 장전 화이트리스트에 없다. 이걸
        안 하면 신호는 나는데 주문이 전부 차단된다.
        """
        self._order_guard.allow_codes(codes)

    def refresh_blocklist_from_account(self) -> set[str]:
        """계좌 보유 전체를 **매수 차단** 집합에 동적 병합. 보유 종목 매수 사고를 이중 차단.

        N-1: 청산 매도까지 막지 않도록 guard.blocklist(양방향) 가 아니라 매수 전용
        집합(``OrderGuard.dynamic_buy_block``)에 병합한다. 환경변수 보유 종목만 양방향 차단.

        반환: 새로 추가된 보유 코드 집합.
        """
        held = self._order_guard.block_buys([h["code"] for h in self.holdings()])
        self._startup_held = self._startup_held | frozenset(held)
        return held

    def current_price(self, code: str) -> int:
        """``ka10001`` 현재가(부호 제거). 가격 범위 가드·참조가로 쓴다."""
        payload = self._read(STKINFO_PATH, PRICE_API_ID, {"stk_cd": normalize_code(code)}, "현재가 조회")
        return strip_sign(payload.get("cur_prc"))

    def unfilled_orders(self, code: str | None = None) -> list[dict[str, Any]]:
        """``ka10075`` 미체결 리스트. 코드 주면 그 종목만.

        ``side`` 는 ``buy``·``sell``, 응답으로 못 가르면 None — 호출부는 None 을 추측하지 않는다.
        """
        payload = self._read(
            ACCOUNT_PATH, UNFILLED_API_ID,
            {"all_stk_tp": "0", "trde_tp": "0", "stex_tp": "0"}, "미체결 조회",
        )
        rows = payload.get(UNFILLED_ROWS_KEY) or []
        out: list[dict[str, Any]] = []
        want = normalize_code(code) if code else None
        for row in rows:
            c = normalize_code(row.get("stk_cd"))
            if want and c != want:
                continue
            out.append({
                "ord_no": str(row.get("ord_no") or "").strip(),
                "code": c,
                "side": _side_from_row(row),
                "name": str(row.get("stk_nm") or "").strip(),
                "unfilled_qty": strip_sign(row.get("oso_qty") or row.get("ord_remnq")),
                "raw": dict(row),
            })
        return out

    def is_filled(self, ord_no: str, code: str | None = None) -> bool:
        """매수 체결 확인 — **잔고에 해당 종목이 잡히면** 체결로 본다(N-3).

        '미체결 목록에 없음' 만으로 체결을 단정하면 **취소·거부 주문도 체결로 오판**해
        무보유 매도(→ 거부 → N-2 크래시)로 이어진다. 그래서 잔고조회를 1차 근거로
        삼는다. 우리는 보유 종목을 하드 차단하므로, 대기 매수 중 잔고에 그 종목이
        새로 잡혔다면 그것은 우리 매수의 체결이다.

        * ``code`` 주어짐: 잔고에 그 종목 수량>0 이면 체결. 없으면 미체결(보수).
          조회 실패 시 체결로 단정하지 않고 ``False``.
        * ``code`` 없음(옛 경로): 잔고를 못 좁히므로 미체결 목록 부재로 근사하되,
          이 경로는 취소·거부 오판 위험이 있으니 호출부는 되도록 code 를 넘길 것.
        """
        norm = normalize_code(code) if code else None
        if norm:
            try:
                for h in self.holdings():
                    if h["code"] == norm and int(h.get("qty") or 0) > 0:
                        return True
            except (KiwoomError, httpx.HTTPError, ValueError, KeyError):
                return False   # 조회 실패 → 체결 단정 안 함(fail-safe)
            return False       # 잔고에 없음 → 아직 미체결(취소·거부 오판 방지)
        return not any(o["ord_no"] == str(ord_no) for o in self.unfilled_orders(code))

    # ----- 가드 판정 ---------------------------------------------------------

    def guard_reason(self, intent: OrderIntent, ref_price: float | None) -> str | None:
        """주문을 막을 사유. None 이면 통과. **dry-run 에서도 항상 돈다.**

        판정 순서(코드 형식 → 블록리스트 → 동적 매수차단 → 화이트리스트 → 수량 → 가격 →
        횟수)와 사유 문자열은 코어 :class:`~krx_quant_core.execution.OrderGuard` 에 있다.

        **매도에는 주문당 수량 상한(``max_qty``)과 횟수 상한을 걸지 않는다.** 둘 다 새 위험을
        늘리지 않으려는 문턱인데 매도는 위험을 줄인다. 걸어 두면 불타기로 2주가 된 포지션의
        손절이 "수량 상한(1) 초과"로 매 틱 거부되고, 왕복 두 번을 한 종목은 세 번째 손절이
        "횟수 상한"에 막힌다. 하드캡·블록리스트·화이트리스트·가격밴드는 매도에도 그대로다.
        매도도 횟수에는 **센다** — 그만큼 새 매수가 일찍 막힌다(보수적인 쪽).
        """
        if intent.side == "sell":
            cfg = self._order_guard.config
            relaxed = replace(cfg, max_qty=cfg.max_qty_hard_cap,
                              max_orders_per_code=0, max_orders_total=0)
            return evaluate_order(intent, ref_price, relaxed,
                                  dynamic_buy_block=self._order_guard.dynamic_buy_block)
        return self._order_guard.reason(intent, ref_price)

    def restore_order_counts(self, codes: Iterable[str]) -> int:
        """재시작 전에 낸 오늘 주문을 횟수 상한에 다시 센다 → 센 건수.

        카운터는 메모리에만 있다. 크래시 재시작마다 0 이 되면 "하루 20회"가 재시작 횟수만큼
        곱해진다.
        """
        n = 0
        for code in codes:
            self._order_guard.record_order(normalize_code(code))
            n += 1
        return n

    # ----- 발주 --------------------------------------------------------------

    def submit(
        self,
        intent: OrderIntent,
        *,
        live: bool = False,
        ref_price: float | None = None,
        own_add_on_qty: int | None = None,
    ) -> OrderResult:
        """주문을 낸다. **기본은 dry-run** — ``live=True`` 라야 진짜 POST.

        어떤 경우든 안전 가드를 먼저 통과해야 한다(dry-run 에서도). 막히면
        ``blocked`` 결과를 돌려주고 절대 POST 하지 않는다.

        매수는 **주문 직전 실시간 잔고조회(fail-closed)** 로 보유종목을 한 번 더
        차단한다 — 환경변수 보유 종목 + 현재 보유 전종목. dry-run 도 동일 경로.

        ``own_add_on_qty`` 는 실행기가 **자기가 연 포지션**에 불타기 추가매수를 낼 때만 준다
        (그 포지션의 현재 보유 수량). 그때만 :meth:`_own_add_on_reason` 이 그 종목 하나를
        보유 차단에서 뺀다(#27). 그 밖의 매수는 None — 보유 종목이면 늘 막힌다.
        """
        self.last_timing = None
        if own_add_on_qty is not None and intent.side == "buy":
            reason = self._own_add_on_reason(intent, ref_price, own_add_on_qty)
        else:
            reason = (self._preorder_holdings_guard(intent)
                      or self.guard_reason(intent, ref_price))
        if reason is not None:
            result = OrderResult(intent=intent, dry_run=not live, submitted=False,
                                 blocked=True, blocked_reason=reason)
            self._notify(result)
            return result

        # 가드 통과 → 횟수 소진(dry-run 도 리허설로 카운트).
        self._order_guard.record_order(intent.code)

        if not live:
            # dry-run: POST 안 함. 낼 주문만 만들어 반환·로깅.
            result = OrderResult(intent=intent, dry_run=True, submitted=False)
            self._notify(result)
            return result

        # ---- 실발주 (live=True) : 재시도 없이 한 번만 POST ----
        if self._sleep:
            self._sleeper(self._sleep)
        resp = self._post_timed(intent.api_id(), intent.body())
        if resp.status_code >= 400:
            raise KiwoomError(f"주문 HTTP {resp.status_code}: {resp.text[:200]}")
        payload = resp.json()
        rc = payload.get("return_code")
        rc_int = int(rc) if rc is not None else None
        result = OrderResult(
            intent=intent, dry_run=False, submitted=True,
            ord_no=(str(payload.get("ord_no")).strip() if payload.get("ord_no") else None),
            return_code=rc_int, return_msg=str(payload.get("return_msg") or ""),
        )
        self._notify(result)
        if rc_int is not None and rc_int != 0:
            raise KiwoomError(f"주문 실패: return_code={rc} {result.return_msg}")
        return result

    def cancel(
        self,
        ord_no: str,
        code: str,
        qty: int,
        *,
        exchange: str = DEFAULT_EXCHANGE,
        live: bool = False,
    ) -> OrderResult:
        """미체결 주문 취소(``kt10003``). dry-run 기본."""
        code = normalize_code(code)
        intent = OrderIntent(side="cancel", code=code, qty=int(qty), price=0, exchange=exchange)
        self.last_timing = None
        if not live:
            result = OrderResult(intent=intent, dry_run=True, submitted=False)
            self._notify(result)
            return result
        body = cancel_body(ord_no, code, qty, exchange)
        if self._sleep:
            self._sleeper(self._sleep)
        resp = self._post_timed(CANCEL_API_ID, body)
        if resp.status_code >= 400:
            raise KiwoomError(f"취소 HTTP {resp.status_code}: {resp.text[:200]}")
        payload = resp.json()
        rc = payload.get("return_code")
        rc_int = int(rc) if rc is not None else None
        result = OrderResult(
            intent=intent, dry_run=False, submitted=True,
            ord_no=(str(payload.get("ord_no")).strip() if payload.get("ord_no") else str(ord_no)),
            return_code=rc_int, return_msg=str(payload.get("return_msg") or ""),
        )
        self._notify(result)
        return result

    # ----- 편의 --------------------------------------------------------------

    def buy_limit(self, code: str, qty: int, price: int, *, live: bool = False,
                  ref_price: float | None = None, exchange: str = DEFAULT_EXCHANGE,
                  own_add_on_qty: int | None = None) -> OrderResult:
        intent = OrderIntent(side="buy", code=normalize_code(code), qty=int(qty),
                             price=int(price), exchange=exchange)
        return self.submit(intent, live=live, ref_price=ref_price, own_add_on_qty=own_add_on_qty)

    def sell_limit(self, code: str, qty: int, price: int, *, live: bool = False,
                   ref_price: float | None = None, exchange: str = DEFAULT_EXCHANGE) -> OrderResult:
        intent = OrderIntent(side="sell", code=normalize_code(code), qty=int(qty),
                             price=int(price), exchange=exchange)
        return self.submit(intent, live=live, ref_price=ref_price)

    def _post_timed(self, api_id: str, body: dict) -> Any:
        """주문 POST 한 번 + 보낸 시각·왕복 ms 를 ``last_timing`` 에 남긴다(헤더 생성은 뺀다)."""
        headers = self._headers(api_id)
        sent_at = datetime.now()  # noqa: DTZ005 — KST naive, 프로젝트 표준
        t0 = time.perf_counter()
        resp = self._client.post(self._base + ORDER_PATH, headers=headers, json=body)
        self.last_timing = {
            "sent_at": sent_at.isoformat(sep=" ", timespec="microseconds"),
            "post_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
        return resp

    def _notify(self, result: OrderResult) -> None:
        if self._on_order is not None:
            self._on_order(result)


# --------------------------------------------------------------------- 로그 sink

class OrderLogSink:
    """주문(및 dry-run·차단) 이벤트를 파일에 JSON 한 줄씩 append + stdout.

    **비밀(토큰·계좌번호)은 절대 남기지 않는다.** 종목·수량·가격·매수매도만.
    """

    def __init__(self, path: str | Path = "data/pair_orders.log", *, echo: bool = True) -> None:
        self.path = Path(path)
        self.echo = echo
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, result: OrderResult, timing: dict[str, Any] | None = None) -> None:
        rec = result.to_record()
        if timing:
            rec.update(timing)
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        if self.echo:
            print("[주문] " + self._human(result), flush=True)

    def passed_codes(self, day: date, *, live: bool) -> list[str]:
        """``day`` 에 가드를 통과한 매수·매도의 종목코드(주문마다 하나).

        취소는 원래 안 센다. 실발주와 dry-run 은 따로 센다 — 리허설이 실주문 한도를 먹지 않게.
        파일이 없으면 빈 목록이고, **있는데 못 읽으면 예외**다(호출부가 실행기를 끈다).
        """
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            return []
        out: list[str] = []
        for line in lines:
            if not line.startswith('{"ts":"' + day.isoformat()):
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if (rec.get("side") in ("buy", "sell") and not rec.get("blocked")
                    and bool(rec.get("dry_run")) is not live):
                out.append(str(rec.get("code") or ""))
        return out

    @staticmethod
    def _human(result: OrderResult) -> str:
        if result.blocked:
            return f"🚫 차단 — {result.intent.describe()}  ({result.blocked_reason})"
        if result.dry_run:
            return f"🧪 DRY-RUN(발주 안 함) — {result.intent.describe()}"
        tag = "✅ 발주" if result.ok else f"❌ 실패(rc={result.return_code})"
        no = f"  주문#{result.ord_no}" if result.ord_no else ""
        return f"{tag} — {result.intent.describe()}{no}"
