# scalp-it 아키텍처

이 문서는 코드와 크론이 지금 실제로 무엇을 하는지 적는다. 판정 수치와 결정은 자주 바뀌므로 여기 옮기지 않고
[`docs/TRADING_CRITERIA.md`](docs/TRADING_CRITERIA.md)(맨 위가 최신)와
[`docs/research/manju/99-where-we-stand.md`](docs/research/manju/99-where-we-stand.md)를 정본으로 둔다.
운영 크론의 정본은 [`deploy/crontab.simnode`](deploy/crontab.simnode), 감지기 플래그의 정본은
[`scripts/pair_detect_daily.sh`](scripts/pair_detect_daily.sh)다.

## 1. 시스템 개요

| 구분 | 상태 | 근거 |
|---|---|---|
| 짝꿍(대장-후속) 감지기 `scalp-pair-detect --live` | **dry-run으로 매일 운영**. 실행줄에 `--confirm-real`이 없어 주문 0건 | `scripts/pair_detect_daily.sh:3-6,207-233`, `src/scalp_it/cli_pair_detect.py:2236-2239` |
| 키움 WebSocket 틱·호가 수집 | 감지기 프로세스가 겸한다(App key 1개 = 세션 1개) | `scripts/pair_detect_daily.sh:7`, `src/scalp_it/realtime/collector.py:15-20` |
| 배치 수집(분봉·DART·테마)·리포트·헬스체크 | 평일 크론으로 운영 | `deploy/crontab.simnode` |
| 그림자(shadow) 기록(ETF 체결강도 81, 호랑이 86, RL 92, 뉴스판단 55) | 주문 없이 로그·리포트만 쌓는다 | `scripts/pair_detect_daily.sh:221-223`, `deploy/crontab.simnode:55,60,72` |
| 현물 일중 연구(사전등록 → 잠금 → 전진 → 판정) | **닫힘**. 전진 판정이 잠긴 연구는 `research/runs/<study>/FINAL.lock` 10개 | `research/runs/*/FINAL.lock`, `deploy/crontab.simnode:62-69` |
| 야간 파라미터 스윕 | `kqc nightly`가 `research/nightly.toml`의 job을 돌려 `research/runs/pair-sweep-*`에 원장을 쓴다 | `deploy/crontab.simnode:75`, `research/nightly.toml` |

실주문 재개는 [`docs/PROMOTION_CHECKLIST.md`](docs/PROMOTION_CHECKLIST.md)의 게이트를 모두 통과하고 사용자가 승인한 뒤에만
한다. 실행 호스트는 simnode 한 대이며 DB(`KR_QUANT_DB`)도 같은 호스트의 TimescaleDB PRIMARY를 가리킨다
(`deploy/crontab.simnode:5-8`).

## 2. 데이터 흐름

