# scalp-it Guide

New here? Start with the [README](../README.en.md).

<!-- toc -->
- [Architecture (Primary Live Path: `scalp-pair-detect --live`)](#architecture-primary-live-path-scalp-pair-detect---live)
- [Operations (cron, Weekdays)](#operations-cron-weekdays)
- [DB Dependency (Caution)](#db-dependency-caution)
- [Shared Core Dependency (`krx-quant-core`)](#shared-core-dependency-krx-quant-core)
- [Directory Structure](#directory-structure)
- [Setup & Usage](#setup--usage)
<!-- /toc -->

## Architecture (Primary Live Path: `scalp-pair-detect --live`)

```mermaid
flowchart TD
    subgraph EXT["External"]
        WS["Kiwoom WebSocket\n0B Trades · 0D Orderbook"]
        REST["Kiwoom REST\nOrders · Market Data API"]
        DART["OpenDART\nDisclosures"]
    end

    subgraph PROC["cli_pair_detect.py run_live — Single Process"]
        COL["KiwoomRealtimeCollector\n(realtime/collector.py)\nFrame Parsing"]
        DET["PairDetector\n(realtime/pair_detector.py)\non_tick/on_quote → Alert"]
        GUARD["RiskGuard\n(realtime/risk_guard.py)\nVirtual Pos · Kill Switch · Regime Mult"]
        EXE["OrderExecutor\n(realtime/order_executor.py)\nBuy/Exit State Machine"]
        LEAD["leader_scan\nMarket-Wide Leader Scan (ka10027)"]
        PROG["program_flow\nProgram Net-Sell Gate (ka90005)"]
        BREAK["breaking materials\nDART Breaking Catalysts"]
        BUS["AlertBus\n(realtime/alerts.py)"]
    end

    subgraph SINK["Alerts / Logs"]
        LOG["LogFileSink\ndata/pair_alerts.log\ndata/pair_positions.log"]
        DISCORD["DiscordSink\nWebhook"]
    end

    subgraph DB["TimescaleDB (Shared quant-airflow Container)"]
        TICKS[("ticks / quotes")]
    end

    subgraph BATCH["Batch · Verification (Read-Only)"]
        HEALTH["scalp-tick-health\nCollection Health Check"]
        SANITY["scripts/tick_sanity.py\nSignal Sanity Check"]
        SUMMARY["scripts/pair_daily_summary.py\nDaily Performance Summary"]
    end

    WS -->|REAL Frames| COL
    COL -->|on_frame callback: ticks/quotes| DET
    COL -->|Store| TICKS
    LEAD -->|Add Subscription Tickers| COL
    LEAD -.Adjust Watch Signals.-> DET
    DART --> BREAK
    BREAK -.Catalyst Alert / Entry.-> DET

    DET -->|Alert| GUARD
    PROG -.Suppress on Net Sell.-> GUARD
    GUARD -->|Gate Passed Alert| EXE
    GUARD -->|Gate Passed Alert| BUS
    EXE -->|Limit Buy/Exit Order| REST
    EXE -.Fill Result.-> BUS

    BUS --> LOG
    BUS --> DISCORD

    TICKS --> HEALTH
    TICKS --> SANITY
    LOG --> SUMMARY
```

**Flow Summary**

1. **Collect** — `KiwoomRealtimeCollector` receives Kiwoom WebSocket 0B/0D frames, parses them, and writes `ticks`/`quotes` to TimescaleDB (dual-purpose collection & detection due to the 1-session-per-App-key constraint).
2. **Detect** — The same frames flow immediately into `PairDetector.on_tick`/`on_quote` to evaluate leader–follower pair signals (~0 latency, no DB polling). `leader_scan` (market-wide leader search) and `breaking materials` (DART breaking catalysts) augment watched tickers and signals.
3. **Gate** — Every detected `Alert` must pass `RiskGuard`—enforcing daily loss limits, consecutive stop-loss limits, manual kill switch, regime sizing, and leader-exit conditional liquidation. `program_flow` (program net selling) can additionally suppress entries.
4. **Execute / Alert** — Once gated, `OrderExecutor` places 1-share limit buy/exit orders via Kiwoom REST (dry-run by default), while `AlertBus` notifies humans via log files and Discord webhooks (orders are automated with no human intervention; alerts are for human monitoring).
5. **Verify (Batch, Read-Only)** — `scalp-tick-health` monitors collection health, `tick_sanity.py` checks signal hypotheses, and `pair_daily_summary.py` aggregates daily dry-run performance post-hoc.

## Operations (cron, Weekdays)

Everything runs on a **single host (`simnode`)** — the canonical crontab is [`deploy/crontab.simnode`](../deploy/crontab.simnode) (installed via `cron-install` in dotfiles; do not edit manually). Key entries:

| Time | Task |
|---|---|
| 08:45 | `scripts/preopen_check.sh` — Pre-open check (read-only) |
| 08:55 | `scripts/pair_detect_daily.sh` — Start pair detector dry-run. Also collects ticks/orderbooks, auto-restarts on crash, self-terminates at 15:20 |
| 09:10 · 10:00 | `scalp-tick-health --minutes 20` — Collection health check |
| 15:25 | `scripts/pair_daily_summary.py` — Daily pair performance summary |
| 15:40 | Terminate collection/detection processes (`pkill`) |
| 15:45 | `scalp-morning --date today` — Today's aggregation for morning report · Minute-bar collection (`scalp_it.cli_intraday`) |
| 16:00 | `scripts/tick_sanity.py --date today` |
| 16:05 | `scripts/news_judge_shadow.py` — News judgment reactive trading shadow |
| 16:10 | `scalp-theme-snapshot` — Daily Kiwoom theme snapshot · `scripts/collect_health.py` |
| 18:30 | `scalp-coverage` — Filter-exclusion coverage measurement |

`scripts/db_guard.sh` (intraday DB container health guard) is excluded from cron.

**One Kiwoom App key = one WebSocket session.** Therefore `scalp-tick-collect` is not launched separately; the pair detector handles collection. Launching both simultaneously kicks one another and drops ticks.

## DB Dependency (Caution)

Collectors and detectors run on a single host and write directly to `quant-airflow`'s TimescaleDB PRIMARY (`KR_QUANT_DB`).

**Ticks and orderbooks cannot be backfilled retroactively**, so if the DB dies completely during market hours, that day's data is permanently lost.

## Shared Core Dependency (`krx-quant-core`)

Market-specific rules and order guards are **not duplicated in this repo**—they are imported from [krx-quant-core](https://github.com/younghwan91/krx-quant-core) (version pinned in `pyproject.toml`). Sharing the exact same functions as `daytrade-it` and `swing-it` keeps backtests, live execution, and sibling repos consistent.

| `scalp-it` symbol (importable as-is) | Core canonical source |
|---|---|
| `ticksize.tick_size` / `ticks_in` | `market.ticks.tick_size_int` / `ticks_in_float` (table itself in `kiwoom-client`) |
| `realtime.pair_detector.limit_up_price` · `scripts/limitup_timing.py` | `market.limits.limit_up_price` |
| `pair_detector.roundtrip_bp` / `liquidity_size_multiplier` | `backtest.orderbook` |
| `realtime.leader_scan.past_cutoff` / `in_adoption_window` | `market.session.past_cutoff` / `in_window` |
| `news.calendar.align_to_trading_days` | `market.calendar.align_to_trading_days` |
| `adapters.kiwoom_order`'s `OrderIntent` · `OrderResult` · `OrderGuardConfig` · `OrderBlocked` · `normalize_code` · protocol constants, guard checks | `execution` (`OrderGuard` · `kiwoom_spec`) · `market.codes` |
| `adapters.kiwoom.strip_sign` | `execution.strip_sign` (errors wrapped in `KiwoomError` here) |
| Touch/through fill checks in `order_executor` · `risk_guard` | `backtest.fills` |
| `validate.compare.paired_bootstrap` | `stats.paired_date_bootstrap` |
| `cli_closebet` simnode guard | `runtime.require_host` |

**Account-specific state (held-stock blocklist via env var `SCALP_HELD_STOCK_CODES`, rejected by the order client if empty) and HTTP order transport (`KiwoomOrderClient`) remain here**—`OrderGuardConfig`/`OrderIntent` subclass core classes to populate held-stock blocks and ticker names.
When bumping the core version, update the tag, run `uv lock`, and run the full test suite (including `tests/test_kiwoom_order.py`).
Cost constants (`COST_*`) are fixed assumptions per script, and date-specific transaction tax schedules live in `krx_quant_core.costs`.

## Directory Structure

```text
scalp-it/
├── src/scalp_it/
│   ├── realtime/        # Live path: WS collection, storage, PairDetector, RiskGuard, OrderExecutor, alerts, shadows
│   ├── adapters/        # External boundaries: Kiwoom REST/orders (held-stock block), DB, OpenDART, news SQLite
│   ├── intraday/ dart/ theme/   # Minute-bar, disclosure, theme ingestion and storage
│   ├── universe.py regular_session.py market_regime.py   # Universe, regular-session reference price, regime gate
│   ├── cli_*.py         # CLI entry points (pyproject [project.scripts])
│   └── features/ model/ validate/ report/ score/ closebet/ news/   # Legacy research paths (not called by cron)
├── scripts/             # Cron launchers (pair_detect_daily.sh, preopen_check.sh) and research scripts — scripts/README.md
├── deploy/              # crontab.simnode (canonical cron), research_run.sh (heavy research wrapper)
├── research/runs/       # Pre-registration locks (PREREG/FINAL.lock) and ledgers (RUNS/TRIALS.jsonl) — written by code only
├── docs/                # Verdict log, checklist, runbook, research docs, cron process graph
├── tests/               # Unit tests (run by CI on every push and PR)
└── data/                # Logs, caches, SQLite (not tracked in git)
```

For inter-module call graphs and data flow, see [ARCHITECTURE.md](../ARCHITECTURE.md) (Korean).

## Setup & Usage

For prerequisites and installation, start with the [README](../README.en.md#setup--usage).

- **Optional environment variables**: `KIWOOM_APP_KEY_2` / `KIWOOM_APP_SECRET_2` (second WS session doubling subscription capacity), `PAIR_ALERT_DISCORD_WEBHOOK` (alerts), `SCALP_QUOTE_EVENTS=0` (disable orderbook event collection). Full table in [ARCHITECTURE.md §5.4](../ARCHITECTURE.md#54-환경변수) (Korean).

**Intraday real-time** — The commands below hit the live API and write to the live DB. Cron already runs them, so do not start them by hand during market hours (weekdays 08:30–18:30 KST). One App key holds 33 tickers; asking the collector for more opens two connections on the same key, and they disconnect each other.

```bash
uv run --extra pg scalp-pair-detect --live --live-order --duration 09:00-15:20   # Pair detector (dry-run without --confirm-real)
uv run scalp-tick-collect --auto 33 --duration 08:50-15:40                        # Tick & orderbook collector daemon (0B/0D)
uv run scalp-tick-health --minutes 20                                             # Collection health check (read-only)
```

The detector example above uses parser defaults. Production behavior is governed by ~60 flags in [`scripts/pair_detect_daily.sh`](../scripts/pair_detect_daily.sh) called by cron. Key parameters:

| Parameter | Production | Parser default | Meaning |
|---|---|---|---|
| `--confirm-real` | None | None | Without it, 0 order POSTs (dry-run). Resumption only after passing [PROMOTION_CHECKLIST](PROMOTION_CHECKLIST.md) and approval |
| `--universe-size` | 12 | 45 | Watched tickers selected by prior-day turnover; intraday scans add more |
| `--stop-loss` / `--disaster-line` / `--hold` | −0.5% / −2% / 180s | By mode | Stop-loss, disaster line, max hold |
| `--max-consecutive-losses` | 2 | 3 | Consecutive loss kill switch; pinned to 2 by tests |
| `--daily-loss-limit` | 50,000 KRW | 50,000 KRW | Daily loss limit |
| `--position-notional` | 10M KRW | 100K KRW | Virtual position size (for PnL aggregation) |
| `--cost-rate` | 0.0064 | 0.0064 | Round-trip cost & slippage deducted from dry-run PnL |

Full weekday cron timeline is in [ARCHITECTURE.md §3](../ARCHITECTURE.md#3-평일-크론-타임라인) (Korean); canonical source is [`deploy/crontab.simnode`](../deploy/crontab.simnode).

**Batch & verification** — The first two commands call Kiwoom with the live App key; do not run them by hand during market hours (weekdays 08:30–18:30 KST).

```bash
uv run scalp-theme-snapshot --sleep 0.3                      # Today's Kiwoom theme membership snapshot
uv run scalp-intraday --codes 005930 --pages 5               # Minute-bar collection
uv run --extra pg python scripts/tick_sanity.py --date today # Tick sanity check
python3 scripts/pair_daily_summary.py                        # Daily pair dry-run performance summary
```
