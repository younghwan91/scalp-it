# ROADMAP — 감사 후속 처리 현황과 남은 작업

- 기준 커밋: `2d7e5c2` (main, 2026-12-07). 아래 `path:line`은 모두 이 커밋에서 다시 찾은 위치다.
  [`AUDIT_MASTER.md`](AUDIT_MASTER.md)의 줄 번호는 `bc9cb0e` 기준이라 지금 코드와 어긋난다.
- 방법: 읽기 전용 재검증. 남은 항목 하나하나를 현재 main 코드에서 다시 읽고, 이미 고쳐졌거나 더는 해당하지 않으면 뺐다.
- 범위: **엔지니어링만** 다룬다. 새 매매 전략, 기각된 연구의 재개는 이 문서의 대상이 아니다(§4).
- 진행 중인 다른 PR: CI 품질 게이트(`ci/workflows-and-quality-gates`, 아래 "PR6"), 타입 있는 설정·스키마
  (`refactor/typed-configs-and-schemas`, 아래 "PR7"). 두 PR의 범위는 여기서 이슈로 만들지 않았다.

## 1. 처리 현황

| ID | 상태 | PR | 비고 |
|---|---|---|---|
| A-01, A-02 | 완료 | #16 | 보조 키 토큰·REST 실패를 단일 키·실행기 없음으로 강등 |
| A-03 | 완료 | #20 | 정상 close도 끊김으로 기록하고 백오프 |
| A-04 | **일부** | #20 | 거절 응답을 로그·`reg_rejections`로 센다. `have`·`added_codes`는 되돌리지 않는다 → §2.2 |
| A-05 | 완료 | #15 | `entry_limit_price`(`realtime/pair_detector.py:180`). 코어 이전 후보 → §3.5 |
| A-06, P2 | 완료 | #14 | connect timeout·keepalive. flush를 루프 밖으로 빼는 일(P10)은 남았다 → §2.1 |
| A-07 | **일부** | #18 | Discord `urlopen` 응답을 닫는다. REST·웹훅이 여전히 이벤트 루프 안 → §2.1 |
| A-09 | **일부** | #19 | 스풀 append·원자 쓰기. 결정적 오류 배치의 bisect 격리는 없다 → §2.2 |
| A-10, P1 | 완료 | #19 | |
| A-12 | 완료 | #17 | 라이브 `.env` 로더 통일. 연구 스크립트 docstring 속 옛 로더는 실행 경로가 아니라 제외 |
| A-14(=P17), A-15 | 완료 | #20 | |
| P3 | 완료 | #18 | 실주문 체결 조회 간격 제한 |
| C-01, C-03 | 완료 | #17 | |
| C-06 | 완료 | #12 | |
| (새 발견) 불타기 체결 판정 | 완료 | #22 | 라이브 불타기 추가매수 체결 판정 수정. 대신 정책 결정이 하나 남았다 → §5.1 |
| 정적 테스트 묶음 | 완료 | #13 | |

남은 항목: A-04(나머지), A-07(나머지), A-08, A-09(나머지), A-11, A-13, A-16~A-21, P4~P16(P10 포함), P18,
D1~D9, C-02, C-04, C-05, 불타기 정책 결정. 재검증 결과 **빠진 항목은 없다** — 모두 현재 main에 그대로 남아 있다(위치는 §2).