```mermaid
flowchart LR
    subgraph IN["입력"]
        WS["키움 WebSocket<br/>0B 체결 · 0D 호가 · 1h VI"]
        KREST["키움 REST<br/>ka10027 등락률 상위 · ka90005 프로그램 수급<br/>ka10080 분봉 · ka90001/ka90002 테마<br/>kt10000/kt10001/kt10003 주문(dry-run이면 미전송)"]
        DART["OpenDART 공시<br/>(krx-news-client DartScraper)"]
        DBIN[("TimescaleDB 읽기<br/>daily_bars · daily_bars_adjusted · stocks<br/>minute_bars · supply_demand · theme_members")]
    end

    subgraph LIVE["scalp-pair-detect --live (한 프로세스)"]
        UNI["universe.build_universe<br/>+ regular_session.base_prices<br/>+ market_regime.evaluate_gate"]
        COL["realtime.collector<br/>KiwoomRealtimeCollector / DualKeyCollector"]
        DET["realtime.pair_detector<br/>PairDetector"]
        GUARD["realtime.risk_guard<br/>RiskGuard"]
        EXE["realtime.order_executor<br/>OrderExecutor → adapters.kiwoom_order"]
        WATCH["watchers: leader_scan · program_flow<br/>collect_fill · breaking materials · entry cutoff"]
        SHADOW["shadow: etf_strength · tiger_shadow · rl_shadow"]
        BUS["realtime.alerts AlertBus"]
    end

    subgraph OUT["저장·출력"]
        DBOUT[("TimescaleDB 쓰기<br/>ticks · quotes · quote_events · vi_events<br/>minute_bars · theme_groups/members")]
        FILES["data/<br/>pair_alerts.log · pair_positions.log · pair_orders.log<br/>pair_detect.log · *_shadow.jsonl · spool/ · dart.db"]
        REPORTS["data/morning/*.md · data/journal/*.md<br/>tick_health.log · coverage.jsonl · bad_days_auto.json"]
        LEDGER["research/runs/*<br/>RUNS.jsonl · TRIALS.jsonl (kqc nightly)"]
        DISCORD["Discord 웹훅<br/>(PAIR_ALERT_DISCORD_WEBHOOK 있을 때만)"]
    end

    DBIN --> UNI
    DART -->|scalp-dart → data/dart.db| UNI
    UNI --> DET
    WS --> COL
    COL -->|on_frame| DET
    COL --> DBOUT
    KREST --> WATCH
    WATCH -->|구독 추가·진입 억제| COL
    WATCH --> GUARD
    DET -->|Alert| GUARD
    GUARD --> EXE
    GUARD --> BUS
    EXE -->|live=True일 때만 POST| KREST
    COL --> SHADOW
    SHADOW --> FILES
    BUS --> FILES
    BUS --> DISCORD
    DBOUT --> REPORTS
    FILES --> REPORTS
    DBOUT --> LEDGER
```

단계별 설명은 다음과 같다.

1. **장 전 준비.** `build_universe_inputs`(`src/scalp_it/cli_pair_detect.py:247`)가 DB의 전일 값으로 유니버스를 고르고
   (`universe.build_universe`, 순위는 전일 거래대금), 기준가는 `regular_session.base_prices`로 구한다(`cli_pair_detect.py:573`).
   공시는 `data/dart.db`(SQLite, `--dart-db` 기본값 `cli_pair_detect.py:2116`)에서 읽는다. 국면 게이트는
   `market_regime.evaluate_gate`(`cli_pair_detect.py:258`)가 판정한다.
2. **수집.** `KiwoomRealtimeCollector`가 `wss://api.kiwoom.com:10000/api/dostk/websocket`에 LOGIN → REG 후 REAL 프레임을 받는다
   (`realtime/collector.py:1-10,41`). 커넥션당 등록 한도 100건이라 0B+0D+1h면 약 33종목이다(`collector.py:11-13`).
   `KIWOOM_APP_KEY_2`가 있으면 `DualKeyCollector`로 정원을 두 배로 늘린다(`cli_pair_detect.py:1497-1499`).
3. **감지.** 같은 프레임이 `on_frame` 콜백으로 `PairDetector.on_tick`/`on_quote`에 들어간다(`cli_pair_detect.py:1425-1435`).
   상한가·호가 단위·왕복 충격 계산은 krx-quant-core 함수를 쓴다(`realtime/pair_detector.py:94-97`).
4. **게이트.** `Alert`는 `RiskGuard`를 거친다(일일 손실한도·연속손절 킬·수동 정지 파일 `data/pair_STOP`·국면 배수·대장이탈 청산,
   `cli_pair_detect.py:2164-2234`). `KillSwitch`는 코어 것을 쓴다(`realtime/risk_guard.py:71-72`).
5. **실행.** `OrderExecutor`(`realtime/order_executor.py`)가 `KiwoomOrderClient`로 지정가 주문을 만든다. `--live-order`와
   `--confirm-real`이 **둘 다** 있어야 POST한다(`cli_pair_detect.py:2236-2239`). 지금은 `--live-order`만 있어 주문은 로그로만 남는다.
6. **저장·알림.** 수집기가 `ticks`·`quotes`·`quote_events`·`vi_events`에 쓰고(`realtime/store.py:67-142`), DB 쓰기 실패분은
   `data/spool/`에 쌓는다(`cli_pair_detect.py:1958`). `AlertBus`는 `data/pair_alerts.log`에 쓰고 웹훅이 설정돼 있으면 Discord로도
   보낸다(`realtime/alerts.py:40,70`). Telegram 경로는 코드에 없다.
