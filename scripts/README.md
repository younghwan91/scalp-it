# scripts/ 색인

이 폴더의 파일은 사전등록 문서의 "산출물"이거나 지금 크론이 부르는 운영 스크립트라 **지우지 않는다**(재현성이 이
레포 방법론의 핵심이다). 길을 잃지 않으려고 색인만 여기 둔다. 원 출처는 각 파일의 docstring·머리 주석이다.
경로는 `scripts/` 기준이다.

색인은 `tests/test_scripts_readme.py`가 지킨다. 여기 적은 파일이 모두 있어야 하고, 크론(`deploy/crontab.simnode`)과
`research/nightly.toml`이 부르는 스크립트, 그리고 git이 추적하는 파이썬·셸 스크립트가 모두 여기 있어야 한다. 스크립트를 더하거나
지우면 이 색인도 같이 고친다.

## 운영(크론·런처)

평일 크론의 정본은 `deploy/crontab.simnode`다. 시각순으로 적는다.

| 파일 | 역할 | 크론 |
|---|---|---|
| `preopen_check.sh` | 개장 전 점검 — 08:55 런처가 필요로 하는 전제(경로·자격증명·의존성·크론)를 읽기만 해서 시끄럽게 확인 | 평일 08:45 |
| `pair_detect_daily.sh` | 장중 짝꿍 감지기 실행(소켓 수집 겸함). 2026-09-16부터 dry-run(`--confirm-real` 없음) | 평일 08:55 (15:40 pkill) |
| `pair_daily_summary.py` | 짝꿍 dry-run 일일 성과 집계 — `pair_positions.log`를 체결 가정(fill_basis)별로 요약 | 평일 15:25 |
| `pair_journal.py` | 만쥬식 매매일지 — 그날 로그를 사람이 복기할 글로(문서 44 §10-2) | 평일 15:26 |
| `filter_counterfactual.py` | 필터배제 신호 반사실 — 라이브가 세 관문에서 배제한 신호를 틱으로 되돌려 "안 산 게 맞았나"를 본다 | 평일 15:27 |
| `tick_sanity.py` | 틱 스캘핑 1차 sanity(28번) — 하루치 트리거군 vs 비트리거군 forward 수익 | 평일 16:00 |
| `news_judge_shadow.py` | 뉴스 판단 반응 매매 그림자 수집·판정(55번). 실주문 없음 | 평일 16:05 |
| `collect_health.py` | 수집 건강 점검 — 하루 커버리지를 재고 불량일을 자동 목록에 올린다(전용 venv) | 평일 16:10 |
| `etf_strength_81.py` | 81번 매도세 면제 ETF 체결강도 가속 진입·꺾임 청산 — 매일 리포트 갱신 | 평일 16:20 |
| `tiger_86/prevq.py` | 86번 실시간 호랑이 그림자용 전일 문턱(dstr30 99% 분위)을 계산해 감지기에 넘긴다(전용 venv) | 평일 17:00 |
| `nightly_pair_sweep.py` | nightly job `pair-sweep-yesterday` — 최근 거래일 틱으로 짝꿍 파라미터 스윕 | 평일 17:45 (`kqc nightly`, `research/nightly.toml`) |

크론에 없지만 운영에 딸린 것:

| 파일 | 역할 |
|---|---|
| `forward_gate.py` | 83·84·85 등 전진 판정 공통 — 매일 건수만, 조건이 차면 최종 평가 한 번(OOS 잠금). 2026-10-08 크론에서 뺐다(남은 전진 없음). 재학습하면 되살린다 |
| `forward_verdicts.py` | 전진 최종 판정 모아보기 — `research/runs/*/FINAL.lock`이 있는 연구의 판정을 표로(읽기 전용, 손으로) |
| `promotion_check.py` | 실매매 승격 자동 점검 — `docs/PROMOTION_CHECKLIST.md` 11개 항목을 기계가 확인 |
| `db_guard.sh` | 장중 DB 컨테이너 헬스가드. **크론에 넣지 않는다** — 옛 PRIMARY를 되살려 split-brain을 만든다 |

## 헬퍼

| 파일 | 역할 |
|---|---|
| `_envload.py` | `../quant-airflow/.env`에서 환경변수 로드(import 시 실행) |
| `_bad_days.py` | 불량 거래일 목록의 유일한 정문 — 읽기·자동 등록·승격(`research/bad_days.json` + 크론 자동분) |

