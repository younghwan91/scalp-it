"""환경변수 정문 — ``src/`` 에서 ``os.environ`` 을 읽는 곳은 이 모듈 하나다.

설계·인벤토리는 ``docs/design/typed-config-and-schemas.md``.

규칙:

* **호출 때 읽는다.** 어떤 값도 import 시점에 캐시하지 않는다. 테스트는 함수를 부르기 직전에
  ``monkeypatch.setenv`` 를 하고, 운영 런처는 프로세스마다 ``.env`` 를 export 한다 — import 시점
  읽기는 두 경우 모두 조용히 다른 값을 쓰게 만든다. 그래서 각 묶음은 ``from_env(environ=None)``
  클래스 메서드로만 만든다(``None`` 이면 그 순간의 ``os.environ``).
* **의미를 바꾸지 않는다.** 각 ``from_env`` 는 옮겨 오기 전 호출부의 식(기본값·``or`` 폴백·
  ``strip``·빈 문자열 처리)을 그대로 옮긴 것이다. 검증·예외(예: 보유 종목 차단 목록의
  fail-closed)는 계약을 가진 원래 모듈에 남기고, 여기서는 원문 값만 모은다.
* **비밀은 repr 에 싣지 않는다.** 키·DSN·웹훅 필드는 ``repr=False`` 다.
* stdlib ``dataclasses`` 만 쓴다(새 의존성 없음).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

__all__ = [
    "AlertSettings",
    "CollectorSettings",
    "DEFAULT_NEWS_DB_PATH",
    "DatabaseSettings",
    "HELD_CODES_ENV",
    "HELD_NAMES_ENV",
    "HeldStockSettings",
    "KiwoomSettings",
    "LLMSettings",
    "NewsSettings",
    "environ_snapshot",
]

# ------------------------------------------------------------------ 환경변수 이름

KR_QUANT_DB_ENV = "KR_QUANT_DB"

KIWOOM_APP_KEY_ENV = "KIWOOM_APP_KEY"
KIWOOM_APP_SECRET_ENV = "KIWOOM_APP_SECRET"
KIWOOM_APP_KEY_2_ENV = "KIWOOM_APP_KEY_2"
KIWOOM_APP_SECRET_2_ENV = "KIWOOM_APP_SECRET_2"
PAIR_DETECT_APP_KEY_ENV = "PAIR_DETECT_APP_KEY"
PAIR_DETECT_APP_SECRET_ENV = "PAIR_DETECT_APP_SECRET"

#: 하드 차단 코드의 환경변수. 쉼표(또는 공백) 구분 6자리 코드. **레포에 값을 두지 않는다** —
#: 운영 호스트의 ``~/.config/scalp-it/held.env`` 에만 있다(``pair_detect_daily.sh`` 가 읽는다).
HELD_CODES_ENV = "SCALP_HELD_STOCK_CODES"
#: 선택. ``코드:이름`` 쉼표 구분 — 로그 표시용일 뿐 차단과 무관하다.
HELD_NAMES_ENV = "SCALP_HELD_STOCK_NAMES"

PAIR_ALERT_DISCORD_WEBHOOK_ENV = "PAIR_ALERT_DISCORD_WEBHOOK"
SCALP_QUOTE_EVENTS_ENV = "SCALP_QUOTE_EVENTS"
SWING_NEWS_DB_ENV = "SWING_NEWS_DB"

SWING_LLM_PROVIDER_ENV = "SWING_LLM_PROVIDER"
SWING_LLM_MODEL_ENV = "SWING_LLM_MODEL"
SWING_LLM_API_KEY_ENV = "SWING_LLM_API_KEY"
SWING_LLM_TIMEOUT_ENV = "SWING_LLM_TIMEOUT"
#: provider 별 키 환경변수. ``SWING_LLM_API_KEY`` 가 있으면 그것이 우선이다.
LLM_PROVIDER_KEY_ENVS: Mapping[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}

#: ``SWING_NEWS_DB`` 가 없을 때의 뉴스 SQLite 경로.
DEFAULT_NEWS_DB_PATH = "data/news.db"


def _source(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    """``None`` 이면 **지금** 의 ``os.environ``. 모듈 전역에 붙잡아 두지 않는다."""
    return os.environ if environ is None else environ


def environ_snapshot(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """환경 전체의 복사본 — 몇 개를 덮어써서 ``*_from_env(env)`` 에 넘기는 호출부용."""
    return dict(_source(environ))


# ------------------------------------------------------------------ DB


@dataclass(frozen=True)
class DatabaseSettings:
    """``KR_QUANT_DB`` — TimescaleDB PRIMARY DSN. 없으면 ``None`` (빈 문자열은 그대로 둔다)."""

    dsn: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> DatabaseSettings:
        return cls(dsn=_source(environ).get(KR_QUANT_DB_ENV))

    def resolve(self, dsn: str | None) -> str | None:
        """``--dsn`` 같은 명시 값이 우선, 비었으면 ``KR_QUANT_DB`` — 옛 ``dsn or os.environ.get(...)``."""
        return dsn or self.dsn


# ------------------------------------------------------------------ 키움


@dataclass(frozen=True)
class KiwoomSettings:
    """키움 앱키 묶음 — 기본 키, 두 번째 키(정원 2배), 감지기 전용 키.

    기본 키·전용 키는 **strip 하지 않은** 원문이다(``api_credentials`` 가 strip 한다. 장중 감시자는
    원문의 참/거짓만 본다 — 옮기기 전과 같다). 두 번째 키는 옛 호출부처럼 strip 한 값이다.
    """

    app_key: str = field(default="", repr=False)
    app_secret: str = field(default="", repr=False)
    app_key_2: str = field(default="", repr=False)
    app_secret_2: str = field(default="", repr=False)
    pair_detect_app_key: str = field(default="", repr=False)
    pair_detect_app_secret: str = field(default="", repr=False)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> KiwoomSettings:
        src = _source(environ)
        return cls(
            app_key=str(src.get(KIWOOM_APP_KEY_ENV) or ""),
            app_secret=str(src.get(KIWOOM_APP_SECRET_ENV) or ""),
            app_key_2=str(src.get(KIWOOM_APP_KEY_2_ENV) or "").strip(),
            app_secret_2=str(src.get(KIWOOM_APP_SECRET_2_ENV) or "").strip(),
            pair_detect_app_key=str(src.get(PAIR_DETECT_APP_KEY_ENV) or ""),
            pair_detect_app_secret=str(src.get(PAIR_DETECT_APP_SECRET_ENV) or ""),
        )

    @property
    def has_dedicated_detector_key(self) -> bool:
        """``PAIR_DETECT_APP_KEY`` 가 비어 있지 않다(시크릿은 보지 않는다 — 옛 판정과 같다)."""
        return bool(self.pair_detect_app_key)

    @property
    def dual_key(self) -> bool:
        """두 번째 키·시크릿이 둘 다 있다(strip 뒤)."""
        return bool(self.app_key_2 and self.app_secret_2)

    def detector_credentials_env(self) -> dict[str, str]:
        """감지기·주문 실행기용 ``api_credentials`` 입력 — **전용 키 우선**, 없으면 기본 키.

        전용 키가 있으면 시크릿은 ``PAIR_DETECT_APP_SECRET`` (없으면 빈 값 → ``api_credentials`` 가
        거부)이고 기본 시크릿으로 폴백하지 않는다. 옛 ``env = dict(os.environ)`` 덮어쓰기와 같다.
        """
        if self.has_dedicated_detector_key:
            return {
                KIWOOM_APP_KEY_ENV: self.pair_detect_app_key,
                KIWOOM_APP_SECRET_ENV: self.pair_detect_app_secret,
            }
        return {KIWOOM_APP_KEY_ENV: self.app_key, KIWOOM_APP_SECRET_ENV: self.app_secret}


# ------------------------------------------------------------------ 보유 종목 차단


@dataclass(frozen=True)
class HeldStockSettings:
    """보유 종목 차단 목록 원문. 파싱·fail-closed 는 ``adapters.kiwoom_order.held_stock_codes``.

    차단 판정의 정본은 그 함수다(``HeldStockConfigError``). 여기서 파싱하지 않는 이유: 예외 타입과
    메시지를 테스트가 고정하고, 차단 목록이 비면 주문 클라이언트 생성을 거부하는 계약이 그 모듈에 있다.
    """

    codes_raw: str = ""
    names_raw: str = ""

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> HeldStockSettings:
        src = _source(environ)
        return cls(
            codes_raw=src.get(HELD_CODES_ENV) or "",
            names_raw=src.get(HELD_NAMES_ENV) or "",
        )


# ------------------------------------------------------------------ 알림·수집


@dataclass(frozen=True)
class AlertSettings:
    """``PAIR_ALERT_DISCORD_WEBHOOK`` — 없으면 ``None`` (Discord sink 비활성)."""

    discord_webhook: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> AlertSettings:
        return cls(discord_webhook=_source(environ).get(PAIR_ALERT_DISCORD_WEBHOOK_ENV))


@dataclass(frozen=True)
class CollectorSettings:
    """``SCALP_QUOTE_EVENTS`` — 정확히 ``"0"`` (앞뒤 공백 무시)일 때만 끈다. 없거나 빈 값이면 켬."""

    quote_events: bool = True

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> CollectorSettings:
        raw = _source(environ).get(SCALP_QUOTE_EVENTS_ENV, "1")
        return cls(quote_events=raw.strip() != "0")


@dataclass(frozen=True)
class NewsSettings:
    """``SWING_NEWS_DB`` — 없거나 비면 :data:`DEFAULT_NEWS_DB_PATH`."""

    news_db_path: str = DEFAULT_NEWS_DB_PATH

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> NewsSettings:
        return cls(news_db_path=_source(environ).get(SWING_NEWS_DB_ENV) or DEFAULT_NEWS_DB_PATH)


# ------------------------------------------------------------------ LLM


@dataclass(frozen=True)
class LLMSettings:
    """``SWING_LLM_*`` 원문. 조립·검증 순서(모르는 provider → 모델 → 키 → 타임아웃)는
    ``score.provider.provider_from_env`` 에 남긴다 — 오류 메시지 순서가 바뀌지 않게.

    * ``provider`` — ``SWING_LLM_PROVIDER`` (기본 ``gemini``), strip·소문자. 빈 값은 빈 문자열 그대로.
    * ``model`` — ``SWING_LLM_MODEL`` 원문, 없으면 ``None``. fake 는 키가 **없을 때만** ``fake-1``,
      나머지는 빈 값도 기본 모델로 폴백한다(옛 식 그대로 ``provider_from_env`` 가 처리).
    * ``timeout_raw`` — ``SWING_LLM_TIMEOUT`` 원문(기본 ``"60"``). float 변환은 :attr:`timeout`
      에서 한다 — 여기서 변환하면 잘못된 값의 오류가 provider 오류보다 먼저 나서 순서가 바뀐다.
    """

    provider: str = "gemini"
    model: str | None = None
    api_key: str | None = field(default=None, repr=False)
    provider_api_keys: Mapping[str, str | None] = field(default_factory=dict, repr=False)
    timeout_raw: str = "60"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> LLMSettings:
        src = _source(environ)
        return cls(
            provider=src.get(SWING_LLM_PROVIDER_ENV, "gemini").strip().lower(),
            model=src.get(SWING_LLM_MODEL_ENV),
            api_key=src.get(SWING_LLM_API_KEY_ENV),
            provider_api_keys={env: src.get(env) for env in LLM_PROVIDER_KEY_ENVS.values()},
            timeout_raw=src.get(SWING_LLM_TIMEOUT_ENV, "60"),
        )

    def key_for(self, key_env: str) -> str | None:
        """``SWING_LLM_API_KEY`` 우선, 비었으면 provider 별 키(``key_env``)."""
        return self.api_key or self.provider_api_keys.get(key_env)

    @property
    def timeout(self) -> float:
        return float(self.timeout_raw)