7. **장 후 집계.** 크론이 로그와 DB를 읽어 리포트·일지·헬스체크·커버리지를 만든다(3절).

## 3. 평일 크론 타임라인

정본: `deploy/crontab.simnode`. 07:50 동기화(`pull-all --ci-gate` → `cron-install`)는 레포 밖 dotfiles가 한다
(`deploy/crontab.simnode:1-3`). 모든 작업은 `~/git/scalp-it` 운영 체크아웃에서 돈다.

| 시각 | 작업 | 명령(요지) | 출력 | 줄 |
|---|---|---|---|---|
| 08:30 | 전 거래일 아침 리포트 | `scalp-morning --date yesterday` | `data/morning/latest.md` | 41 |
| 08:40 | DART 공시 최근 7일 갱신 | `scalp-dart --start <7일 전> --db data/dart.db` | `data/dart.db` | 32 |
| 08:45 | 개장 전 점검(읽기 전용, FAIL이면 종료코드 1) | `scripts/preopen_check.sh` | `data/preopen_check.log` | 22 |
| 08:55 | 짝꿍 감지기 + 틱·호가 수집(15:20까지 크래시 재시작) | `scripts/pair_detect_daily.sh` | `data/pair_detect.log`, `data/pair_*.log`, DB `ticks`·`quotes` | 24 |
| 09:00–15:50, 10분마다 | 장중 DART 갱신(돌발 재료) | `scalp-dart --start <오늘>` | `data/dart.db` | 35 |
| 09:10 · 10:00 | 틱 수집 헬스체크(최근 20분) | `scalp-tick-health --minutes 20` | `data/tick_health.log` | 11-12 |
| 15:25 | 짝꿍 dry-run 일일 집계 | `python3 scripts/pair_daily_summary.py` | `data/pair_daily_summary.cron.log` | 47 |
| 15:26 | 매매일지 | `scripts/pair_journal.py` | `data/journal/<날짜>.md` | 49 |
| 15:27 | 필터 반사실 | `scripts/filter_counterfactual.py` | `data/filter_counterfactual_latest.md` | 56 |
| 15:40 | 잔류 프로세스 정리 | `pkill -f '[s]calp-tick-collect'` 등 | — | 28 |
| 15:45 | 당일 마감 리포트 | `scalp-morning --date today` | `data/morning/<날짜>.md` | 40 |
| 15:45 | 분봉 수집 상위 1,400종목 | `.venv/bin/python -m scalp_it.cli_intraday --universe-top 1400 --pages 6` | DB `minute_bars` | 80 |
| 16:00 | 틱 sanity(사전등록 28) | `scripts/tick_sanity.py --date today` | `data/tick_sanity_YYYYMMDD.md` | 16 |
| 16:05 | 뉴스판단 반응매매 그림자(55) | `scripts/news_judge_shadow.py` | 그림자 리포트 | 55 |
| 16:10 | 키움 테마 스냅샷 | `scalp-theme-snapshot --sleep 0.3` | DB `theme_groups`·`theme_members` | 13 |
| 16:10 | 수집 건강 점검(분커버 90% 미만 자동 등록) | `~/of80/.rlvenv/bin/python scripts/collect_health.py` | `data/bad_days_auto.json` | 85 |
| 16:20 | ETF 체결강도 리포트(81) | `scripts/etf_strength_81.py` | `data/etf81_report.md` | 60 |
| 17:00 | 호랑이 그림자 전일 문턱(86) | `~/of80/.rlvenv/bin/python scripts/tiger_86/prevq.py` | `data/tiger86_prevq.json` | 72 |
| 17:45 | 야간 job(짝꿍 스윕) | `deploy/research_run.sh uv run kqc nightly .` | `research/runs/pair-sweep-*`, `~/.kqc/nightly/` | 75 |
| 18:30 | 필터배제 커버리지 | `scalp-coverage --min-rate 0.295 0.12` | `data/coverage.jsonl` | 50 |