## 연구 — 최상위 스크립트 (문서 번호순)

문서는 `docs/research/manju/NN-*.md`다. 판정 상태는 `docs/TRADING_CRITERIA.md`와 `99-where-we-stand.md`에서 본다.

| 파일 | 문서 | 내용 |
|---|---|---|
| `limitup_timing.py` | 06 | 상한가 도달 시각 진단 — 종가베팅이 고른 상한가 마감 종목을 분봉으로(진단, 채택 아님) |
| `pair_events.py` | 12 | 짝꿍매매 이벤트 규모 측정(수익률 계산 없음) |
| `verify_pair.py` | 12 | 짝꿍매매 검증 — 사전등록 그대로 실행 |
| `tick_sanity_confirm.py` | 28 | 틱 스캘핑 확정 판정 — 여러 거래일 풀링(`tick_sanity.py`의 확정판) |
| `quote_sanity.py` | 28 부속 | 매수비율을 호가 잔량 임밸런스(선행)로 바꾼 트리거 재정의 |
| `trail_stop_sanity.py` | 28 부속 | 고정 지평 종가 청산 대신 트레일링 스탑으로 라벨 재정의 |
| `manju_optimize.py` | 42 선결조건 | 만쥬 전략 최적화 — 분봉 1년, 진짜 홀드아웃 |
| `manju_events.py` | — | 짝꿍 이벤트 수집 — 테마별 후속주까지(만쥬 §2·§3) |
| `manju_week_review.py` | — | 주간 복기 — 만쥬 규칙대로 했으면 얼마 벌었나(돈 기준) |
| `pair_sweep.py` | — | 짝꿍 감지기 파라미터 스윕 — 틱을 한 번만 로드하고 조합마다 감지기·가드만 새로 |
| `accel_sanity.py` | 56 | 체결 가속도 필터 문턱 sanity(대장 자신의 forward, 틱) |
| `accel_sanity_minute.py` | 57 | 체결 가속도 필터 — 분봉 일반화·국면별 재검증 |
| `runway_sanity.py` | 58 | 상단 런웨이(라운드피겨·전고점) 필터 sanity |
| `sangtta_sameday_sanity.py` | 59 | 상따 당일청산형 — 06번 5차 이벤트 그대로, 청산만 변경 |
| `supply_turnaround_sanity.py` | 61 | 수급 턴어라운드(외인+기관 재흡수) 측정 |
| `sector_leader_sanity.py` | 62 | 섹터 대장 선정 — 지배 섹터 등락률 1위 10거래일 보유 |
| `leader_relstrength_sanity.py` | 63 | 대장 vs 2등주 상대강도(지수 급락일 돌파 종목) |
| `shortsqueeze_sanity.py` | 64 | 숏스퀴즈 셋업 — 52주 신고가 + 외인·기관 3일 순매수 |
| `round_exhaustion_sanity.py` | 70 | 라운드피겨 변곡(매도 소진) — 호가 기반 신호, 대장 forward |
| `round_exhaustion_follower_sanity.py` | 71 | 라운드피겨 매도소진 — 후속주(2등주) forward |
| `pair_live_rules_sanity.py` | 72 | 짝꿍매매 현재 라이브 규칙 근사 백테스트 |
| `news_risk_gate_sanity.py` | 73 | 뉴스·공시 리스크 게이트 — DART 악재 공시 거래 제외 |
| `tick_replay_optimize.py` | 75 | 짝꿍 라이브 규칙 — 저장 틱·호가 리플레이 최적화 |
| `algo_flow_reversal.py` | 76 | 만쥬 원형 복원 + 알고리즘 체결 패턴(1초 몰아치기·비슷한 수량 반복) |
| `material_leader_sanity.py` | 77 | 만쥬 재료 확인 — 대장에 신선한 호재가 있을 때 짝꿍이 나은가 |
| `volume_spike_scalp.py` | 78 | 타 트레이더 B 거래량 급등 하루종일 스캘핑 |
| `entry_timing_79.py` | 79 | 만쥬 진입 시점 — 상한가 3호가 근접 vs 잠김 확인 후 |

## 연구 — 번호별 폴더

