# scalp-it — 코딩 에이전트 작업 규칙

> 이 파일이 정본이다. `CLAUDE.md`는 이 파일을 가리키는 심볼릭 링크다(Claude Code·Codex 등 모든 에이전트가 같은 본문을 읽는다).

국장 일중 틱·호가 수집, 짝꿍(만쥬) 감지기, 미시구조·RL 연구 레포다. 현물 일중 연구는 102번 FINAL과 전진 최종 판정 전부 기각
(`research/runs/*/FINAL.lock` 10건)으로 닫혀 있다. 지금 실제로 도는 것은 dry-run 감지기와 수집 크론이다. 상태는 자주 바뀌므로
수치는 여기 적지 않고 아래 문서를 본다.

## 30초 아키텍처 요약 (상세: `ARCHITECTURE.md`)
- 라이브 경로 하나: cron 08:55 → `scripts/pair_detect_daily.sh` → `scalp-pair-detect --live --live-order`(`cli_pair_detect.py`)
  → 키움 WS 수집(`realtime/collector.py`) → `PairDetector` → `RiskGuard` → `OrderExecutor`(`--confirm-real` 없으면 주문 0건)
  → DB `ticks`·`quotes` + `data/pair_*.log`. 한 프로세스가 수집과 감지를 겸한다.
- 장 전·장 후 배치: DART·분봉·테마·리포트·헬스체크·`kqc nightly`. 시각표 정본은 `deploy/crontab.simnode`.
- 시장 규칙·주문 가드·킬스위치·검증 통계는 `krx-quant-core`(핀 `pyproject.toml`), 키움 REST는 `kiwoom-client`, DART는 `krx-news-client`.
- `cli`·`cli_layers`·`cli_today`·`cli_watch`·`cli_closebet`·`score/`·`features/`·`model/`·`validate/`·`report/`·`closebet/`는
  크론이 부르지 않는 구 연구 경로다. 라이브 영향 없이 고칠 수 있지만, 지우기 전엔 테스트·스크립트 참조를 확인한다.
- 정적 감사 결과와 패치 로드맵은 `AUDIT_MASTER.md`에 있다.

## 금지 패턴 (한 줄 요약 — 근거는 아래 각 절)
- 장중(평일 08:30~18:30) 운영 체크아웃 `~/git/scalp-it`에서 브랜치 전환·pull·`uv sync` 금지. 워크트리에서 작업한다.
- 장중 키움 명령(`scalp-pair-detect`·`scalp-tick-collect`·`scalp-intraday`)을 손으로 띄우지 않는다(App key 1개 = WS 세션 1개).
- `--confirm-real` 추가, 연속손절 킬 `2` 완화, `scripts/db_guard.sh` 크론 복귀 금지.
- `src/`에서 `daily_bars`·`daily_bars_adjusted`·`supply_demand` 종가를 직접 SELECT 금지 → `scalp_it.regular_session`.
- 잠긴 사전등록 문서·`*.lock`·`OOS.json`·`RUNS.jsonl`·`TRIALS.jsonl` 손 편집 금지.
- 시장 규칙 사본을 이 레포에 두지 않는다(krx-quant-core로). `.env`·자격증명 값을 읽거나 출력하지 않는다.
- `crontab -e`로 크론을 고치지 않는다(07:50에 `deploy/crontab.simnode`로 덮인다). 크론이 추적 파일에 쓰게 하지 않는다.

## 검증 체크리스트 (푸시 전)
1. `uv run ruff check <바꾼 파일>` — 레포 전체 자동 수정은 하지 않는다.
   PR 에서는 CI 가 같은 일을 한다: `lint`(바뀐 .py 만 ruff)·`typecheck`(`[tool.mypy]` 허용 목록)·`hygiene`(바뀐 파일에 pre-commit). `lint`·`hygiene` 은 PR 에서만 돈다.
2. `uv run pytest -q` — 전체. 감지기 플래그를 바꿨다면 `tests/test_profit_giveback.py`·`tests/test_cli_pair_detect_wiring.py`가 함께 바뀌어야 한다.
3. 수집기 DB·소켓 경로를 바꿨다면 `--dsn` 없이 환경변수로 붙는 경우까지(`test_realtime_collector.py`, `test_collector_reconnect.py`).
4. main에 머지한 것은 다음 평일 07:50에 라이브가 된다. 머지 전에 CI가 초록인지 본다(`--ci-gate`가 초록 아닌 커밋을 보류한다).