`scripts/db_guard.sh`는 split-brain을 만들므로 크론에 없다(`deploy/crontab.simnode:18`).
시간대×역할 그림은 [`docs/process/daily-ops.html`](docs/process/daily-ops.html)(원본 `daily-ops.workflow.json`)에 있다.

## 4. 모듈 맵 (`src/scalp_it/`)

### 4.1 패키지

| 패키지 | 책임 | 주요 의존(안 → 밖) |
|---|---|---|
| `realtime/` | 라이브 경로 전체: WS 수집(`collector`), 저장(`store`), 감지(`pair_detector`), 리스크(`risk_guard`), 주문 상태기계(`order_executor`), 알림(`alerts`), 장중 감시자(`leader_scan`·`program_flow`·`collect_fill`), 그림자(`etf_strength`·`tiger_shadow`·`rl_shadow*`·`rl_order_bridge`·`window_kernel`), 커버리지(`coverage`) | ← `cli_pair_detect`, `cli_tick`, `cli_coverage` / → `adapters`, `intraday.store`, `regular_session`, `ticksize`, krx-quant-core, `websockets` |
| `adapters/` | 외부 경계: 키움 REST(`kiwoom`), 키움 주문·보유종목 차단(`kiwoom_order`), DB 접속·일봉 로더(`db`), OpenDART(`dart`), 뉴스 SQLite(`news_db`) | ← 거의 모든 CLI·`universe`·`regular_session` / → kiwoom-client, krx-news-client, krx-quant-core, httpx, psycopg2 |
| `intraday/` | 분봉 저장·적재(`store`: `minute_bars`, `connect`, `ts_key`), 분봉 로더·피처 | ← `cli_intraday`, `realtime.store`, `universe` / → `adapters.kiwoom` |
| `dart/` | 공시 SQLite 저장(`store`: `disclosures`), 분류·이벤트 | ← `cli_dart`, `universe`, `cli_pair_detect` |
| `theme/` | 키움 테마 스냅샷 저장(`theme_groups`·`theme_members`) | ← `cli_theme` |
| `score/` | LLM 기사·공시 채점(`provider`: gemini/openai/anthropic HTTP, `prompt`, `schema`, `cache`, `batch`) | ← `score.cli`, `material_llm` |
| `news/` | 뉴스 SQLite(`articles`·`daily_news`), 중복 제거, 거래일 정렬 | ← `features`, `score` |
| `features/` | 일봉 레이어 피처(공시·뉴스·수급·LLM) | ← `cli`, `cli_layers`, `model` |
| `model/` | 베이스라인·레이어 모델(sklearn) | ← `cli`, `cli_layers` |
| `validate/` | 검증 통계(비교·게이트·단조성·PEAD) | ← 레이어 CLI |
| `report/` | 카드·마크다운·전진 로그·문턱 리포트 | ← `cli_today`, `cli_watch`, `cli_layers` |
| `closebet/` | 종가베팅 백테스트·피처·라벨(구 연구) | ← `cli_closebet`, `cli_cbet_watch` |
| 최상위 모듈 | `universe`(유니버스 선정), `regular_session`(정규장 기준가·종가 정문), `market_regime`(국면 게이트), `material_llm`(공시 LLM 재료 점수), `ticksize`, `journal`, `morning_report`, `layers`·`dataset`·`events`·`labels`(구 스윙 레이어 연구) | `universe`·`market_regime`·`regular_session` → `adapters.db` |

라이브에 쓰이지 않는 구 연구 경로: `cli`·`cli_layers`·`cli_today`·`cli_watch`·`cli_closebet`·`cli_cbet_watch`·`cli_dart_layers`·`score.cli`,
그리고 `features`·`model`·`validate`·`report`·`closebet`·`news`. 크론에서 호출하지 않는다(`deploy/crontab.simnode` 전체).

### 4.2 라이브 호출 그래프

