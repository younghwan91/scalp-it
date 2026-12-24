"""주문 안전장치가 **청산을 막지 않고**, 재시작·응답 유실에도 한도를 지키는지. 네트워크 없음."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from scalp_it.adapters.db import connect
from scalp_it.adapters.kiwoom import KiwoomError
from scalp_it.adapters.kiwoom_order import (
    HELD_CODES_ENV,
    KiwoomOrderClient,
    OrderGuardConfig,
    OrderLogSink,
)
from scalp_it.cli_pair_detect import build_order_executor
from scalp_it.realtime.alerts import DiscordSink
from scalp_it.realtime.order_executor import OrderExecutor

ROOT = Path(__file__).resolve().parents[1]
CODE = "294570"
T0 = datetime(2026, 12, 24, 10, 0, 0)


@pytest.fixture(autouse=True)
def _held_env(monkeypatch):
    monkeypatch.setenv(HELD_CODES_ENV, "000010")


def _client(order_reply=None, **guard) -> KiwoomOrderClient:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"return_code": 0, "token": "t", "token_type": "bearer"})
        if request.url.path == "/api/dostk/ordr" and order_reply is not None:
            return order_reply(request)
        return httpx.Response(200, json={"return_code": 0, "ord_no": "1"})

    return KiwoomOrderClient(
        "key", "secret", guard=OrderGuardConfig(whitelist=frozenset({CODE}), **guard),
        client=httpx.Client(transport=httpx.MockTransport(route)),
        sleeper=lambda _s: None, verify_holdings_before_order=False)


def _alert(ts=T0):
    return SimpleNamespace(
        follower=CODE, follower_name="후속", leader="000660", entry=10_000, price=10_000,
        take_profit=12_000, stop_loss=9_900, disaster_line=9_500, ts=ts,
        exit_ts=ts + timedelta(minutes=30))


# ------------------------------------------------------------------ 상한은 매수만 막는다

def test_pyramided_position_can_be_stopped_out():
    """운영 로그에서 2주 포지션의 청산이 '수량 상한(1) 초과: 2'로 하루 종일 거부됐다."""
    ex = OrderExecutor(_client(max_qty=1), fill_basis="touch", pyramid_arms=(0.01,))
    ex.on_signal(_alert())
    ex.on_tick(CODE, T0 + timedelta(seconds=1), 10_000)
    ex.on_tick(CODE, T0 + timedelta(seconds=2), 10_150)   # 불타기 발주
    ex.on_tick(CODE, T0 + timedelta(seconds=3), 10_100)   # 불타기 체결
    assert ex.positions[0].qty == 2
    for i in range(4, 8):
        ex.on_tick(CODE, T0 + timedelta(seconds=i), 9_800)
    assert ex.positions == []
    assert ex.history[-1].status == "exited"


def test_order_count_caps_block_buys_but_not_sells():
    c = _client(max_orders_per_code=2, max_orders_total=2)
    for _ in range(2):
        assert not c.buy_limit(CODE, 1, 10_000, ref_price=10_000).blocked
    assert c.buy_limit(CODE, 1, 10_000, ref_price=10_000).blocked
    assert not c.sell_limit(CODE, 1, 10_000, ref_price=10_000).blocked


def test_sells_keep_the_hard_cap_blocklist_whitelist_and_price_band():
    c = _client(max_qty=1)
    assert "하드캡" in c.sell_limit(CODE, 11, 10_000, ref_price=10_000).blocked_reason
    assert "블록리스트" in c.sell_limit("000010", 1, 10_000, ref_price=10_000).blocked_reason
    assert "화이트리스트" in c.sell_limit("033340", 1, 10_000, ref_price=10_000).blocked_reason
    assert "참조가" in c.sell_limit(CODE, 1, 9_000, ref_price=10_000).blocked_reason


def test_executor_refuses_a_position_it_could_not_sell_in_one_order(cron_args, capsys):
    cron_args.qty = 9   # + 불타기 2단계 × 1주 = 11 > 하드캡 10
    assert build_order_executor(cron_args, [], client=_client(), universe=[CODE]) is None
    assert "하드캡" in capsys.readouterr().err


# ------------------------------------------------------------------ 재시작해도 한도는 하루치다

def test_restart_counts_todays_passed_orders_only(tmp_path):
    log = OrderLogSink(tmp_path / "orders.log", echo=False)
    base = {"code": CODE, "dry_run": True, "blocked": False}
    rows = [
        {"ts": "2026-12-23 10:00:00", "side": "buy", **base},              # 어제
        {"ts": "2026-12-24 10:00:00", "side": "buy", **base},
        {"ts": "2026-12-24 10:01:00", "side": "sell", **base},
        {"ts": "2026-12-24 10:02:00", "side": "cancel", **base},           # 취소는 안 센다
        {"ts": "2026-12-24 10:03:00", "side": "buy", **base, "blocked": True},
        {"ts": "2026-12-24 10:04:00", "side": "buy", **base, "dry_run": False},
    ]
    text = "\n".join(json.dumps(r, separators=(",", ":")) for r in rows)
    log.path.write_text(text + '\n{"ts":"2026-12-24 10:05', encoding="utf-8")   # 잘린 꼬리
    day = date(2026, 12, 24)
    assert log.passed_codes(day, live=False) == [CODE, CODE]
    assert log.passed_codes(day, live=True) == [CODE]

    c = _client(max_orders_per_code=2)
    assert c.restore_order_counts(log.passed_codes(day, live=False)) == 2
    assert "횟수 상한" in c.buy_limit(CODE, 1, 10_000, ref_price=10_000).blocked_reason


def test_passed_codes_reads_what_emit_writes(tmp_path):
    log = OrderLogSink(tmp_path / "orders.log", echo=False)
    assert log.passed_codes(date.today(), live=False) == []
    log.emit(_client().buy_limit(CODE, 1, 10_000, ref_price=10_000))
    assert log.passed_codes(date.today(), live=False) == [CODE]


# ------------------------------------------------------------------ 접수 여부를 모르는 매수

def _timeout(_request):
    raise httpx.ReadTimeout("timed out")


@pytest.mark.parametrize("reply", [_timeout, lambda _r: httpx.Response(502, text="bad gateway")])
def test_live_buy_with_unknown_outcome_halts_new_entries(reply):
    notes: list[str] = []
    ex = OrderExecutor(_client(reply), live=True, notice=notes.append)
    assert ex.on_signal(_alert()) is None
    assert CODE in ex.entries_halted
    assert any("[중대]" in n for n in notes)
    ex._client = _client()
    assert ex.on_signal(_alert()) is None   # 다시 정상이어도 그날은 더 사지 않는다


def test_live_buy_the_broker_rejected_does_not_halt():
    ex = OrderExecutor(
        _client(lambda _r: httpx.Response(200, json={"return_code": 20, "return_msg": "증거금 부족"})),
        live=True)
    ex.on_signal(_alert())
    assert ex.entries_halted == ""


def test_http_5xx_message_keeps_the_marker_the_executor_reads():
    with pytest.raises(KiwoomError, match=" HTTP 5"):
        _client(lambda _r: httpx.Response(503)).buy_limit(CODE, 1, 10_000, live=True)


# ------------------------------------------------------------------ 승격 점검 B11

def _promotion_check():
    spec = importlib.util.spec_from_file_location("promotion_check", ROOT / "scripts/promotion_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_promotion_check_reads_values_not_comments():
    check = _promotion_check().launcher_problems
    sh = (ROOT / "scripts/pair_detect_daily.sh").read_text(encoding="utf-8")
    assert check(sh) == []
    unsafe = sh.replace("--live-order", "--live-order --qty 10 --order-band-pct 0")
    assert unsafe != sh
    assert check(unsafe) == ["1주(--qty 1)", "가격밴드 0<±≤3%"]
    assert check("# scalp-pair-detect --qty 1 ±3\n") == ["실행줄을 못 찾았다"]


# ------------------------------------------------------------------ 비밀이 새는 길

@pytest.mark.parametrize("dsn", ["host=db user=u password=hunter2", "mysql://u:hunter2@db/x"])
def test_unknown_dsn_is_refused_without_echo_or_file(tmp_path, monkeypatch, dsn):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError) as err:
        connect(dsn)
    assert "hunter2" not in str(err.value)
    assert list(tmp_path.iterdir()) == []


def test_bad_webhook_url_does_not_print_its_token(capsys):
    sink = DiscordSink("discord.example/api/webhooks/1/SECRET")
    sink.notice("x")
    sink.close()
    err = capsys.readouterr().err
    assert "웹훅 실패" in err and "SECRET" not in err


@pytest.mark.parametrize(("listed", "code"), [("@corp.example\n", 1), ("# 비어 있음\n", 0)])
def test_pre_commit_blocks_domains_listed_outside_the_repo(tmp_path, listed, code):
    hook = (ROOT / ".githooks/pre-commit").read_text(encoding="utf-8")
    start = hook.index("BLOCKED_FILE=")
    part = "fail() { echo \"$1\" >&2; exit 1; }\n" + hook[start:hook.index("\n", start)] + "\n"
    part += hook[hook.index('domains=""'):hook.index("fi\n", hook.index('domains=""')) + 3]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "a.txt").write_text("me@CORP.example\n")
    subprocess.run(["git", "add", "a.txt"], cwd=tmp_path, check=True)
    domains = tmp_path / "domains"
    domains.write_text(listed)
    r = subprocess.run(["bash", "-c", part], cwd=tmp_path, capture_output=True, text=True,
                       env={**os.environ, "SCALP_BLOCKED_DOMAINS": str(domains)}, check=False)
    assert r.returncode == code, r.stderr