## 먼저 읽을 문서 (최신순)
- `docs/TRADING_CRITERIA.md`: 날짜별 결정이 맨 위에 쌓이는 살아 있는 문서. 현재 판정 상태는 여기서 본다.
- `docs/research/manju/NEXT.md` 머리말과 `99-where-we-stand.md`: 무엇이 닫혔고 왜 닫혔는지(비용 벽 표).
- `docs/PROMOTION_CHECKLIST.md`: 실주문 재개나 라이브 규칙 변경을 논할 때. A·B 게이트 11개를 전부 통과해야 승격한다.
- `docs/PAIR_TRADING_RUNBOOK.md`: 감지기를 직접 다룰 때. `scripts/README.md`: 스크립트 색인.
- `docs/archive/README.md` "반드시 기억할 실패 다섯": 새 아이디어를 내기 전에 본다.
- `docs/process/daily-ops.html`: 평일 크론 전체를 시간대×역할로 그린 프로세스 그래프(archify). 원본은 같은 폴더의
  `daily-ops.workflow.json`이다. 크론을 바꾸면 JSON을 고쳐 `finalize`로 다시 만든다. archify 스킬은 커밋하지 않는다(18MB) —
  `npx -y skills@latest add https://archify.si --skill archify --agent claude-code --copy --yes`로 `.claude/skills/`에 설치한다
  (`skills-lock.json`이 출처를 고정). 헤드리스 검사는 AppArmor 때문에 `--no-sandbox` 래퍼를 `ARCHIFY_CHROME`으로 준다.
- 낡은 문서: `docs/STATUS.md`(2026-08-29)와 `docs/guide.md`(구 README)의 운영표·"실주문 1주" 문구는 옛 내용이다. 운영의 정본은
  `deploy/crontab.simnode`와 `scripts/pair_detect_daily.sh`다.

## 명령
```bash
uv sync --all-extras                  # uv sync는 안 준 extra를 지운다. --extra dev만 주면 numba(features)가 빠진다
uv run pytest -q                      # 약 2,200개, 1~2분. CI(.github/workflows/ci.yml)도 push·PR마다 돌리지만 푸시 전에 직접 돌린다
uv run ruff check <바꾼 파일>          # 레포 전체에는 기존 위반이 수백 건 있다. 대량 자동 수정 금지
uv run --with mypy==1.15.0 mypy        # 타입 검사. 대상은 pyproject [tool.mypy] files 허용 목록
uvx pre-commit@4.2.0 run --from-ref origin/develop --to-ref HEAD  # 바뀐 파일 위생 검사. core.hooksPath 때문에 `pre-commit install` 은 안 된다
uv run python scripts/forward_verdicts.py           # 전진 최종 판정 모아보기 (읽기 전용)
uv run --extra pg python scripts/<x>.py ...         # DB 쓰는 스크립트. DSN은 ../quant-airflow/.env의 KR_QUANT_DB
deploy/research_run.sh uv run python <학습·대규모 스크립트>  # 무거운 연구는 반드시 이 래퍼로 (라이브와 같은 호스트)
```
- `.venv`를 activate하지 않는다. `VIRTUAL_ENV`가 아직 옛 경로 `~/Documents/git/...`를 가리킨다. 항상 `uv run`을 쓴다.
- RL·밴딧 연구 스크립트(`forward_gate.py`, `tiger_86/`, `collect_health.py`)는 전용 venv `~/of80/.rlvenv/bin/python`으로
  돈다. 학습 산출물은 `~/of80/*`에 있다.
- 워크트리는 전역 규칙대로 Orca 가 `~/orca/workspaces/scalp-it/<이름>`에 만든다(`orca-cli` 스킬). 그 위치에는 조상 폴더 옆에
  `quant-airflow/.env`가 없다. 테스트는 `tests/conftest.py`가 `SCALP_ENVLOAD_OPTIONAL=1`을 켜서 그대로 돌고, `scripts/_envload.py`를
  쓰는 DB 스크립트는 `FileNotFoundError`로 멈추므로 `KR_QUANT_DB`를 환경에 올리고 같은 변수를 켠 뒤 돌린다.