이슈로 옮긴 것(우선순위 순, 최대 10건): high — [#25](https://github.com/younghwan91/scalp-it/issues/25) P10,
[#26](https://github.com/younghwan91/scalp-it/issues/26) A-07, [#27](https://github.com/younghwan91/scalp-it/issues/27) 불타기 결정 ·
medium — [#28](https://github.com/younghwan91/scalp-it/issues/28) A-04, [#29](https://github.com/younghwan91/scalp-it/issues/29) P4·P5,
[#30](https://github.com/younghwan91/scalp-it/issues/30) A-08, [#31](https://github.com/younghwan91/scalp-it/issues/31) A-09,
[#32](https://github.com/younghwan91/scalp-it/issues/32) A-13, [#33](https://github.com/younghwan91/scalp-it/issues/33) A-11,
[#34](https://github.com/younghwan91/scalp-it/issues/34) C-02. 나머지는 이 문서의 표로만 추적한다.

## 2. 남은 Medium·Low 항목 (주제별)

우선순위: **P-high** 다음 라이브 변경 전에, **P-mid** 이번 달, **P-low** 정리할 때. 라이브 경로를 고치는 PR은 작게 하나씩 내고,
main 머지분은 다음 평일 07:50에 라이브가 된다는 점을 잊지 않는다.

### 2.1 이벤트 루프 안의 블로킹 I/O

| ID | 우선 | 현재 위치 | 제안 | 완료 조건 | 이슈 |
|---|---|---|---|---|---|
| P10 | P-high | `src/scalp_it/realtime/collector.py:842-845` (`_flush_loop`가 `self._flush()` 동기 호출), insert 경로 `:990-1035` | 버퍼를 루프 스레드에서 스왑한 뒤 복사본을 `asyncio.to_thread`로 insert. 실패 시 되돌림은 루프 스레드에서. `_conn`은 flush 스레드 하나만 쓰게 한다 | DB를 2초 지연시키는 목에서 `_handle_raw`·PING 응답이 막히지 않는다. 순서·중복 없음 테스트, env DSN 재연결 경로 포함(`test_realtime_collector.py`, `test_collector_reconnect.py`) | [#25](https://github.com/younghwan91/scalp-it/issues/25) |
| A-07 | P-high | 잔고조회 `src/scalp_it/adapters/kiwoom_order.py:369-382`(`_preorder_holdings_guard`) ← `submit :481`, HTTP 클라이언트 `src/scalp_it/adapters/kiwoom.py:261`(`timeout=30.0`), 호출 경로 `cli_pair_detect.py:1566-1600`(on_frame). 웹훅 `src/scalp_it/realtime/alerts.py:87,103`(동기 `urlopen`) | 단기: REST timeout을 `httpx.Timeout(3.0, connect=2.0)`으로. 근본: Discord 전송은 큐+전용 스레드, 잔고조회는 스레드에서 돌리고 결과를 다음 틱에 반영 | 30초 지연 목에서 on_frame 한 번이 3초 안에 돌아온다. 웹훅 실패·지연이 프레임 처리 시간에 0으로 기여한다 | [#26](https://github.com/younghwan91/scalp-it/issues/26) |
| P11 | P-mid | `src/scalp_it/cli_pair_detect.py:778`(`_scan_sectors`), `:817`·`:1099`(`_breaking_meta`), 정의 `:895-907`(연결을 닫지 않는다), `:548-591` | `await asyncio.to_thread(...)`로 부르고 `_scan_sectors`에 `finally: conn.close()` | 연결 누수 없음(목 connect의 close 호출 횟수), 워처 한 회차가 루프를 막지 않는다 | — |
| P12 | P-low | `src/scalp_it/universe.py:836`, `:890` | `contextlib.closing(sqlite3.connect(...))` | 같은 함수 호출 후 연결이 닫혀 있다 | — |
| P16 | P-low | `src/scalp_it/cli_pair_detect.py:1730`, `:1799`, `:1922` | sink 파일 핸들을 한 번 열고 줄 버퍼로 유지, 종료 때 닫기 | 기록 N건에 open 1회 | — |

### 2.2 수집기 견고성

| ID | 우선 | 현재 위치 | 제안 | 완료 조건 | 이슈 |
|---|---|---|---|---|---|
| A-04(나머지) | P-mid | `src/scalp_it/realtime/collector.py:686-688`(send 성공만으로 `have`·`added_codes` 반영), 거절 처리 `:801-828`(`_handle_control`, 되돌리지 않음) | **먼저 실서버 스모크**로 키움 장중 REG 응답이 어느 배치에 대한 것인지 짝지을 수 있는지 확인(AGENTS.md "브로커 API 가설" 규칙). 짝지을 수 있으면 grp별 대기 future로 응답을 확인하고 거절 시 `have`를 되돌린다 | 스모크 결과(응답 필드·순서)를 문서로 남긴다. 그 근거로 만든 목 테스트에서 거절 배치가 `rejected_codes`에 들어가고 `have`에서 빠진다 | [#28](https://github.com/younghwan91/scalp-it/issues/28) |
| A-09(나머지) | P-mid | `src/scalp_it/realtime/collector.py:1017-1028`(`_try`의 `except Exception`이 모든 오류를 순단으로 취급) | SQLSTATE 22·23·42 계열(`DataError`·`IntegrityError`·`ProgrammingError`)이면 배치를 반으로 쪼개 범인 행만 격리 파일로 빼고 나머지는 넣는다. 순단은 지금처럼 보존·재연결 | 불량 행 1개가 섞인 배치 목에서 나머지 행이 들어가고 격리 파일에 1행이 남는다. 순단 목은 기존 동작 그대로 | [#31](https://github.com/younghwan91/scalp-it/issues/31) |
| A-08 | P-mid | `src/scalp_it/cli_pair_detect.py:1570-1600`(try가 프레임 전체) | try를 틱 단위로 좁히고(가드→실행기→감지기 순서 유지) `traceback.print_exc()` | 틱 X에서 detector가 예외를 내도 같은 프레임의 틱 Y가 `guard.on_tick`·`executor.on_tick`에 도달한다(테스트) | [#30](https://github.com/younghwan91/scalp-it/issues/30) |
| A-11 | P-mid | `src/scalp_it/realtime/collector.py:643-690`(`add_codes`), `:692-`(`remove_codes`). 호출 태스크 3개: `_watch_leader_scan`(`cli_pair_detect.py:717`), `_watch_collect_fill`(`:936`), `_watch_breaking_materials`(`:1044`) | `asyncio.Lock` 하나로 `add_codes`·`remove_codes` 전체를 감싼다 | `ws.send`가 양보하는 목에서 두 태스크가 동시에 추가해도 `have`가 등록 한도를 넘지 않는다 | [#33](https://github.com/younghwan91/scalp-it/issues/33) |
| A-16 | P-low | `src/scalp_it/realtime/collector.py:1222-1229`(`dry_run`: `json.loads(await ws.recv())` 2회, `open_timeout` 없음) | `_recv_reply`로 바꾸고 `open_timeout=5.0` | 사이에 PING이 끼는 목에서 LOGIN·REG 판정이 맞다 | — |
| A-17 | P-low | `src/scalp_it/cli_tick.py:180-181`(낡은 `conn`, 전 테이블 count) | try로 감싸고 `collector._conn` 사용, 당일 범위로 한정 | 재연결 뒤 종료해도 exit 0 | — |
| A-18 | P-low | `src/scalp_it/cli_pair_detect.py:960-972`(collector A의 커넥션을 빌려 SELECT, rollback·close 없음) | 실패 시 `conn.rollback()`, `finally: cur.close()`. 가능하면 전용 단명 커넥션 | SELECT 실패 목 뒤 collector insert가 `InFailedSqlTransaction` 없이 성공 | — |
| A-21 | P-low | `src/scalp_it/cli_pair_detect.py:1560`(`trade_date = date.today()`) 외 naive 시각 전부, `scripts/preopen_check.sh`(TZ 검사 없음) | 기동 때 `time.strftime('%z') == '+0900'` 단언, preopen 점검에 TZ 항목 | TZ=UTC로 띄우면 기동이 명시적으로 죽는다 | — |

### 2.3 그림자·감지기의 메모리와 CPU

| ID | 우선 | 현재 위치 | 제안 | 완료 조건 | 이슈 |
|---|---|---|---|---|---|
| P4·P5 | P-mid | `src/scalp_it/realtime/tiger_shadow.py:55-56`·`:145-148`·`:200-201`(체결강도 이력 무한 증가), `:70`·`:121-135`(`_dstr_rows` 무한 증가 + 매분 `sorted`) | 30초 창 deque로 잘라내기, 분위는 `np.quantile`(linear) 또는 증분 정렬 | 리플레이 엔진 `scripts/tiger_86/engine.py`와 같은 입력에서 신호가 동일(패리티 테스트, §3.7). 하루치 합성 입력에서 상주 메모리가 일정 | [#29](https://github.com/younghwan91/scalp-it/issues/29) |
| P6 | P-mid | `src/scalp_it/realtime/collector.py:778-781`, `src/scalp_it/cli_pair_detect.py:1572` | 파싱 결과를 `on_frame(msg, ticks, quotes)`로 넘기고 감지기는 읽기만 | 프레임당 `parse_real_message` 1회. 감지기가 행 dict를 바꾸지 않는다는 테스트 | — |
| P7 | P-mid | `src/scalp_it/realtime/pair_detector.py:1065`(`_leader_trigger`가 상한가 판정 전에 `_ret` 계산), `_price_at :1238` | 상한가 근접 판정 뒤로 `_ret` 이동 | 기존 감지기 테스트 그대로 통과, `kind is None` 틱에서 `_price_at` 호출 0회 | — |
| P8 | P-mid | `src/scalp_it/realtime/pair_detector.py:968-973`(벽 이력 240초 보관, 3초 창만 사용), `:724`·`:1002`(`_sells`/`_sell_krw`) | 실제 창 길이로 자르기, 매도 합은 러닝 합 | 판정 동일(기존 테스트), 이력 길이가 창 길이로 제한 | — |
| P9 | P-low | `src/scalp_it/realtime/pair_detector.py:821-841`(`limit_up` 매번 재계산) | 종목별 캐시, `_prev_close` 변경 시 무효화 | 판정 동일 | — |
| P18 | P-low | `src/scalp_it/cli_pair_detect.py:1833`(`maxsize=100_000`) | 2만으로 낮추기(버리기 정책은 이미 있다) | — | — |

### 2.4 로깅·관측

| ID | 우선 | 현재 위치 | 제안 | 완료 조건 | 이슈 |
|---|---|---|---|---|---|
| A-13 | P-mid | `src/scalp_it/realtime/collector.py:480`(기본 로거 `print`), `src/scalp_it/cli_pair_detect.py:1271`(실행기 `notice=print`), `:1599`(예외 문자열만), `src/scalp_it/realtime/alerts.py:54,63,91,106,120,128` | 라이브 데몬 로그 줄마다 `HH:MM:SS.mmm` 접두, 예외 처리 지점에 traceback. 사용자용 요약 print는 그대로 | `data/pair_detect.log`의 경보·끊김·예외 줄이 모두 시각을 갖는다(로거 단위 테스트) | [#32](https://github.com/younghwan91/scalp-it/issues/32) |

### 2.5 운영·크론 위생

| ID | 우선 | 현재 위치 | 제안 | 완료 조건 | 이슈 |
|---|---|---|---|---|---|
| C-04 | P-low | `deploy/crontab.simnode:83`(15:45 분봉만 `.venv/bin/python`) | `uv run --extra pg scalp-intraday ...`로 바꾸거나 의도를 주석으로 | 크론 파일 정적 테스트가 `.venv/bin/python`을 허용 목록으로만 통과시킨다 | — |
| P13 | P-mid | `scripts/filter_counterfactual.py:148-156`(세션×영업일×통지 N+1) | (종목, 날짜)별 틱 시각을 한 번에 읽어 `searchsorted` | 같은 입력에서 결과 동일, 쿼리 수가 (종목, 날짜) 수 이하 | — |
| P14 | P-mid | `scripts/news_judge_shadow.py:238`(트리거마다 그 종목·그날 틱 전체 재조회) | `(code, date)` 캐시 또는 정렬 후 직전 키만 유지 | 결과 동일, 조회 수가 (종목, 날짜) 수 | — |
| P15 | P-low | `src/scalp_it/cli_tick_health.py:151-193`(같은 창 5회 스캔) | `count(*) filter (...)`로 1·3·4번 합치기 | 출력 동일, 스캔 3회 | — |
| A-19 | P-low | `.gitignore:12-13`(`.env`, `.env.*`만) | `*.env`, `!.env.example`, `*.pem`, `*.p12`, `credentials*.json`, `token*.json` 추가 | `git check-ignore held.env` 가 걸린다 | — |
| A-20 | P-low | `src/scalp_it/score/batch.py:72-90`(동기 루프·재시도), `src/scalp_it/score/provider.py:185-194` | Anthropic 경로를 Message Batches로(quant-airflow `collectors/news_judge.py` 참조). 당장은 기동 경로 데드라인. 크론에서는 꺼져 있다 | `--material-llm` 기동이 데드라인 안에 끝난다 | — |

### 2.6 데드 코드·의존성

`uv.lock`은 로컬에서 다시 만들 수 없는 조건이라(공유 호스트), 의존성 변경은 `uv lock`과 전체 테스트를 돌릴 수 있는 세션에서 한다.

| ID | 우선 | 현재 위치 | 제안 | 완료 조건 | 이슈 |
|---|---|---|---|---|---|
| D1 | P-mid | `pyproject.toml:17`(`openpyxl`, src·scripts·tests 사용처 0) | 제거 → `uv lock` → 전체 테스트 | lock에서 openpyxl이 빠지고 CI 초록 | — |
| D9 | P-low | `pyproject.toml:16`(`scikit-learn`, 사용처 `model/baseline.py:7`, `model/layered.py:18`, `scripts/verify_pair.py:33`) | `research` extra로 이동. 크론 실행줄이 그 extra를 필요로 하지 않는지 먼저 확인 | 운영 venv에 sklearn 없음, 크론 무변경 | — |
| D2 | P-low | `src/scalp_it/adapters/db.py:118-131`(`load_earnings`, `_EARNINGS_COLUMNS`) | 삭제 | — | — |
| D3 | P-low | `src/scalp_it/adapters/db.py:102`(`load_daily_bars_raw`), 예외 목록 `tests/test_regular_session.py:276` | 함수와 예외 항목을 함께 삭제(정문 밖 종가 경로 하나 제거) | — | — |
| D4·D5 | P-low | `src/scalp_it/news/dedupe.py`, `news/hotness.py`, `news/store.py:73,90,105` | 테스트와 함께 삭제하거나 legacy 표시 | — | — |
| D6·D8 | P-low | `universe.py:711,897`, `dart/classify.py:77`, `intraday/features.py:150`, `adapters/kiwoom_order.py:402`, `market_regime.py:97`, `journal.py:91`, `realtime/tiger_shadow.py:75` | §3.8의 재현성 확인 뒤 삭제 | — | — |
| D7 | P-low | `pyproject.toml:39`(`scalp-dart-layers`, 테스트 없음) | 삭제 또는 스모크 테스트 | — | — |

### 2.7 문서

| ID | 우선 | 현재 위치 | 제안 | 완료 조건 | 이슈 |
|---|---|---|---|---|---|
| C-02 | P-mid | `scripts/README.md:3`("39개 파일 전부 살아있는 코드"). 색인이 가리키는 파일 18개가 없고, 크론이 부르는 `preopen_check.sh`·`collect_health.py`·`filter_counterfactual.py`·`etf_strength_81.py`·`nightly_pair_sweep.py`·`forward_verdicts.py`가 빠져 있다 | `git ls-files scripts/` 기준으로 다시 만들고 크론 호출분을 "운영" 절 맨 위로 | "README에 적힌 `scripts/*` 파일이 존재하고, 크론이 부르는 스크립트가 README에 있다"는 정적 테스트 | [#34](https://github.com/younghwan91/scalp-it/issues/34) |
| C-05 | P-low | `docs/guide.md:109`("45종목"), `:120`("v0.7.0"; 핀은 `krx-quant-core[db]==0.9.0`) | 두 줄 고치거나 운영표를 지우고 ARCHITECTURE.md로 링크 | — | — |

## 3. 아키텍처 확장 방향 (엔지니어링)

### 3.1 flush와 REST를 이벤트 루프 밖으로
수신 루프는 소켓 읽기·파싱·판정만 하고, 막힐 수 있는 일(DB insert, 키움 REST, Discord, 그림자 sink 파일 쓰기)은
각각 전용 워커(스레드+큐)로 보낸다. 루프 스레드는 큐에 넣기만 하고 결과는 다음 틱에 반영한다.
첫 단계는 P10(flush)과 A-07(REST·웹훅)이다. 이벤트 루프 안 동기 I/O를 찾는 리뷰 체크를 AGENTS.md 검증 체크리스트에 한 줄 더한다.

### 3.2 체결 통지는 폴링 대신 키움 주문체결 WS로
지금 실주문 체결 확인은 잔고조회 폴링이다(#18이 간격만 제한했다). 키움 실시간 주문체결 타입을 구독하면 체결을 push로 받는다.
불타기 체결 판정(#22의 "접수 직전 수량 + 추가수량" 비교)도 주문번호 단위 체결 통지로 단순해진다. 단, 실주문 재개 전 일이고,
타입·필드는 문서 추론만으로 넣지 않고 실서버 스모크(실주문은 사용자 승인)로 먼저 확인한다. App key 1개 = 세션 1개 제약 안에서
틱 수집과 같은 세션에 얹는 것을 전제로 설계한다.

### 3.3 시각 있는 구조화 로그
A-13의 타임스탬프 접두가 1단계다. 2단계는 `logging`으로 옮기고 경보·끊김·주문·거절 이벤트를 JSON 줄(시각·종목·사유·카운터)로
남기는 것이다. 사고 복기를 DB 틱 공백에서 거꾸로 추정하지 않게 한다(10-02·10-12 사고가 이 비용을 치렀다). A-21의 TZ 단언도 함께 둔다.

### 3.4 PR7 이후 타입 있는 설정의 다음 단계
PR7이 설정·스키마를 타입으로 묶은 뒤, 남은 문자열 플래그(런처 실행줄 → argparse → 감지기 config)를 단계별로 옮긴다.
`pair_detect_daily.sh` 플래그 값은 테스트가 고정하므로 값은 바꾸지 않고 전달 경로만 바꾼다. 범위는 PR7 머지 후 그 PR의 남은 목록에서 정한다.

### 3.5 시장 규칙은 krx-quant-core로
`entry_limit_price`(`src/scalp_it/realtime/pair_detector.py:180`)는 이미 코어의 `round_to_tick`·`shift_ticks`를 쓰지만
"n틱 위 지정가를 상한가로 자른다"는 규칙 자체는 이 레포에 있다. daytrade-it과 겹치는 규칙이므로 코어로 옮기고 핀을 올린다.
`limit_up` 캐시(P9)도 코어의 `limit_up_price` 쪽에서 해결할 수 있는지 함께 본다. 순서: 코어 PR → 릴리스 → `pyproject.toml` 핀 → `uv lock` → 전체 테스트.

### 3.6 타입 검사 허용 목록 늘려 가기
PR6이 타입 검사를 허용 목록 방식으로 넣으면, 라이브 경로(`realtime/collector.py`, `realtime/order_executor.py`,
`adapters/kiwoom_order.py`, `cli_pair_detect.py`) 순서로 목록을 넓힌다. 목록은 줄기만 하지 않게(래칫) CI에서 고정한다.

### 3.7 그림자 패리티 테스트
라이브 그림자(`realtime/tiger_shadow.py`)와 리플레이 엔진(`scripts/tiger_86/engine.py`)이 같은 입력에서 같은 신호를 내는지
고정 픽스처로 비교하는 테스트를 둔다. P4·P5 같은 성능 수정의 안전망이고, PROMOTION_CHECKLIST 8번(피처 패리티)의 근거가 된다.

### 3.8 데드 코드 제거와 사전등록 재현성
D2~D8을 지우기 전에, 그 함수가 잠긴 사전등록(`docs/research/manju/NNN-*-preregistration.md`)이나 `research/runs/*`의 재현 경로에
쓰이는지 확인한다. 쓰이면 지우지 않고 legacy로 표시한다. 확인 방법(문서 grep + 해당 run의 커밋 고정)을 PR 본문에 남긴다.

## 4. 범위 밖: 전략

이 로드맵은 새 매매 전략이나 기각된 연구의 재개를 제안하지 않는다. 현물 일중 연구는 102번 FINAL과 전진 최종 판정으로 닫혀 있고
(`docs/research/manju/99-where-we-stand.md`의 비용 벽·기각 목록), 새 아이디어는 AGENTS.md "연구 규율"대로
탐색 → 사전등록 → 잠금 → 전진 → 한 번 판정을 거친다. 엔지니어링 수정이 판정 수치를 바꾸면(예: A-05 진입가) 그 영향은 그 연구 문서에 적는다.

## 5. 소유자 결정 필요

### 5.1 불타기 추가매수 vs 보유 종목 차단 가드
- 현재: 라이브 불타기 추가매수는 `buy_limit` → `submit`(`src/scalp_it/adapters/kiwoom_order.py:465-481`) →
  `_preorder_holdings_guard`(`:369-382`) → krx-quant-core `holdings_block_reason`을 거친다. 추가매수 대상은 이미 보유 중이므로
  **매수 직전 잔고조회가 항상 차단한다**. `_maybe_pyramid`(`src/scalp_it/realtime/order_executor.py:392-470`)는 차단을 "이 단계 건너뜀"으로 처리한다.
  dry-run에서는 드러나지 않는다.
- 선택지: (a) 불타기를 끈다(`pyramid_arms` 비움) — 가드가 정본. (b) 이 실행기가 연 포지션의 종목만 추가매수에서 가드 예외로 둔다
  (예외 집합은 실행기가 관리, 계좌의 다른 보유는 계속 차단). (c) 현 상태 유지 — 불타기는 사실상 죽은 기능.
- **결정(2026-12-07): (b)**. 실행기 자기 포지션의 추가매수만, 계좌 수량 = 실행기 수량일 때 통과(환경변수·세션 시작 보유는 절대 차단) — `KiwoomOrderClient._own_add_on_reason`.
- `--confirm-real` 재개(PROMOTION_CHECKLIST) 전에 정해야 한다. 이슈: [#27](https://github.com/younghwan91/scalp-it/issues/27)

### 5.2 장중 REG 응답 짝짓기 실서버 스모크
A-04 나머지를 고치려면 키움 장중 REG 응답이 어느 배치에 대한 것인지(응답 필드·순서) 실서버에서 확인해야 한다.
장중에는 같은 App key로 손으로 붙지 않으므로(라이브 소켓이 밀려난다) 장외 시간에 별도 키나 모의서버로 하는 스모크 일정과
방식을 정해 주어야 한다. 이슈: [#28](https://github.com/younghwan91/scalp-it/issues/28)
- 스모크 완료(2026-12-08 장외): [docs/research/kiwoom-ws-reg-reply-smoke-2026-12-08.md](docs/research/kiwoom-ws-reg-reply-smoke-2026-12-08.md) — 응답은 요청 순서대로 하나씩, 없는 종목도 rc 0.
