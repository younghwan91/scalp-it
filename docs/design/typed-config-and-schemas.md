# 타입 있는 설정과 I/O 스키마 — 설계와 1단계

상태: 1단계 구현(이 문서와 같은 PR). 2단계 이후는 계획이다.
기준 커밋: `2d7e5c2`(옮기기 전 위치). "현재" 열은 1단계 적용 뒤 위치다.

## 1. 문제

- 환경변수를 `src/` 20여 곳에서 직접 읽었다. 같은 변수도 자리마다 기본값·`strip`·빈 문자열 처리가 조금씩 달랐다.
  `KIWOOM_APP_KEY`는 `api_credentials`에선 strip하고 장중 감시자에선 원문을 썼고, `PAIR_DETECT_APP_KEY` 우선 규칙은
  `cli_pair_detect.py` 두 곳에 복붙돼 있었다.
- 라이브 경로의 시간·크기 상수(flush 주기, 백오프, 핸드셰이크 타임아웃, Discord 타임아웃, HTTP 타임아웃, 감시자 주기
  하한)가 이름 없는 리터럴이었다. 왜 그 값인지는 주석이나 사고 기록에만 남아 있었다.
- 파서 → 버퍼·스풀 → insert로 건너가는 틱·호가·VI 행은 맨 `dict`였다. 키 목록은 `store.TICK_COLUMNS` 등에서 미루어
  짐작할 수밖에 없었다.

## 2. 인벤토리

### 2.1 환경변수 읽기 (`src/`)

| 변수 | 옮기기 전 위치(`2d7e5c2`) | 옛 식 | 현재 위치 → settings |
|---|---|---|---|
| `KR_QUANT_DB` | `adapters/db.py:58` | `dsn or os.environ.get(...)` | `adapters/db.py:59` → `DatabaseSettings.resolve` |
| `KR_QUANT_DB` | `realtime/collector.py:856` (`_reconnect_db`) | `self._dsn or os.environ.get(...)` | `realtime/collector.py:876` → `DatabaseSettings.resolve` |
| `KR_QUANT_DB` | `morning_report.py:154` | `os.environ.get(...)` | `morning_report.py:155` → `DatabaseSettings.dsn` |
| `KR_QUANT_DB` | `cli_pair_detect.py:263,562,900,1544,1547,1721,1802,1911,2352` | `args.dsn or os.environ.get(...)` | 같은 9곳이 `_resolve_dsn(args.dsn)`(`cli_pair_detect.py:70`) → `DatabaseSettings.resolve` |
| `KIWOOM_APP_KEY`·`_SECRET` | `adapters/kiwoom.py:71-73` (`api_credentials`) | `str(src.get(K) or "").strip()` | `adapters/kiwoom.py:75` → `KiwoomSettings.app_key` + 호출부 strip |
| `KIWOOM_APP_KEY`·`_SECRET` | `cli_pair_detect.py:652-653` (프로그램 수급), `:745-746` (대장 스캔) | `os.environ.get(K, "")`, strip 없음 | `cli_pair_detect.py:665,758` → `KiwoomSettings.app_key`(원문) |
| `PAIR_DETECT_APP_KEY`·`_SECRET` | `cli_pair_detect.py:1313-1316` (`_connect_order_client`) | `env=dict(os.environ)`에 전용 키 덮어쓰기 | `cli_pair_detect.py:1326` → `KiwoomSettings.detector_credentials_env()` |
| `PAIR_DETECT_APP_KEY`·`_SECRET` | `cli_pair_detect.py:1512-1516` (`run_live`) | 같음 + `dedicated` 참/거짓으로 정원 결정 | `cli_pair_detect.py:1522-1524` → `detector_credentials_env()`·`has_dedicated_detector_key` |
| `KIWOOM_APP_KEY_2`·`_SECRET_2` | `cli_pair_detect.py:1532-1533` | `os.environ.get(K, "").strip()` | `KiwoomSettings.app_key_2`(strip한 값) |
| `SCALP_HELD_STOCK_CODES` | `adapters/kiwoom_order.py:143-144` (`held_stock_codes`) | `(env.get(K) or "").strip()`, 비면 `HeldStockConfigError` | `adapters/kiwoom_order.py:140` → `HeldStockSettings.codes_raw`. 파싱·fail-closed는 그대로 `held_stock_codes` |
| `SCALP_HELD_STOCK_NAMES` | `adapters/kiwoom_order.py:175` | `(os.environ.get(K) or "").split(",")` | `adapters/kiwoom_order.py:171` → `HeldStockSettings.names_raw` |
| `PAIR_ALERT_DISCORD_WEBHOOK` | `realtime/alerts.py:70` | `webhook_url or os.environ.get(...)` | `realtime/alerts.py:75` → `AlertSettings.discord_webhook` |
| `SCALP_QUOTE_EVENTS` | `realtime/collector.py:495` | `get(K, "1").strip() != "0"` | `realtime/collector.py:514` → `CollectorSettings.quote_events` |
| `SWING_NEWS_DB` | `adapters/news_db.py:32` | `path or get(K) or "data/news.db"` | `adapters/news_db.py:33` → `NewsSettings.news_db_path` |
| `SWING_LLM_PROVIDER`·`_MODEL`·`_API_KEY`·`_TIMEOUT`, `GEMINI_`·`OPENAI_`·`ANTHROPIC_API_KEY` | `score/provider.py:220-240` (`provider_from_env`) | 아래 2.1.1 | `score/provider.py:218` → `LLMSettings` |
| (환경 전체 복사) | `score/cli.py:68` | `dict(os.environ)` 뒤 `--provider`·`--model` 덮어쓰기 | `score/cli.py:68` → `environ_snapshot()` |