## 라이브 운영: 이 PC(simnode)가 장중 라이브 호스트다 (2026-10-07부터)
- 평일 08:30~18:30에는 크론이 `~/git/scalp-it` 체크아웃으로 감지기(08:55~15:20)·수집·DART·리포트·`kqc nightly`를 돌린다.
  그 시간에는 이 체크아웃에서 브랜치 전환, pull, `uv sync`, `.venv` 변경을 하지 않는다. 작업은 워크트리에서 한다.
  전역 가드가 crontab 을 보고 이 체크아웃의 main 이외 전환·브랜치 생성을 막는다.
- 이 체크아웃은 늘 main·깨끗한 상태로 둔다. 07:50 `pull-all --ci-gate`는 fast-forward만 하고 더러운 트리는 건너뛰며,
  다른 브랜치에 있으면 그 브랜치 코드가 그날 장중에 돈다. 반대로 main에 푸시한 것은 다음 날 07:50에 그대로 라이브가 된다.
- 키움 App key 1개는 WebSocket 세션 1개다. 장중에 `scalp-pair-detect`, `scalp-tick-collect`, `scalp-intraday`처럼
  키움을 쓰는 명령을 손으로 띄우지 않는다. 같은 키로 붙으면 라이브 소켓이 밀려나고, 틱은 소급 수집이 불가능하다.
- 감지기는 2026-09-16부터 dry-run이다(실행줄에 `--confirm-real` 없음.).
  `--confirm-real`을 다시 넣는 일은 PROMOTION_CHECKLIST를 통과하고 사용자가 승인한 뒤에만 한다.
- 크론을 바꿀 때는 `deploy/crontab.simnode`를 고쳐 커밋한다. 07:50 동기화가 이 파일로 설치하므로 `crontab -e`로 고친 내용은 덮인다.
- `pair_detect_daily.sh`의 플래그는 테스트가 고정한다(`tests/conftest.py`, `test_profit_giveback.py`,
  `test_cli_pair_detect_wiring.py`). 연속손절 킬 `2`는 만쥬 지시서 §5의 값이므로 표본을 늘리려고 완화하지 않는다.
- 라이브 셸 스크립트는 경로를 `${BASH_SOURCE[0]}`에서 유도한다. `cd` 실패는 명시적으로 죽게 둔다. 2026-09-11 레포 이동 때
  `set -e` 없는 런처가 빈 자격증명으로 떠서 하루를 날렸다.
- 프로세스를 찾거나 죽일 때 `pgrep -f "[s]calp-pair-detect"`처럼 대괄호 트릭을 쓰거나 PID를 명시한다. 맨 패턴은 내 셸
  명령줄까지 잡는다. 죽이기 전에 `/proc/<pid>/cmdline`을 확인한다.
- DB: `KR_QUANT_DB`는 고정 호스트가 아니라 지금 PRIMARY를 가리킨다. 컨테이너 이름은 역할과 반대로 붙어 있으니
  `select pg_is_in_recovery()`(false = PRIMARY)로 확인한다. `scripts/db_guard.sh`는 split-brain을 만들므로 크론에 되살리지 않는다.
- 수집기(`realtime/collector.py`)의 DB·소켓 경로를 고치면 `--dsn` 없이 환경변수로 붙은 경우까지 테스트한다
  (`test_realtime_collector.py`, `test_collector_reconnect.py`). 10-12 OOM 재시작 때 이 경로만 재연결이 안 됐다(72da0fc).

## 연구 규율
- 탐색 → 사전등록(`docs/research/manju/NNN-*-preregistration.md`) → 잠금 → 전진 → 한 번 판정. 탐색 결과로 바로
  라이브 코드를 짜지 않는다. 기각된 것을 살리려고 파라미터를 바꾸지 않는다.
- **잠긴 사전등록 문서는 고치지 않는다. 새 번호로 쓴다.** `research/runs/<study>/PREREG.lock`의 sha256이 문서와 어긋나면
  krx-quant-core가 최종 평가를 `RunRefused`로 거부한다. 잠긴 문서, `*.lock`, `OOS.json`, `RUNS.jsonl`, `TRIALS.jsonl`은
  `.claude/settings.json`에서 편집을 거부하게 막아 두었다. 잠금은 `uv run kqc prereg lock <label> <doc>`로 하고, 잠근 문서는 deny 목록에 추가한다.
