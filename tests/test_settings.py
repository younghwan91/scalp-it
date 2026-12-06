"""``scalp_it.settings`` — 환경변수 정문이 옮기기 전 호출부의 해석을 그대로 재현하는지.

옮기기 전의 식(기본값·``or`` 폴백·strip·빈 값 처리)을 케이스마다 적어 두고 같은 결과를 확인한다.
마지막 테스트는 재발 방지 가드다 — ``src/`` 에서 ``os.environ``·``os.getenv`` 를 직접 읽는 곳이
``settings.py`` 밖에 다시 생기면 실패한다.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from scalp_it import settings as S
from scalp_it.settings import (
    AlertSettings,
    CollectorSettings,
    DatabaseSettings,
    HeldStockSettings,
    KiwoomSettings,
    LLMSettings,
    NewsSettings,
    environ_snapshot,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "scalp_it"


# ------------------------------------------------------------------ 지연 읽기(import 시점 캐시 금지)


def test_reads_environment_at_call_time_not_import_time(monkeypatch):
    """모듈은 이미 import 됐다 — 그 뒤의 setenv 가 다음 from_env 에 보여야 한다."""
    monkeypatch.setenv("KR_QUANT_DB", "sqlite-a.db")
    assert DatabaseSettings.from_env().dsn == "sqlite-a.db"
    monkeypatch.setenv("KR_QUANT_DB", "sqlite-b.db")
    assert DatabaseSettings.from_env().dsn == "sqlite-b.db"
    monkeypatch.setenv("SCALP_QUOTE_EVENTS", "0")
    assert CollectorSettings.from_env().quote_events is False
    monkeypatch.delenv("SCALP_QUOTE_EVENTS")
    assert CollectorSettings.from_env().quote_events is True


def test_explicit_mapping_ignores_process_environment(monkeypatch):
    monkeypatch.setenv("KR_QUANT_DB", "from-process")
    assert DatabaseSettings.from_env({}).dsn is None
    assert DatabaseSettings.from_env({"KR_QUANT_DB": "given"}).dsn == "given"


def test_environ_snapshot_is_an_independent_copy(monkeypatch):
    monkeypatch.setenv("SCALP_SETTINGS_TEST_X", "1")
    snap = environ_snapshot()
    assert snap["SCALP_SETTINGS_TEST_X"] == "1"
    snap["SCALP_SETTINGS_TEST_X"] = "2"
    assert environ_snapshot()["SCALP_SETTINGS_TEST_X"] == "1"


# ------------------------------------------------------------------ DB


def test_database_dsn_missing_is_none():
    # conftest 가 KR_QUANT_DB 를 지운다. 옛 os.environ.get("KR_QUANT_DB") 와 같이 None.
    assert DatabaseSettings.from_env().dsn is None


@pytest.mark.parametrize(
    ("given", "env", "want"),
    [
        ("cli.db", "env.db", "cli.db"),   # --dsn 우선
        (None, "env.db", "env.db"),
        ("", "env.db", "env.db"),         # 빈 --dsn 은 없는 것과 같다(옛 `or`)
        (None, None, None),
        ("", "", ""),                     # 옛 `"" or ""` == ""
    ],
)
def test_database_resolve_matches_old_or_fallback(given, env, want):
    environ = {} if env is None else {"KR_QUANT_DB": env}
    old = given or environ.get("KR_QUANT_DB")
    assert DatabaseSettings.from_env(environ).resolve(given) == old == want


def test_db_connect_still_requires_a_target():
    from scalp_it.adapters.db import connect

    with pytest.raises(ValueError, match="KR_QUANT_DB"):
        connect()


def test_dsn_is_not_in_repr(monkeypatch):
    monkeypatch.setenv("KR_QUANT_DB", "postgres://user:SECRETPW@h/db")
    assert "SECRETPW" not in repr(DatabaseSettings.from_env())


# ------------------------------------------------------------------ 키움


def _clear_kiwoom(monkeypatch):
    for name in ("KIWOOM_APP_KEY", "KIWOOM_APP_SECRET", "KIWOOM_APP_KEY_2", "KIWOOM_APP_SECRET_2",
                 "PAIR_DETECT_APP_KEY", "PAIR_DETECT_APP_SECRET"):
        monkeypatch.delenv(name, raising=False)


def test_kiwoom_defaults_are_empty_strings(monkeypatch):
    _clear_kiwoom(monkeypatch)
    s = KiwoomSettings.from_env()
    assert (s.app_key, s.app_secret, s.app_key_2, s.app_secret_2) == ("", "", "", "")
    assert not s.has_dedicated_detector_key and not s.dual_key


def test_kiwoom_primary_key_is_raw_second_key_is_stripped(monkeypatch):
    _clear_kiwoom(monkeypatch)
    monkeypatch.setenv("KIWOOM_APP_KEY", " k ")
    monkeypatch.setenv("KIWOOM_APP_SECRET", " s ")
    monkeypatch.setenv("KIWOOM_APP_KEY_2", "  k2  ")
    monkeypatch.setenv("KIWOOM_APP_SECRET_2", " s2\n")
    s = KiwoomSettings.from_env()
    # 장중 감시자는 옛 os.environ.get(..., "") 원문을 그대로 썼다
    assert (s.app_key, s.app_secret) == (" k ", " s ")
    # run_live 는 옛 .strip() 값을 썼다
    assert (s.app_key_2, s.app_secret_2) == ("k2", "s2")
    assert s.dual_key


@pytest.mark.parametrize(("k2", "s2", "want"), [
    ("k2", "s2", True), ("k2", "", False), ("", "s2", False), ("   ", "s2", False),
])
def test_kiwoom_dual_key_needs_both_after_strip(k2, s2, want):
    s = KiwoomSettings.from_env({"KIWOOM_APP_KEY_2": k2, "KIWOOM_APP_SECRET_2": s2})
    assert s.dual_key is want


def _old_detector_env(environ: dict[str, str]) -> dict[str, str]:
    """옮기기 전 run_live·_connect_order_client 의 덮어쓰기 그대로."""
    env = dict(environ)
    if environ.get("PAIR_DETECT_APP_KEY"):
        env["KIWOOM_APP_KEY"] = environ["PAIR_DETECT_APP_KEY"]
        env["KIWOOM_APP_SECRET"] = environ.get("PAIR_DETECT_APP_SECRET", "")
    return env


@pytest.mark.parametrize("environ", [
    {"KIWOOM_APP_KEY": "k", "KIWOOM_APP_SECRET": "s"},
    {"KIWOOM_APP_KEY": "k", "KIWOOM_APP_SECRET": "s", "PAIR_DETECT_APP_KEY": "pk",
     "PAIR_DETECT_APP_SECRET": "ps"},
    # 전용 키만 있고 전용 시크릿이 없으면 기본 시크릿으로 폴백하지 **않는다** → 인증 실패
    {"KIWOOM_APP_KEY": "k", "KIWOOM_APP_SECRET": "s", "PAIR_DETECT_APP_KEY": "pk"},
    # 빈 전용 키는 없는 것과 같다
    {"KIWOOM_APP_KEY": "k", "KIWOOM_APP_SECRET": "s", "PAIR_DETECT_APP_KEY": ""},
    {"PAIR_DETECT_APP_KEY": " pk ", "PAIR_DETECT_APP_SECRET": " ps "},
    {},
])
def test_detector_credentials_match_old_override(environ):
    from scalp_it.adapters.kiwoom import KiwoomError, api_credentials

    def outcome(env):
        try:
            return api_credentials(env)
        except KiwoomError as exc:
            return ("error", str(exc))

    s = KiwoomSettings.from_env(environ)
    assert outcome(s.detector_credentials_env()) == outcome(_old_detector_env(environ))
    assert s.has_dedicated_detector_key is bool(environ.get("PAIR_DETECT_APP_KEY"))


def test_dedicated_key_wins_over_default_key():
    s = KiwoomSettings.from_env({"KIWOOM_APP_KEY": "k", "KIWOOM_APP_SECRET": "s",
                                 "PAIR_DETECT_APP_KEY": "pk", "PAIR_DETECT_APP_SECRET": "ps"})
    from scalp_it.adapters.kiwoom import api_credentials

    assert api_credentials(s.detector_credentials_env()) == ("pk", "ps")


def test_api_credentials_reads_process_env_at_call_time(monkeypatch):
    from scalp_it.adapters.kiwoom import KiwoomError, api_credentials

    _clear_kiwoom(monkeypatch)
    with pytest.raises(KiwoomError, match="KIWOOM_APP_KEY"):
        api_credentials()
    monkeypatch.setenv("KIWOOM_APP_KEY", " k ")
    monkeypatch.setenv("KIWOOM_APP_SECRET", "s")
    assert api_credentials() == ("k", "s")   # strip 은 api_credentials 몫(옛 동작)


def test_kiwoom_secrets_are_not_in_repr():
    s = KiwoomSettings.from_env({"KIWOOM_APP_KEY": "KEYVALUE1", "KIWOOM_APP_SECRET": "SECRETVALUE2",
                                 "PAIR_DETECT_APP_KEY": "KEYVALUE3"})
    assert not any(v in repr(s) for v in ("KEYVALUE1", "SECRETVALUE2", "KEYVALUE3"))


# ------------------------------------------------------------------ 보유 종목 차단(fail-closed)


def test_held_settings_raw_values(monkeypatch):
    monkeypatch.setenv("SCALP_HELD_STOCK_CODES", " 000010,000020 ")
    monkeypatch.setenv("SCALP_HELD_STOCK_NAMES", "000010:가나")
    s = HeldStockSettings.from_env()
    assert s.codes_raw == " 000010,000020 "
    assert s.names_raw == "000010:가나"
    monkeypatch.delenv("SCALP_HELD_STOCK_CODES")
    monkeypatch.delenv("SCALP_HELD_STOCK_NAMES")
    assert HeldStockSettings.from_env() == HeldStockSettings(codes_raw="", names_raw="")


@pytest.mark.parametrize("value", [None, "", "   ", ",", " , ,"])
def test_held_codes_fail_closed_when_empty(monkeypatch, value):
    from scalp_it.adapters.kiwoom_order import HeldStockConfigError, held_stock_codes

    if value is None:
        monkeypatch.delenv("SCALP_HELD_STOCK_CODES", raising=False)
    else:
        monkeypatch.setenv("SCALP_HELD_STOCK_CODES", value)
    with pytest.raises(HeldStockConfigError):
        held_stock_codes()


def test_held_codes_comma_or_space_split_and_strip(monkeypatch):
    from scalp_it.adapters.kiwoom_order import held_stock_codes

    monkeypatch.setenv("SCALP_HELD_STOCK_CODES", " 000010, 000020  222222 ,")
    assert held_stock_codes() == frozenset({"000010", "000020", "222222"})
    # 명시 매핑은 프로세스 환경보다 우선
    assert held_stock_codes({"SCALP_HELD_STOCK_CODES": "333333"}) == frozenset({"333333"})


def test_held_env_names_are_still_importable_from_kiwoom_order():
    from scalp_it.adapters import kiwoom_order

    assert kiwoom_order.HELD_CODES_ENV == "SCALP_HELD_STOCK_CODES"
    assert kiwoom_order.HELD_NAMES_ENV == "SCALP_HELD_STOCK_NAMES"


def test_held_names_mapping_reads_env_each_time(monkeypatch):
    from scalp_it.adapters.kiwoom_order import HELD_STOCK_NAMES

    monkeypatch.delenv("SCALP_HELD_STOCK_NAMES", raising=False)
    assert dict(HELD_STOCK_NAMES) == {}
    monkeypatch.setenv("SCALP_HELD_STOCK_NAMES", "000010:가나, 000020:")
    assert dict(HELD_STOCK_NAMES) == {"000010": "가나"}


# ------------------------------------------------------------------ 알림·수집·뉴스


def test_alert_webhook(monkeypatch):
    from scalp_it.realtime.alerts import DiscordSink

    monkeypatch.delenv("PAIR_ALERT_DISCORD_WEBHOOK", raising=False)
    assert AlertSettings.from_env().discord_webhook is None
    assert DiscordSink().enabled is False
    monkeypatch.setenv("PAIR_ALERT_DISCORD_WEBHOOK", "https://example.invalid/hook")
    assert DiscordSink().webhook_url == "https://example.invalid/hook"
    assert DiscordSink("https://explicit.invalid/x").webhook_url == "https://explicit.invalid/x"
    assert "example.invalid" not in repr(AlertSettings.from_env())


@pytest.mark.parametrize(("value", "want"), [
    (None, True), ("1", True), ("", True), ("false", True), ("no", True),
    ("0", False), (" 0 ", False), ("0\n", False),
])
def test_quote_events_toggle_only_zero_disables(value, want):
    environ = {} if value is None else {"SCALP_QUOTE_EVENTS": value}
    old = environ.get("SCALP_QUOTE_EVENTS", "1").strip() != "0"
    assert CollectorSettings.from_env(environ).quote_events is old is want


@pytest.mark.parametrize(("value", "want"), [
    (None, "data/news.db"), ("", "data/news.db"), ("x/news.db", "x/news.db"),
])
def test_news_db_path(value, want):
    environ = {} if value is None else {"SWING_NEWS_DB": value}
    assert NewsSettings.from_env(environ).news_db_path == want


def test_connect_news_reads_env_at_call_time(monkeypatch, tmp_path):
    from scalp_it.adapters.news_db import connect_news

    missing = tmp_path / "nope.db"
    monkeypatch.setenv("SWING_NEWS_DB", str(missing))
    with pytest.raises(FileNotFoundError, match="nope.db"):
        connect_news()


# ------------------------------------------------------------------ LLM


def test_llm_defaults():
    s = LLMSettings.from_env({})
    assert s.provider == "gemini"
    assert s.model is None
    assert s.key_for("GEMINI_API_KEY") is None
    assert s.timeout == 60.0


def test_llm_provider_is_stripped_and_lowered_empty_kept():
    assert LLMSettings.from_env({"SWING_LLM_PROVIDER": " Anthropic "}).provider == "anthropic"
    assert LLMSettings.from_env({"SWING_LLM_PROVIDER": ""}).provider == ""


def test_llm_generic_key_wins_and_empty_generic_falls_back():
    env = {"SWING_LLM_API_KEY": "G", "ANTHROPIC_API_KEY": "A"}
    assert LLMSettings.from_env(env).key_for("ANTHROPIC_API_KEY") == "G"
    env = {"SWING_LLM_API_KEY": "", "ANTHROPIC_API_KEY": "A"}
    assert LLMSettings.from_env(env).key_for("ANTHROPIC_API_KEY") == "A"
    assert "SECRETKEY" not in repr(LLMSettings.from_env({"ANTHROPIC_API_KEY": "SECRETKEY"}))


def test_provider_from_env_fake_model_semantics():
    from scalp_it.score.provider import provider_from_env

    assert provider_from_env({"SWING_LLM_PROVIDER": "fake"}).model == "fake-1"
    # 키가 있으면 빈 값이어도 그대로(옛 get(..., "fake-1"))
    assert provider_from_env({"SWING_LLM_PROVIDER": "fake", "SWING_LLM_MODEL": ""}).model == ""


def test_provider_from_env_empty_model_falls_back_to_default():
    from scalp_it.score.provider import DEFAULT_MODELS, provider_from_env

    p = provider_from_env({"SWING_LLM_PROVIDER": "gemini", "SWING_LLM_MODEL": "",
                           "GEMINI_API_KEY": "K"})
    assert p.model == DEFAULT_MODELS["gemini"]


def test_provider_from_env_timeout_parsed_as_float():
    from scalp_it.score.provider import provider_from_env

    p = provider_from_env({"SWING_LLM_PROVIDER": "gemini", "GEMINI_API_KEY": "K",
                           "SWING_LLM_TIMEOUT": "12.5"})
    assert p._timeout == 12.5


def test_provider_error_order_is_unchanged():
    """잘못된 타임아웃이 있어도 provider·모델·키 오류가 먼저다(옛 검사 순서)."""
    from scalp_it.score.provider import provider_from_env

    with pytest.raises(ValueError, match="모르는 SWING_LLM_PROVIDER"):
        provider_from_env({"SWING_LLM_PROVIDER": "grok", "SWING_LLM_TIMEOUT": "x"})
    with pytest.raises(ValueError, match="API 키가 없다"):
        provider_from_env({"SWING_LLM_PROVIDER": "gemini", "SWING_LLM_TIMEOUT": "x"})
    with pytest.raises(ValueError, match="could not convert"):
        provider_from_env({"SWING_LLM_PROVIDER": "gemini", "GEMINI_API_KEY": "K",
                           "SWING_LLM_TIMEOUT": "x"})


def test_llm_provider_key_envs_match_provider_module():
    from scalp_it.score import provider

    assert provider._ENV_KEY_NAMES == dict(S.LLM_PROVIDER_KEY_ENVS)


# ------------------------------------------------------------------ 재발 방지: 환경변수 정문은 하나


#: settings.py 밖에서 환경을 직접 읽어도 되는 파일과 그 이유. 새 항목은 이유와 함께만 추가한다.
ENV_READ_ALLOWLIST: dict[str, str] = {
    "settings.py": "환경변수 정문 — 유일하게 os.environ 을 읽는다",
}

_ENV_ATTRS = {"environ", "environb", "getenv", "getenvb"}


def _direct_env_reads(path: Path) -> list[int]:
    """``os.environ``·``os.getenv``(별칭 import 포함)·``from os import environ`` 의 줄 번호."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    os_names = {"os"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            os_names |= {a.asname or a.name for a in node.names if a.name == "os"}
    hits: list[int] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and node.attr in _ENV_ATTRS
                and isinstance(node.value, ast.Name) and node.value.id in os_names):
            hits.append(node.lineno)
        elif (isinstance(node, ast.ImportFrom) and node.module == "os"
              and any(a.name in _ENV_ATTRS for a in node.names)):
            hits.append(node.lineno)
    return sorted(hits)


def test_guard_detects_direct_reads(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("import os\nimport os as o\nfrom os import getenv\n"
                 "a = os.environ.get('X')\nb = o.getenv('Y')\n# os.environ in a comment\n")
    assert _direct_env_reads(p) == [3, 4, 5]


def test_src_reads_environment_only_through_settings():
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel in ENV_READ_ALLOWLIST:
            continue
        lines = _direct_env_reads(path)
        if lines:
            offenders.append(f"{rel}:{','.join(map(str, lines))}")
    assert not offenders, (
        "src/ 에서 환경변수를 직접 읽는다 — scalp_it.settings 의 from_env 를 거쳐라"
        f"(정말 예외라면 ENV_READ_ALLOWLIST 에 이유와 함께): {offenders}"
    )


def test_allowlist_entries_exist():
    for rel in ENV_READ_ALLOWLIST:
        assert (SRC / rel).exists(), rel