```text
cron 08:55 (deploy/crontab.simnode:24)
└─ scripts/pair_detect_daily.sh
   ├─ cd <repo> || exit 1                         (:22, 경로는 BASH_SOURCE에서 유도)
   ├─ export ../quant-airflow/.env                (:23)
   ├─ source ~/.config/scalp-it/held.env (있으면)  (:27)
   ├─ pkill -f "[s]calp-tick-collect"             (:28)
   └─ while now < 15:20: uv run --extra pg scalp-pair-detect --live --live-order ...  (:207-233)
      └─ scalp_it.cli_pair_detect:main            (pyproject.toml [project.scripts])
         ├─ krx_quant_core.execution.oms.InstanceLock(data/pair_detect.lock)  (:2271-2278)
         └─ _main                                 (:2296)
            ├─ resolve_pairs (data/pair_watchlist.json)
            ├─ build_universe_inputs
            │  ├─ market_regime.evaluate_gate / previous_session
            │  ├─ universe.build_universe ──> adapters.db / regular_session / dart.db
            │  └─ material_llm.score_disclosures (--material-llm일 때만, 크론은 끔)
            ├─ PairDetector(...)                  realtime/pair_detector.py
            ├─ build_guard → RiskGuard            realtime/risk_guard.py ──> krx_quant_core.risk.KillSwitch
            ├─ build_order_executor → OrderExecutor
            │  └─ adapters/kiwoom_order.KiwoomOrderClient ──> krx_quant_core.execution.OrderGuard
            │       (SCALP_HELD_STOCK_CODES 비면 HeldStockConfigError → 실행기 꺼짐, 감지·수집은 계속)
            └─ run_live                           (:1425)
               ├─ adapters.kiwoom.KiwoomClient(...).token ──> kiwoom-client
               ├─ realtime.store.init_realtime_tables (KR_QUANT_DB)
               ├─ KiwoomRealtimeCollector | DualKeyCollector ──> websockets
               │   └─ on_frame → PairDetector.on_tick/on_quote → _emit_guarded → RiskGuard → OrderExecutor/AlertBus
               │   └─ realtime.store.insert_ticks/insert_quotes/insert_quote_events/insert_vi_events
               ├─ asyncio tasks: _watch_program_flow(ka90005) · _watch_leader_scan(ka10027)
               │                 _watch_entry_cutoff · _watch_collect_fill · _watch_breaking_materials(dart.db)
               └─ shadows: etf_strength.StrengthShadow · tiger_shadow.TigerShadow · rl_shadow_worker.ShadowWorker
```

## 5. 외부 의존성

### 5.1 외부 API

| 대상 | 방식 | 쓰는 곳 | 인증 출처 |
|---|---|---|---|
| 키움 REST | HTTPS, TR ID 방식. 시세: `ka10027`(등락률 상위), `ka90005`(프로그램 수급), `ka10080`(분봉), `ka90001`/`ka90002`(테마). 주문·계좌: `kt10000`/`kt10001`(매수/매도), `kt10003`(취소), `kt00018`, `ka10075`, `ka10001`, `ka00001`. 베이스 URL은 코어 `kiwoom_spec.KIWOOM_BASE` | `adapters/kiwoom.py`, `adapters/kiwoom_order.py`, `realtime/leader_scan.py`, `realtime/program_flow.py`, `cli_intraday.py`, `cli_theme.py` | `KIWOOM_APP_KEY`/`KIWOOM_APP_SECRET`(`adapters/kiwoom.py:61-62,71`) |
| 키움 WebSocket | `wss://api.kiwoom.com:10000/api/dostk/websocket`(모의 `mockapi.kiwoom.com`). LOGIN(REST 토큰) → REG(0B·0D·1h) → REAL, PING 되돌림. App key당 세션 1개 | `realtime/collector.py:1-20,41-42` | REST 토큰 재사용 |
| OpenDART | `krx_news_client.DartScraper` 위임, 키 로테이션·한도 초과 폴백 | `adapters/dart.py:1-54`, `cli_dart.py` | `DART_API_KEY`(`_2`, `_3` 선택, `adapters/dart.py:38`) |
| LLM(선택) | HTTPS 동기 호출. anthropic `https://api.anthropic.com/v1/messages`(기본 모델 `claude-haiku-5-5`, system `cache_control`, thinking 끔), gemini(기본 provider), openai | `score/provider.py:21-32,95-160,219-241` | `SWING_LLM_API_KEY` 또는 provider별 키 |
| Discord(선택) | 웹훅 POST | `realtime/alerts.py:67-80` | `PAIR_ALERT_DISCORD_WEBHOOK` |