2.1.1 LLM 규칙(그대로 옮겼다): provider는 `get(K, "gemini").strip().lower()`이고 빈 값은 빈 문자열로 남아 "모르는
provider" 오류가 된다. fake 모델은 키가 **없을 때만** `fake-1`이고 빈 값이면 빈 모델명이다. 나머지 provider는
`model or DEFAULT_MODELS[name]`. 키는 `SWING_LLM_API_KEY or <provider 키>` 순서로 본다. 타임아웃은
`float(get(K, "60"))`. 검사 순서(provider → 모델 → 키 → 타임아웃)는 `provider_from_env`에 남겼다. 그래서 잘못된 타임아웃
값의 오류가 provider 오류보다 먼저 나지 않는다.

**옮기지 않은 것(의도적)**

| 자리 | 이유 |
|---|---|
| `adapters/dart.py:37-44` `DartScraper.from_env(env=env)` (`DART_API_KEY`, `_2`, `_3`) | 읽기는 `krx_news_client` 라이브러리 안에서 일어나고, `src/`에는 직접 읽기가 없다. 키 로테이션 규칙이 라이브러리 계약이다 |
| `scripts/_envload.py` (`SCALP_ENVLOAD_OPTIONAL`, `.env` 적재) | 범위 밖(이 PR은 `src/`만). import 시점에 `.env`를 `os.environ`에 쓰는 로더라 성격이 다르다 |
| `scripts/*.py` 43개 파일(`KR_QUANT_DB` 36곳, 연구별 `RL9x_*`·`FLOW8x_FORWARD` 등) | 연구 스크립트. 3단계 후보 |
| 셸(`scripts/pair_detect_daily.sh`, `scripts/preopen_check.sh`, `deploy/*`) | 손대지 않는다(라이브 런처 플래그는 테스트가 고정) |
| `tests/test_store_pg.py:28` `SCALP_IT_TEST_PG_DSN` | 테스트 전용 |

### 2.2 라이브 경로의 매직 넘버

1단계에서 이름을 붙인 것. 값은 하나도 바꾸지 않았다.