- 원장(`RUNS.jsonl`, `TRIALS.jsonl`)은 코드(`start_run`, `kqc nightly`, 연구 스크립트의 시행 기록기)만 쓴다. 손으로 고치지 않는다.
- 새 아이디어는 먼저 `99-where-we-stand.md`의 비용 벽과 기각 목록에 비춰 본다. 상따·낙주·호가흐름(80)·수초 보유(95)·
  급등주 일중 롱(97·102)은 이미 기각됐다. 백로그에 "신규"로 다시 올린 사고가 있었다(2026-09-06).
- 순위·필터는 **전일** 값으로 매긴다. 당일 거래대금 순위를 쓰면 look-ahead가 생겨 부호까지 뒤집혔다(97번).
- 대용 지수가 유망해 보여도 거래 가능한 실물로 다시 재기 전에는 믿지 않는다(인버스 ETF −16.6bp가 실물에서 −5.0bp, t=−1.59).
- "표본이 없다"고 말하기 전에 `minute_bars`(분봉 크론 약 1,400종목)를 `information_schema`로 확인한다.
- 보고·선택은 승률이 아니라 **손익비·기대값**으로 한다(사용자 "승률이 높은 건 중요하지 않아. 난 퀀트야"). 승률이 높은데 손익비 < 1 이면 승자를 일찍 자르는 청산부터 의심한다 — 손절을 좁혀 손익비를 만드는 것은 답이 아니다.
- 비용은 정가로. 수수료 면제·할인·리베이트처럼 관계나 기간에 묶인 조건은 비용 가정에 넣지 않는다. 정가에서 살아남는 전략만 채택한다.
- 브로커 API 동작 가설(파라미터명·체결·트리거 방식)은 문서·로그 추론만으로 실매매 코드에 넣지 않는다 — 실서버 조회 스모크(실주문은 사용자 승인)로 먼저 확인한다. 목 테스트는 파라미터명 오류를 못 잡는다.
- 실험·세대 결과마다 `quant-reviewer` 에이전트를 같이(또는 직후) 띄우고, 거래·사건 재계산은 `haiku-verifier` 10~20개를 한 메시지에서 병렬로. 리뷰의 CRITICAL/MAJOR 를 반영하기 전엔 결론을 보고하지 않는다.
- 한 실험(세대) = 한 세션이 기본. 결정·결과는 `docs/TRADING_CRITERIA.md` 맨 위와 그 번호의 연구 문서에 바로 적고 새 세션은 그 파일에서 출발한다. 컨텍스트가 60%를 넘으면 그 파일을 갱신한 뒤 새 세션을 제안한다.

## 데이터 함정
- `minute_bars`는 기업행동 뒤 재수집 구간이 키움 수정주가로 덮여 있다. 일봉과 섞을 때 전일종가는 그날 **분봉 15:30**으로
  잡는다. 연속 시계열은 `daily_bars_adjusted`를 쓰되 **2026-09-14 이후 고가·저가·종가·거래량·거래대금은 애프터마켓이
  섞여 오염**이다(아래). 실제 호가 단위는 틱만 믿는다(c03baff, 5f4a8b0, 833ddf7).
- **애프터마켓 함정(2026-09-14~)**: `daily_bars`의 고가·저가·종가·거래량·거래대금, `supply_demand.close`, 분봉 16:00~19:59에
  애프터마켓 체결이 섞였다(시가만 정상, 일봉 종가로 구한 상한가는 85%가 틀림). 전일종가(가격제한폭 기준가)·정규장 종가·정규장
  고저는 정문 `scalp_it.regular_session`(`base_prices`·`regular_closes`·`regular_session_bars`)으로만 구한다. `src/`에서
  `daily_bars`·`daily_bars_adjusted`·`supply_demand` 의 종가를 직접 SELECT하면 `tests/test_regular_session.py` 정적 규칙이
  실패한다. `daily_bars`는 원주가도 아니다(분할 소급 반영). 장 전 기준가는 전일 분봉(15:45 크론)뿐이라 그 크론이 실패하거나
  종목이 수집 대상 밖이면 기준가가 빈다 — 유니버스가 원인과 함께 `[경고] 기준가 미상` 을 찍는다.