| 파일 | 내용 |
|---|---|
| **80 호가흐름 스캘핑 탐색 (기각)** | |
| `orderflow_80/of_build.py` | 호가·체결 흐름 특징 × 시장가 진입 N초 뒤 매수1호가 청산 순수익, 날짜별 캐시 |
| `orderflow_80/of_explore.py` | (docstring 없음) 80번 캐시의 IS 기준선·특징 십분위·조합별 순수익 표 출력 |
| `orderflow_80/of_long.py` | (docstring 없음) 80번 캐시를 날짜 구간으로 집계해 평균·중앙값·양수일 표 출력 |
| `orderflow_80/of_sim.py` | 신호 × 진입(시장가/지정가) × 청산(익절·손절·매수벽붕괴·시간) 경로 시뮬레이션 |
| `orderflow_80/of_report.py` | (docstring 없음) `orderflow_80/of_sim.py` 결과 pkl의 셀별 일평균 순위표와 csv |
| `orderflow_80/of_scratch.py` | 80-2 집중 종목 스크래치 스캘핑 — S초 안에 안 오르면 즉시 매도, 오르면 +k호가 익절 |
| `orderflow_80/of_scratch_report.py` | (docstring 없음) `orderflow_80/of_scratch.py` 결과 csv의 셀별 순위·신호 평균·총수익 분해 |
| `orderflow_80/of_strength.py` | 80-3 체결강도 가속 × 1틱 스프레드 대형주(IS만) |
| **82 호가 시뮬레이터 RL** | |
| `rl_82/common.py` | 시뮬레이터 체결로 거래 목록 만들기 · 무작위 대조 · 게이트 |
| `rl_82/dataset.py` | 80번 캐시를 에피소드 배열로 |
| `rl_82/lgbm.py` | 모델 A — LightGBM 지도학습 상한 |
| `rl_82/dqn.py` | 모델 B — Double DQN(CPU) |
| `rl_82/evaluate.py` | 최종 OOS 평가 — A·B 각각 한 번 |
| **83 기관형 체결 전환점** | |
| `flow_83/features.py` | 특징·라벨 — 틱 단위 기관형 체결 + 가속 + 전환점 위치 |
| `flow_83/train.py` | 블록 교차검증으로 구조·문턱 선택, 17일 전체 재학습 |
| **84 피처 최적화** | |
| `flow_84/library.py` | 후보 피처 라이브러리 — 83번 피처 + 창 확장 + 호가 미시 + 재료 |
| `flow_84/select.py` | 선별·전진 선택·최종 재선택 |
| **85·87·92·93·94·96 RL** | |
| `rl_85/dqn.py` | 85번 RL 파도타기 — 평가손익 보상 · 하드 손절 · 84번 피처 |
| `rl_87/fills.py` | 87번 결정 행마다 대기열 지정가 체결 초 미리 계산(86번 §3 모형) |
| `rl_87/dqn.py` | 87번 RL 지정가 파도타기 — 85번 환경에 대기열 지정가 진입 |
| `rl_92/dqn.py` | 92번 RL 빠른 청산 — 호랑이 신호에서만 시장가 진입, 보유 10초 상한 |
| `rl_93/dqn.py` | 93번 RL 전권 — 진입 시점·방식·청산·보유시간을 전부 RL이 정한다 |
| `rl_93/features.json` | 93번 피처 목록 |
| `rl_94/build.py` | 94번 캐시 — 83·84번 가공 그대로, 결정 행 필터만 풀고 지정가 체결 초도 계산 |
| `rl_94/dqn.py` | 94번 RL 전권 2단계 — 종목·가격·시간 필터를 뺀 캐시로 |
| `rl_96/dqn.py` | 96번 분 단위 지정가 RL |
| **86 호랑이 규칙** | |
| `tiger_86/engine.py` | 호랑이 규칙 · 대기열 지정가 진입 엔진(17일 기술, 판정 아님) |
| `tiger_86/prevq.py` | 실시간 그림자용 전일 문턱(위 운영 절, 평일 17:00) |
| **88·89·91 밴딧** | |
| `bandit_88/rewards.py` | 88번 팔 보상 사전계산 — 시장가 F2 vs 대기열 지정가 + 86번 청산 |
| `bandit_88/bandit.py` | 88번 얕은 뉴럴-리니어 톰슨 밴딧 — 선행 평가 |
| `bandit_89/bandit.py` | 89번 지정가 전용 2단 뉴럴 밴딧 — 체결 확률 × 체결 시 수익 |
| `bandit_91/bandit.py` | 91번 — 89번 2단 지정가 밴딧을 지정가용 30피처로 |
| `bandit_91/features.json` | 91번 30피처 목록 |
| **95 비용 천장** | |
| `ceiling_95/ceiling.py` | 95번 천장 — 완벽한 예지력(오라클)이 비용을 넘는지(산술 검사) |
| `ceiling_95/etf_ceiling.py` | 95b ETF 천장 — 증권거래세가 없는 종목에서 같은 상한 |
| `ceiling_95/spread_edge.py` | 95e 스프레드 우위 — 양쪽 다 지정가로 돌면 비용을 넘는 자리가 얼마나 있나 |
| `ceiling_95/exit_rules.py` | 95f 청산 규칙 격자 — RL이 넘어야 할 하한선 |
| `ceiling_95/null_export.py` | 95g 매치드 널 입력 내보내기 — 딥 매수 우위인지 변동성 국면인지 |
| `ceiling_95/vol_matched.py` | 95h 변동성 매칭 대조 |
| `ceiling_95/predictability.py` | 96번 예측가능성 탐침 — 분 단위 지정가 결과가 사전에 예측 가능한가 |
| **96 분 단위 피처** | |
| `minute_96/features.py` | 96번 분 단위 피처(83번 일별 캐시의 초 격자만 사용) |
| **97 급등주 다일 보유** | |
| `multiday_97/screen.py` | 97번 급등주 다일 보유 스크린(기술, 판정 아님) |
| **98 체크포인트 선택 편향** | |
| `selection_98/selection_bias.py` | 체크포인트 선택 규칙이 얼마나 낙관적인지 |
| `selection_98/replay_val.py` | 저장된 체크포인트를 검증 구간에서 다시 돌려 거래 단위 결과를 꺼낸다 |
| `selection_98/deep.py` | 거래 단위 자료로 선택 규칙의 낙관 분해 |
| **100·102 분봉 대규모 탐색** | |
| `minute_100/build.py` | 100번 분봉 대규모 탐색 — 표본을 20배로, 날짜별 캐시 |
| `minute_100/study.py` | 102번 학습·매치드 널·판정(`--phase final`은 한 번만, FINAL 잠금) |
| **105 개장 동시호가** | |
| `explore_105/labels.py` | 라벨·전일 피처·유니버스의 순수 함수(DB 없음, 테스트 대상) |
| `explore_105/run.py` | 개장 동시호가 → 첫 1·5·15분 탐색 — DB 읽기 · 6셀 통계 |
| **106 VI 재개 직후** | |
| `explore_106/vi_reconstruct.py` | 틱·호가에서 VI 발동·해제 복원 |
| `explore_106/labels.py` | 95번 라벨에 사전확정 청산 두 개를 더한다 |
| `explore_106/run.py` | VI 재개 직후 10·60·300초에 우위가 있는가(simnode 전용) |
| **107 마감 30분·단일가** | |
| `explore_107/common.py` | 순수 함수(DB 없음, 테스트 대상) |
| `explore_107/build.py` | 날짜별 캐시(simnode 전용) |
| `explore_107/study.py` | 시간대 분해(보고) + 사전 지정 6셀(판정) |
| `explore_107/extra.py` | 판정과 무관한 보고용 분해 |
| **108 일중 시간대 분해** | |
| `minute_108/tod.py` | 일중 수익의 시간대 분해(기술, 판정 아님) |
| **패리티(승격 체크리스트 8~10번)** | |
| `parity/feature_parity.py` | 실시간 스트림 피처와 배치 피처가 같은 값인지 실데이터로 대조 |
| `parity/export_policy.py` | 학습된 RL 정책을 실시간 그림자가 읽는 형식으로 내보낸다 |
| `parity/decision_parity.py` | 실시간 RL 추론 그림자와 백테스트 재현의 판단 대조 |
| `parity/policy_explain.py` | 학습된 RL 정책이 무엇을 보고 사고 파는지 숫자로 설명 |

## 실행 환경

- DB를 읽는 스크립트는 `uv run --extra pg python scripts/<파일>`로 돈다. 무거운 연구는 `deploy/research_run.sh`로 감싼다.
- 실행 인터프리터의 정본은 각 파일 docstring의 사용 예다. RL·밴딧·flow·ceiling 계열과 `collect_health.py`·`forward_gate.py`·`promotion_check.py`는 전용 venv
  `~/of80/.rlvenv/bin/python`으로 돈다. 학습 산출물은 `~/of80/*`에 있다.