| 상수 | 값 | 위치 | 쓰임 |
|---|---|---|---|
| `REG_LIMIT` | 100 | `realtime/collector.py:47` | 커넥션당 등록(종목×type) 한도. 원래 이름이 있었다 |
| `DEFAULT_FLUSH_INTERVAL_S` | 1.5 | `realtime/collector.py:51` | `KiwoomRealtimeCollector(flush_interval=)` 기본값 |
| `_MIN_FLUSH_INTERVAL_S` | 0.2 | `realtime/collector.py:53` | flush 주기 하한 |
| `DEFAULT_MAX_BACKOFF_S` | 5.0 | `realtime/collector.py:55` | `max_backoff` 기본값(`test_collector_reconnect`가 ≤5.0 고정) |
| `_INITIAL_BACKOFF_S` | 1.0 | `realtime/collector.py:57` | 재연결 백오프 시작·리셋 값 |
| `WS_OPEN_TIMEOUT_S` | 5.0 | `realtime/collector.py:59` | `websockets.connect(open_timeout=)` |
| `HANDSHAKE_REPLY_TIMEOUT_S` | 10.0 | `realtime/collector.py:61` | `_recv_reply` LOGIN·REG 응답 시한 |
| `_CONTROL_LOG_MAXLEN` | 300 | `realtime/collector.py:63` | SYSTEM 프레임 로그 자르기 |
| `VI_RAW_DUMP_LIMIT`·`_VI_RAW_DUMP_MAXLEN` | 3·2000 | `realtime/collector.py:108-109` | 원래 이름이 있었다 |
| `_QEVENT_BUF_CAP`·`_QEVENT_MAX_FAILURES` | 200,000·3 | `realtime/collector.py:1059,1061` | 원래 이름이 있었다(클래스 속성) |
| `DISCORD_TIMEOUT_S` | 5.0 | `realtime/alerts.py:34` | `DiscordSink(timeout=)` 기본값 |
| `HTTP_TIMEOUT_S` | 30.0 | `adapters/kiwoom.py:64` | `KiwoomClient` 기본 `httpx.Client(timeout=)` |
| `_PG_CONNECT_DEFAULTS` | timeout 5, keepalive 10/5/3 | `adapters/db.py:40` | 원래 이름이 있었다 |
| `_PROGRAM_FLOW_MIN_INTERVAL_S` | 30.0 | `cli_pair_detect.py:62` | `--program-interval` 하한 |
| `_LEADER_SCAN_MIN_INTERVAL_S` | 5.0 | `cli_pair_detect.py:63` | `--leader-scan-interval` 하한 |
| `_COLLECT_FILL_MIN_INTERVAL_S` | 0.5 | `cli_pair_detect.py:64` | `--collect-fill-interval` 하한 |
| `_BREAKING_MIN_INTERVAL_S` | 30.0 | `cli_pair_detect.py:65` | `--breaking-interval` 하한 |
| `_NO_ENTRY_AFTER_POLL_S` | 20.0 | `cli_pair_detect.py:67` | `--no-entry-after` 확인 주기 |
| `ALREADY_RUNNING_WAIT_S` | 60.0 | `cli_pair_detect.py:2307` | 원래 이름이 있었다 |

남긴 것: argparse 기본값(`--unfilled-timeout 15.0` 등)과 `order_executor.unfilled_timeout=15.0` 같은 생성자 기본값은
CLI가 정본이라 그대로 뒀다. `rejected[:5]`·`last[:10]` 같은 로그 표시 길이와 `dry_run()`(장외 점검)의 `max_frames=20`·
`timeout=30.0`도 그대로다.

### 2.3 모듈 경계를 건너는 dict 레코드

| 레코드 | 만드는 곳 | 소비하는 곳 | 1단계 |
|---|---|---|---|
| 틱 행 | `collector.parse_tick_values` | 수집기 `_tick_buf` → 스풀 `ticks.jsonl` → `store.insert_ticks`. 감지기 쪽은 `cli_pair_detect` 리플레이·그림자(`_feed_*_shadow`) | `TickRow` |
| 호가 행 | `collector.parse_quote_values` (+ `parse_real_message`가 `qseq`·`ticks_before`) | `_quote_buf` → `quotes.jsonl` → `store.insert_quotes` | `QuoteRow` |
| 호가 이벤트 행 | 같은 dict에 수집기 `_handle_raw`가 `recv_ts`를 붙인다 | `_qevent_buf` → `store.insert_quote_events` (스풀 없음) | `QuoteEventRow` |
| VI 행 | `collector.parse_vi_values` | `_vi_buf` → `vi.jsonl` → `store.insert_vi_events` | `ViRow` |
| 알림 레코드 | `pair_detector.Alert.to_dict()`(`pair_detector.py:393`, dataclass `asdict` + ts 문자열화) | `LogFileSink` → `data/pair_alerts.log`(jsonl), `scripts/pair_journal.py` 등이 읽는다 | 2단계 |
| 필터 신호 레코드 | `pair_detector.FilteredSignal.to_dict()`(`:462`) | 같은 로그 파일(구분 키로 섞임) | 2단계 |
| 통지 레코드 | `LogFileSink.notice`의 `{"notice", "day"}`(`alerts.py:60`) | 같은 로그 파일 | 2단계 |
| 가상 포지션 레코드 | `risk_guard.PositionLogSink._write`(`risk_guard.py:939`) | `data/pair_positions.log`, `data/positions/*.jsonl` | 2단계 |
| 그림자 레코드 | `cli_pair_detect` `sink(rec)` 세 곳(`:1738` ETF81, `:1807` RL, `:1930` 호랑이86), `{"day", **rec}` | `data/*_shadow.jsonl`, 판정 스크립트 | 2단계 |

## 3. 목표 설계