- 수집 불량일은 캐시에서만 뺀다. 원본 행은 지우지 않는다. 사람이 적은 항목은 덮어쓰지 않는다. 읽기·쓰기는 `scripts/_bad_days.py` 하나로:
  추적 파일 `research/bad_days.json`(사람·승격) + 16:10 크론이 쓰는 `data/bad_days_auto.json`(추적 안 함). 자동 등록분은
  `~/of80/.rlvenv/bin/python scripts/collect_health.py --promote` 후 커밋한다.
- **크론은 추적 파일에 쓰지 않는다.** 운영 체크아웃이 더러우면 07:50 pull-all 이 그 레포를 건너뛰고, CI 가 초록이 아니면
  보류한다 — 둘 다 조용하다(11-13~19 GitHub Actions 결제 문제로 엿새 보류). 개장 전 점검 8) 이 이를 경고한다.

## 코드 규칙
- 시장 규칙, 주문 가드, 체결 판정, 검증 통계의 정본은 `krx-quant-core`다(`docs/guide.md` "공통 코어 의존성" 표). 여기에 사본을 두지
  않는다. daytrade-it과 겹치는 새 로직은 코어로 보낸다. 코어를 올릴 때는 `pyproject.toml` 핀을 바꾸고 `uv lock`을 한 다음
  전체 테스트를 돌린다.
- 계좌에 묶인 것(보유 종목 차단 목록 — 환경변수 `SCALP_HELD_STOCK_CODES`, 쉼표 구분 6자리 코드, 레포 밖 `~/.config/scalp-it/held.env`; 비면 클라이언트 생성 거부)과 주문 HTTP 전송(`KiwoomOrderClient`)은 이 레포에 남긴다.
- 실시간 피처는 백테스트와 **같은 함수**로 계산한다(PROMOTION_CHECKLIST 8번 피처 패리티).
- 기사 LLM(`material_llm.py` → `score/provider.py`)을 Anthropic 으로 부를 때:
  - 모델은 `claude-haiku-5-5` 만. Haiku 4.5 는 쓰지 않는다(4.5 판정은 quant-airflow DB `legacy` 스키마·daytrade-it `data/legacy/` 보관분).
  - 프롬프트 캐싱 의무 — 고정 지시문은 `cache_control` 붙은 `system` 으로, 건마다 다른 부분(기사·종목·이력)만 user 로. 지시문을 기사 뒤에 두지 않는다. 걸렸는지는 `usage.cache_read_input_tokens` 로 확인(5.5 최소 접두 512토큰).
  - Batch API 의무 — 동기 `messages.create` 루프로 판정기를 만들지 않는다. 지연이 문제면 먼저 묻는다.
  - 5.5 는 thinking 기본 켜짐 → `thinking: {type: "disabled"}`, temperature 는 보내지 않는다.
  - 참고 구현: quant-airflow `collectors/news_judge.py`(배치 원장, create 재시도 금지), swing-it `src/swing_it/news/judge.py`.

## Git
- 브랜치는 git flow 다. 작업 PR(`feat/`·`fix/`·`docs/`·`chore/`)은 `develop`으로 보내 squash 머지한다. `main`은 `release/x.y.z`(머지 커밋,
  그 뒤 `vx.y.z` 태그)와 `hotfix/`(그 뒤 `main`을 `develop`에 되머지)만 받는다. 되머지 PR 은 `main`을 머리로 쓰지 않고 `develop`에서 딴 브랜치에
  `main`을 머지해 올린다 — PR 전용 검사가 배포할 커밋에 붙어 실패하면 07:50 게이트가 막힌다. 두 브랜치 모두 ruleset("main via PR"·"develop via PR")이
  지키고 상태 검사가 strict 라 직접 푸시는 거부된다. 라이브에 반영되는 것은 `main`뿐이다(다음 평일 07:50).
- 커밋 신원은 레포 설정(`you@example.com`)을 그대로 쓴다. 세션 컨텍스트의 다른 이메일로 `git -c user.email=...`를
  쓰지 않는다. `.githooks/pre-commit`이 막는다(2026-08-29 사고). 새 클론에서는 `git config core.hooksPath .githooks`를 실행한다.
- 커밋 메시지는 영문 Conventional Commits 형식을 쓴다. 예: `fix(realtime): ...`, `research(106): ...`, `docs(readme): ...`, `chore(cron): ...`
- 데이터(`data/`, csv, parquet, jsonl)는 커밋하지 않는다. 예외는 `research/runs/*/RUNS.jsonl`과 연구 원장이다.