### 5.2 데이터베이스

접속은 `adapters/db.py:34-40`(`KR_QUANT_DB` 또는 `--dsn`, postgres 접두면 psycopg2, 아니면 SQLite).
`KR_QUANT_DB`는 고정 호스트가 아니라 현재 PRIMARY를 가리켜야 하며, `scripts/preopen_check.sh:145-157`이
`pg_is_in_recovery()`로 확인한다.

| 테이블 | 쓰는 쪽 | 읽는 쪽 |
|---|---|---|
| `ticks` | `realtime/store.py:304`(감지기 겸 수집기) | `cli_tick_health`, `morning_report`, `realtime/coverage`, `realtime/etf_strength`, `intraday/store`, `cli_pair_detect`(폴링·경고) |
| `quotes` | `realtime/store.py:337` | `cli_tick_health` |
| `quote_events` | `realtime/store.py:376`(`SCALP_QUOTE_EVENTS=0`이면 끔) | 연구 스크립트 |
| `vi_events` | `realtime/store.py:416` | 연구 스크립트 |
| `minute_bars` | `intraday/store.py:59`(15:45 크론) | `universe`, `regular_session`, `intraday/loader` |
| `theme_groups`·`theme_members` | `theme/store.py:79,89`(16:10 크론) | `cli_pair_detect`(`_fetch_themes`) |
| `daily_bars`, `daily_bars_adjusted`, `stocks`, `supply_demand`, `earnings`, `delisted_stocks` | 이 레포 밖(quant-airflow 적재) | `adapters/db`, `universe`, `regular_session`, `market_regime`, `realtime/coverage`, `morning_report`, `cli_tick_health` |

`daily_bars` 계열의 종가·고저는 2026-09-14부터 애프터마켓이 섞여 있다. 정규장 기준가·종가는
`scalp_it.regular_session`으로만 구하고, `tests/test_regular_session.py`가 `src/`의 직접 SELECT를 막는다(CLAUDE.md "데이터 함정").

SQLite 파일: `data/dart.db`(`disclosures`, `dart/store.py:22`), `data/news.db`(`articles`·`article_codes`·`daily_news`,
`news/store.py`), `data/llm_material_cache.db`(`cli_pair_detect.py:2126`).

### 5.3 로컬 파일 경로

| 경로 | 내용 | 추적 여부 |
|---|---|---|
| `../quant-airflow/.env` | DB·키움·DART 자격증명. 크론과 런처가 export, `scripts/_envload.py:11-43`이 조상 폴더마다 찾는다 | 레포 밖 |
| `~/.config/scalp-it/held.env` | `SCALP_HELD_STOCK_CODES` | 레포 밖 (`pair_detect_daily.sh:27`) |
| `data/` | 로그(`pair_*.log`, `*.cron.log`), 그림자 jsonl, `dart.db`, `spool/`, `morning/`, `journal/`, `pair_STOP`, `pair_detect.lock`, `collect_pins_extra.txt`, `policy_rl92`, `tiger86_prevq.json`, `bad_days_auto.json` | 추적 안 함 |
| `research/runs/<study>/` | `PREREG.lock`·`FINAL.lock`·`RUNS.jsonl`·`TRIALS.jsonl` 원장. 코드만 쓴다 | 추적 |
| `research/bad_days.json` | 사람이 확정한 수집 불량일 | 추적 |
| `research/nightly.toml` | `kqc nightly` job 목록 | 추적 |
| `~/of80/.rlvenv`, `~/of80/*` | RL·밴딧 전용 venv와 학습 산출물(simnode에만) | 레포 밖 (`deploy/crontab.simnode:70`) |
| `~/.kqc/nightly/<날짜>/` | `kqc nightly` job 로그 | 레포 밖 (`research/nightly.toml:2`) |

### 5.4 환경변수