- **설정**: `scalp_it.settings`가 환경변수의 유일한 정문이다. 관심사마다 frozen dataclass를 하나씩 두고 각각
  `from_env(environ=None)`을 가진다. pydantic은 쓰지 않는다(의존성 추가 없음).
  - 호출 때 읽는다. import 시점 캐시는 금지다. 테스트는 함수 호출 직전에 `monkeypatch.setenv`를 하고, 런처는
    프로세스마다 `.env`를 export한다. 그래서 "설정 객체를 시작할 때 한 번 만들어 넘긴다"는 2단계에서도 **진입점에서만**
    한다.
  - `from_env`는 원문을 모으고, 계약(예외 타입·메시지·검사 순서)은 소유 모듈에 남긴다. 예를 들어 보유 종목 차단 목록의
    fail-closed는 `kiwoom_order.held_stock_codes`가 정본이다.
  - 비밀 필드는 `repr=False`다.
  - 가드: `tests/test_settings.py::test_src_reads_environment_only_through_settings`가 AST로 `src/` 전체를 훑는다.
    `os.environ`, `os.getenv`, 별칭 import, `from os import environ`이 `settings.py` 밖에서 나오면 실패한다. 예외는
    `ENV_READ_ALLOWLIST`에 이유와 함께 적는다. 지금은 `settings.py` 하나다.
- **스키마**: `scalp_it.realtime.schemas`의 `TypedDict`를 쓴다. 런타임에는 그냥 dict라 핫 패스 비용이 0이다. dataclass로
  바꾸지 않는다. 스풀에서 되살린 행은 `ts`가 문자열이라 `datetime | str`로 적었다.
  `tests/test_realtime_schemas.py`가 스키마 키, `store.*_COLUMNS`, 실제 파서·수집기 출력의 세 쪽을 맞물려 고정한다.
- **상수**: 값이 사는 모듈에 이름을 붙여 둔다. 런타임 조정이 필요해지면 그때 settings로 올린다. 지금 올리면 환경변수가
  늘어나 라이브 값이 호스트마다 갈라질 위험이 생긴다.

## 4. 단계

| 단계 | 내용 | 상태 |
|---|---|---|
| 1 | `settings.py` + `src/` 환경변수 전부 이관, AST 가드. `realtime/schemas.py` + 파서·insert 시그니처. 라이브 경로 상수 이름 붙이기. 이 문서 | **이 PR** |
| 2 | 알림·필터 신호·포지션·그림자 jsonl 레코드에 `TypedDict`(쓰는 쪽 `to_dict`/`_write`/`sink`와 읽는 쪽 `scripts/pair_journal.py` 등을 같이). `_feed_*_shadow(ticks: list[dict])`를 `TickRow`로. 진입점(`cli_pair_detect.main`)에서 설정 묶음을 한 번 만들어 하위 함수에 넘기는 방식 검토 | 계획 |
| 3 | `scripts/`의 `KR_QUANT_DB` 36곳과 연구별 환경변수를 `settings`로 옮긴다(`_envload` 적재 순서 확인 필요). 원하면 가드 범위를 `scripts/`로 넓힌다 | 계획 |
| 4 | (선택) mypy 같은 정적 검사를 CI에 report-only로 붙여 TypedDict를 실제로 검사한다. 지금은 CI가 pytest만 돈다 | 계획 |

## 5. 동작 보존 근거(1단계)

- 각 `from_env`는 옮기기 전 식을 한 줄씩 옮겼다. `tests/test_settings.py`가 옛 식과 새 경로를 같은 입력으로 나란히
  계산해 비교한다(`resolve`의 `or`, 감지기 전용 키 덮어쓰기, `SCALP_QUOTE_EVENTS`, 차단 목록 fail-closed, LLM 오류 순서).
- 옛 모듈 전역 이름은 별칭으로 남겼다: `kiwoom_order.HELD_CODES_ENV`·`HELD_NAMES_ENV`, `news_db._DEFAULT_PATH`,
  `provider._ENV_KEY_NAMES`, `kiwoom._KEY_ENV`·`_SECRET_ENV`. 기존 import와 테스트는 고치지 않았다.
- `run_live` 소스를 검사하는 정적 테스트(`_secondary_token(KiwoomClient, key2, secret2)`, `dual_key = token2 is not None`,
  `conn2 = connect(`의 순서)와 수집기 정적 테스트(`open_timeout`, `ping_interval=None`, `backoff * 2`, `_max_backoff`)가
  기대하는 문자열을 그대로 뒀다.
- 읽는 시점: 옛 코드도 모두 함수 안에서 읽었다. 새 코드도 같은 함수 안에서 `from_env()`를 부른다. `run_live`는 키
  다섯 개를 한 번에 읽는데, 옛 코드는 같은 함수 안에서 몇 줄 간격으로 나눠 읽었다. 그 사이 환경이 바뀌는 경로는 없다.