값은 적지 않는다. 이름과 읽는 위치만 적는다. 2026-12 부터 `src/` 의 읽기는 전부 `src/scalp_it/settings.py` 를 거친다
(아래 "읽는 곳" 은 그 값을 쓰는 호출부. 옮긴 내역은 [`docs/design/typed-config-and-schemas.md`](docs/design/typed-config-and-schemas.md)).

| 이름 | 용도 | 읽는 곳 | 필수 |
|---|---|---|---|
| `KR_QUANT_DB` | TimescaleDB PRIMARY DSN | `adapters/db.py:36`, `realtime/collector.py:795`, `cli_pair_detect.py:263,1507`, `morning_report.py:154`, `scripts/preopen_check.sh:145` | DB를 쓰는 모든 명령에 필수 |
| `KIWOOM_APP_KEY` / `KIWOOM_APP_SECRET` | 키움 REST·WS 인증 | `adapters/kiwoom.py:61-62,71-74`, `cli_pair_detect.py:652-653` | 라이브·수집·분봉·테마에 필수 |
| `KIWOOM_APP_KEY_2` / `KIWOOM_APP_SECRET_2` | 두 번째 세션으로 구독 정원 2배(`DualKeyCollector`) | `cli_pair_detect.py:1497-1498` | 선택 |
| `PAIR_DETECT_APP_KEY` / `PAIR_DETECT_APP_SECRET` | 감지기 전용 키(수집 데몬과 동시 실행용) | `cli_pair_detect.py:1314-1316,1478-1481` | 선택 |
| `SCALP_HELD_STOCK_CODES` | 보유 종목 하드 차단(쉼표 구분 6자리). 없으면 주문 클라이언트 생성 거부(fail-closed) | `adapters/kiwoom_order.py:129,143-146` | 주문 실행기에 필수 |
| `SCALP_HELD_STOCK_NAMES` | `코드:이름` 표시용 | `adapters/kiwoom_order.py:175` | 선택 |
| `DART_API_KEY` (`_2`, `_3`) | OpenDART 인증, 키 로테이션 | `adapters/dart.py:37-44`(`DartScraper.from_env`) | `scalp-dart`에 필수 |
| `PAIR_ALERT_DISCORD_WEBHOOK` | 알림 Discord 웹훅 | `realtime/alerts.py:70` | 선택(없으면 로그만) |
| `SCALP_QUOTE_EVENTS` | `0`이면 `quote_events` 수집 끔(기본 켬) | `realtime/collector.py:495` | 선택 |
| `SWING_LLM_PROVIDER` | LLM provider(`gemini` 기본, `anthropic`, `openai`, `fake`) | `score/provider.py:221` | 선택 |
| `SWING_LLM_MODEL` | 모델 ID 덮어쓰기 | `score/provider.py:224,231` | openai면 필수 |
| `SWING_LLM_API_KEY` / `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` / `OPENAI_API_KEY` | LLM 인증 | `score/provider.py:30-32,236` | LLM 경로에만 |
| `SWING_LLM_TIMEOUT` | LLM HTTP 타임아웃(기본 60초) | `score/provider.py:240` | 선택 |
| `SWING_NEWS_DB` | 뉴스 SQLite 경로(기본 `data/news.db`) | `adapters/news_db.py:32` | 선택 |
| `SCALP_ENVLOAD_OPTIONAL` | `1`이면 `quant-airflow/.env`가 없어도 `_envload` import 허용(테스트·CI용) | `scripts/_envload.py:34` | 선택 |

## 6. 공통 의존 패키지

| 패키지 | 핀 | 역할 |
|---|---|---|
| `krx-quant-core[db]` | `==0.9.0` (`pyproject.toml:24`) | 시장 규칙·주문 가드·체결 판정·킬스위치·`InstanceLock`·검증 통계·`kqc` CLI(`prereg lock`, `nightly`). 매핑 표는 [`docs/guide.md`](docs/guide.md#공통-코어-의존성-krx-quant-core) |
| `kiwoom-client` | `>=0.4.0` | 키움 REST 클라이언트 |
| `krx-news-client` | `>=0.4.0` | OpenDART 스크레이퍼 |
| `websockets` | `>=12.0` | WS 수집(지연 임포트, `collector.py:571-577`) |
