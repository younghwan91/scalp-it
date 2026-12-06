# AUDIT_MASTER — scalp-it 정적 코드 감사

- 기준 커밋: `bc9cb0e` (main, 2026-12-06)
- 방법: **읽기 전용 정적 분석**. 테스트·린터·인터프리터는 돌리지 않았다(같은 호스트에서 다른 작업이 돌고 있어 실행을 금지한 조건).
  모든 항목은 실제로 읽은 코드에 근거하고 `path:line`과 수정 전/후 diff를 단다. 줄 번호는 위 커밋 기준이다.
- 역할 분담: 버그·보안(A-xx), 성능·데드 코드(P-xx·D-xx), 문서·설정 드리프트(C-xx). 상위 항목(A-01·A-02·A-05, P1)은 오케스트레이터가 코드를 다시 읽어 확인했다.
- 이 문서는 **제안**이다. 프로덕션 코드는 고치지 않았다. 라이브 경로(`scalp-pair-detect`, 수집기)를 고치는 PR은 `AGENTS.md`의 검증 체크리스트를 따른다.

## 처리 현황 (2026-12-07)

남은 항목의 현재 위치(`2d7e5c2` 기준 `path:line`)·우선순위·완료 조건·이슈 링크는 [`ROADMAP.md`](ROADMAP.md)가 정본이다. 이 문서의 본문은 감사 당시 그대로 둔다.

| PR | 처리한 ID |
|---|---|
| #12 | C-06 |
| #13 | 정적 테스트 묶음 |
| #14 | A-06, P2 (flush를 루프 밖으로 빼는 P10은 남음) |
| #15 | A-05 |
| #16 | A-01, A-02 |
| #17 | A-12, C-01, C-03 |
| #18 | P3, A-07 일부(Discord 응답 닫기. REST는 아직 루프 안) |
| #19 | P1, A-10, A-09 일부(poison 행 bisect 없음) |
| #20 | A-03, A-14(=P17), A-15, A-04 일부(거절 로그·집계만. 구독 목록 되돌리기는 실서버 스모크 뒤) |
| #22 | 새 발견: 라이브 불타기 체결 판정. 불타기와 보유 종목 가드의 충돌은 소유자 결정 대기(ROADMAP §5.1) |

## 요약

| 심각도 | 건수 | 대표 |
|---|---|---|
| Critical | 0 | — |
| High | 8 | A-01~A-06, P1, P3 (P2는 A-06과 같은 문제로 묶음) |
| Medium | 19 | A-07~A-13, P4~P8·P10·P11·P13·P14, D1, C-01·C-02 |
| Low | 25 | A-14~A-21, P9·P12·P15·P16·P18, D2~D9, C-03~C-06 (P17은 A-14와 같은 문제로 묶음) |

Critical이 0인 이유: 감지기가 dry-run이라 주문 경로 결함이 돈을 잃게 하지는 않는다. 대신 **틱은 소급 수집이 불가능**하므로,
수집 프로세스를 죽이거나 이벤트 루프를 멈추는 결함(A-01·A-02·A-06·P1)을 High로 올렸다.

### 핵심 발견 Top 5

1. **A-05 진입 지정가가 호가 단위·상한가를 무시한다** — `src/scalp_it/realtime/pair_detector.py:1343`. `cur + 2*tick_size(cur)`라
   1,999원 → 2,001원(2,000원 이상은 5원 단위)이 되고, 상한가−1틱에서는 상한가+1틱이 된다. dry-run 가상 체결이 불가능한 가격으로 기록되고,
   실주문을 재개하면 방아쇠가 가장 잘 서는 자리에서 주문이 거부된다. PROMOTION_CHECKLIST 전에 고쳐야 한다.
2. **A-01·A-02 선택 기능 실패가 수집 전체를 죽인다** — `src/scalp_it/cli_pair_detect.py:1502`(보조 키 토큰), `:1337`(`KiwoomError`만 잡음).
   보조 키 만료나 키움 REST 502 하나로 15:20까지 재시작 루프가 같은 자리에서 죽고, 그날 틱은 영구 손실이다.
3. **A-06/P2·P10 DB 호출이 타임아웃 없이 이벤트 루프 안에서 동기로 돈다** — `src/scalp_it/adapters/db.py:42`, `realtime/collector.py:784`.
   PRIMARY가 응답 없이 사라지면 루프가 분 단위로 멈추고 PING을 못 받아 세션이 끊긴다.
4. **P1·A-09·A-10 스풀이 장애 중에 가장 비싸고, 크래시에 약하다** — `src/scalp_it/realtime/collector.py:820-835`. DB 순단 동안 1.5초마다 버퍼
   전체를 다시 직렬화(누적 O(T²))하고, 쓰기가 원자적이지 않아 OOM-kill 한 번에 스풀 파일 전체를 버린다.
5. **A-03·A-04 WS 정상 close·장중 REG 거절이 조용히 지나간다** — `src/scalp_it/realtime/collector.py:591-607, 659-668, 747`. 같은 키 충돌 시
   백오프·로그 없는 재접속 루프, 거절된 구독을 "구독 중"으로 믿어 커버리지 집계와 청산 판정이 어긋난다.

### 보안 요약
- 추적 중인 시크릿은 없다(`src/ scripts/ deploy/ tests/`에서 키·웹훅·DSN 비밀번호 패턴 0건). 로그에 토큰·계좌번호가 찍히지 않는다.
- `.gitignore`가 `*.env`(예: `held.env`), `*.pem`, `credentials*.json`을 잡지 못한다(A-19). 공개 레포이므로 보강을 권한다.
- `.env` 로더 `export $(grep … | xargs)`(A-12)는 따옴표·공백이 든 값에서 깨지고, 파일이 없으면 환경 전체를 덤프한다.

---

## 1. 치명적 버그 및 엣지 케이스

> 전제: 감지기 프로세스가 틱 수집기를 겸한다. 틱은 다시 받을 수 없으므로 "루프가 멈춘다"·"기동이 죽는다"는 곧 되돌릴 수 없는 데이터 손실이다.

### A-01 · High · 신뢰도 high — 보조 앱키(KEY_2)의 토큰 발급이 실패하면 주 수집까지 같이 죽는다
- **위치**: `src/scalp_it/cli_pair_detect.py:1501-1502`, `src/scalp_it/adapters/kiwoom.py:273-288`
```python
token = KiwoomClient(appkey, secret).token
token2 = KiwoomClient(key2, secret2).token if dual_key else None
```
  `issue_token()`은 상태 코드를 보지 않고 바로 `response.json()`을 부른다(`kiwoom.py:284`). 그래서 실패하면 `KiwoomError`(return_code≠0), `httpx.HTTPError`(네트워크), `json.JSONDecodeError`(502 HTML) 중 하나가 난다. `run_live`도 `_main`(`cli_pair_detect.py:2300-2313`)도 이 예외를 잡지 않는다.
- **실패 시나리오**: 보조 키가 만료·폐기됐거나 그 키만 레이트리밋에 걸린 날, 08:55에 프로세스가 traceback으로 죽는다. `pair_detect_daily.sh`가 5초마다 다시 띄우지만 매번 같은 곳에서 죽는다. 결국 **주 키로 할 수 있던 수집과 감지까지 15:20까지 0**이 된다. 정원을 늘리려고 붙인 선택 기능이 하루를 통째로 날리는 단일 장애점이 된 셈이다. 주 키의 일시적 502도 같은 경로로 재시작 루프를 탄다(이 경우는 루프가 흡수한다).
- **diff**:
```diff
-    token = KiwoomClient(appkey, secret).token
-    token2 = KiwoomClient(key2, secret2).token if dual_key else None
+    token = KiwoomClient(appkey, secret).token          # 주 키 실패는 재시작 루프가 흡수
+    token2 = None
+    if dual_key:
+        try:
+            token2 = KiwoomClient(key2, secret2).token
+        except Exception as exc:  # noqa: BLE001 — 보조 키 실패로 주 수집을 죽이지 않는다
+            print(f"[경보] 보조 앱키 토큰 실패 → 단일 키로 진행: {exc}", file=sys.stderr, flush=True)
+            dual_key = False
```
  그리고 `kiwoom.py:issue_token`에 `if response.status_code >= 400: raise KiwoomError(...)`를 추가해 예외 종류를 하나로 맞춘다.

### A-02 · High · 신뢰도 high — 주문 실행기 기동이 `KiwoomError`만 잡아서, REST 장애가 수집기 기동 실패로 번진다
- **위치**: `src/scalp_it/cli_pair_detect.py:1335-1340`, `src/scalp_it/adapters/kiwoom_order.py:307-321`
```python
    try:
        client.account_number()
        held = client.refresh_blocklist_from_account()
    except KiwoomError as exc:
```
  `_read()`에서는 `httpx.HTTPError`(timeout 30초, 연결 실패)와 `ValueError`(`resp.json()` 실패)도 그대로 올라온다. 토큰 발급(`self.token` → `issue_token`)도 마찬가지다. 같은 파일 `_preorder_holdings_guard`(`kiwoom_order.py:379`)는 이 네 가지를 모두 잡는데, 여기만 빠졌다.
- **실패 시나리오**: 키움 REST 계좌 API만 502나 타임아웃이 나고 WebSocket은 멀쩡한 날이 있다. 이 docstring의 의도는 "fail-closed = 실행기만 끈다"인데 실제로는 `_main`이 죽고, 재시작할 때마다 다시 죽는다. 장애가 이어지는 동안 **틱 수집이 0**이다.
- **diff**:
```diff
-    except KiwoomError as exc:
+    except (KiwoomError, httpx.HTTPError, ValueError, KeyError) as exc:
```
  `KiwoomOrderClient(...)` 생성(1325행)과 `api_credentials` 블록도 같은 집합으로 감싼다.

### A-03 · High · 신뢰도 high — 서버가 정상 종료하면 백오프·로그 없이 바로 재접속하는 tight loop에 빠진다
- **위치**: `src/scalp_it/realtime/collector.py:591-607`, `731-735`, `747-748`
```python
            try:
                async with ws:
                    await self._login_and_reg(ws, grp_no, codes)
                    backoff = 1.0
                    self._live_ws[grp_no] = (ws, codes)
                    await self._listen(ws)
            except asyncio.CancelledError:
```
  websockets의 `async for raw in ws`는 정상 close(ConnectionClosedOK, 1000/1001)를 만나면 **예외 없이 끝난다**. 그러면 `_listen`이 정상 반환하고, except 블록을 건너뛰어 `while` 맨 위로 돌아가 곧장 `_connect()`를 부른다. 이때 `reconnects`도 늘지 않고, 로그도 없고, sleep도 없다. 게다가 `_handle_raw`는 `trnm != "REAL"`인 프레임(키움 `SYSTEM` R10001 "동일 App key 접속, 기존 세션 종료")을 조용히 버린다.
- **실패 시나리오**: 누군가 같은 키로 접속해 세션이 밀려난다(CLAUDE.md가 금지한 손으로 띄운 `scalp-tick-collect`). 키움이 SYSTEM 메시지를 보낸 뒤 정상 close하면, 두 프로세스가 백오프 없이 서로를 계속 밀어낸다. 그 결과 LOGIN 폭주로 `105110 LOGIN 요청 건수 초과`가 나는데, 로그에는 원인이 한 줄도 남지 않는다.
- **diff**:
```diff
                     await self._listen(ws)
+                # 정상 close 도 끊김이다 — 기록하고 백오프한다.
+                if not self._stop.is_set():
+                    raise ConnectionError(f"서버가 연결을 닫음(code={getattr(ws, 'close_code', None)})")
             except asyncio.CancelledError:
                 raise
```
```diff
-        if trnm != "REAL":
-            return
+        if trnm != "REAL":
+            if trnm == "SYSTEM" or (isinstance(msg, dict) and str(msg.get("return_code", "0")) != "0"):
+                self._log(f"[비REAL] {str(msg)[:300]}")
+            return
```
  끊길 때마다 `self._live_ws.pop(grp_no, None)`도 해 준다(A-15 참고).

### A-04 · High · 신뢰도 high(코드) / medium(키움 동작) — 장중 REG·REMOVE에 대한 응답(return_code)을 아무도 확인하지 않는다
- **위치**: `src/scalp_it/realtime/collector.py:659-668`, `684-693`, `747-748`
```python
            await ws.send(json.dumps(
                build_reg_message(ok, self._types, grp_no, refresh="1")))
        ...
        have.extend(ok)
        self.added_codes.extend(ok)
```
  `send`만 성공하면 "구독 추가 성공"으로 치고 `have`에 넣는다. 키움의 REG 응답(`trnm: "REG"`, `return_code`)은 `_listen`→`_handle_raw`로 가는데, `trnm != "REAL"`이라 버려진다. 장 시작 때의 REG는 `_recv_reply`로 확인하는데 장중 REG만 이 확인이 없다.
- **실패 시나리오**: 장중 추가가 한도 초과, 잘못된 코드, 서버 거절 등으로 실패해도 대장 스캔이나 돌발재료는 그 종목을 "구독 중"으로 본다. 틱이 오지 않으니 신호도 안 나는데 거절 기록(`rejected_codes`)에도 잡히지 않는다. 그래서 "자리가 없어 못 봤다"는 커버리지 집계가 거짓 음성이 된다. 열린 포지션 종목을 구독했다고 믿고 있었는데 실제로는 구독이 안 된 경우에는 **청산 판정이 멈춘다**.
- **diff**(최소 수정은 로그. 정석은 grp별 대기 future로 응답을 확인하는 것):
```diff
     def _handle_raw(self, ws, raw: Any) -> None:
 ...
+        if trnm in ("REG", "REMOVE"):
+            rc = str(msg.get("return_code", ""))
+            if rc not in ("0", ""):
+                self._log(f"[경보] 장중 {trnm} 거절 rc={rc} {msg.get('return_msg')}")
+                self._reg_failures += 1   # add_codes 가 낙관적으로 넣은 have 를 되돌리는 근거
+            return
```

### A-05 · High · 신뢰도 high — 진입 지정가가 호가 단위에 맞춰지지 않고 상한가로도 잘리지 않는다
- **위치**: `src/scalp_it/realtime/pair_detector.py:1341-1343`, `src/scalp_it/realtime/order_executor.py:194-197`
```python
        entry = bid1
        if cfg.entry_ticks_up > 0:
            entry = cur + cfg.entry_ticks_up * tick_size(cur)
```
```python
        entry = round(alert.entry)
```
  `tick_size(cur)`는 **현재가가 속한 구간**의 틱이다. 크론은 `--entry-ticks-up 2 --limitup-near-ticks 3`이다. 레포 안에 snap 함수나 상한가 cap은 없다(`grep min(entry|round_to_tick|snap` 결과 0건).
- **실패 시나리오**: ① 현재가 1,999원(틱 1) → 진입가 2,001원. 2,000원 이상 구간은 틱이 5원이라 **호가 단위 위반으로 주문이 거부된다**. 4,999원, 19,990원, 49,950원 같은 구간 경계에서도 똑같다. ② 방아쇠가 "상한가 3호가 이내"라서, 현재가가 상한가−1틱이면 진입가는 상한가+1틱이 된다. **가격제한폭을 넘는 주문이라 거부된다.** 방아쇠가 가장 자주 서는 지점이 바로 여기다. dry-run에서는 가드가 이 불가능한 가격으로 가상 체결을 기록해 회계가 실제와 어긋난다. `--confirm-real`을 다시 켜는 날에는 신호가 나도 주문 0건이 된다.
- **diff**(정본 규칙은 krx-quant-core로 옮겨야 한다. 여기서는 호출만):
```diff
-        entry = bid1
-        if cfg.entry_ticks_up > 0:
-            entry = cur + cfg.entry_ticks_up * tick_size(cur)
+        entry = bid1
+        if cfg.entry_ticks_up > 0:
+            entry = cur
+            for _ in range(cfg.entry_ticks_up):          # 구간 경계를 넘을 때마다 새 틱으로
+                entry += tick_size(entry)
+            limit = self._limit_up(fol)                  # 기준가 미상이면 None
+            if limit is not None:
+                entry = min(entry, limit)
```
  (`tick_size(entry)`에서 entry가 정확히 경계값이면 위 구간 틱을 쓰는지 코어 정의를 확인해야 한다. 코어에 `snap_up(price)`를 두고 그것을 쓰는 편이 낫다.)

### A-06 · High · 신뢰도 medium — DB 접속·쿼리에 타임아웃이 없고, 그 호출이 asyncio 이벤트 루프 안에서 동기로 돈다
- **위치**: `src/scalp_it/adapters/db.py:41-42`, `src/scalp_it/realtime/collector.py:781-784`, `795-807`, `891-893`
```python
        return psycopg2.connect(target)
```
```python
    async def _flush_loop(self) -> None:
        while not self._stop.is_set():
            await self._sleep_or_stop(self._flush_interval)
            self._flush()
```
  `connect_timeout`, `keepalives*`, `statement_timeout`이 모두 없다. 대조로 `scripts/preopen_check.sh:145,217`은 `connect_timeout=5`를 준다. `_flush`(insert와 commit)와 `_reconnect_db`(connect)는 이벤트 루프 스레드를 블록한다. (DSN 문자열 안에 `connect_timeout`이 들어 있는지는 시크릿이라 확인하지 못했다. 그래서 신뢰도를 medium으로 둔다.)
- **실패 시나리오**: CLAUDE.md에 적힌 대로 PRIMARY는 바뀔 수 있다. 호스트가 사라져 TCP가 블랙홀이 되면 connect가 SYN 재시도(약 2분 이상) 동안 막히고, 반쯤 열린 소켓 위의 insert는 TCP 재전송 타임아웃(수~15분) 동안 막힌다. 그동안 WebSocket 프레임을 하나도 읽지 못하고 키움 PING에도 답하지 못해 세션이 끊긴다. 그 구간의 틱은 영구 손실이다. 10-12 OOM 재시작은 RST를 바로 받아서 이 경로를 피했다.
- **diff**:
```diff
-        return psycopg2.connect(target)
+        return psycopg2.connect(
+            target, connect_timeout=5,
+            keepalives=1, keepalives_idle=10, keepalives_interval=5, keepalives_count=3,
+            options="-c statement_timeout=15000",
+        )
```
```diff
     async def _flush_loop(self) -> None:
         while not self._stop.is_set():
             await self._sleep_or_stop(self._flush_interval)
-            self._flush()
+            await asyncio.to_thread(self._flush)   # 버퍼 스왑은 루프 쪽에서 원자적으로 — 아래 주석
```
  (`to_thread`로 옮기려면 `_handle_raw`의 `extend`와 `_try`의 `list(buf)`/`clear()` 사이 경쟁을 없애야 한다. 루프 쪽에서 `batch, self._tick_buf = self._tick_buf, []`처럼 스왑한 뒤 스레드로 넘기고, 실패하면 앞에 다시 붙인다.)

### A-07 · Medium · 신뢰도 high — dry-run에서도 매수 신호마다 이벤트 루프 안에서 동기 REST 잔고조회를 한다(최대 30초)
- **위치**: `src/scalp_it/adapters/kiwoom_order.py:481`, `367-370`, `307-312`, `adapters/kiwoom.py:261`, 호출 경로 `cli_pair_detect.py:1529-1560`(on_frame) → `_emit_guarded:1160/1175` → `order_executor.py:196` → `submit`
```python
        reason = self._preorder_holdings_guard(intent) or self.guard_reason(intent, ref_price)
```
  `_verify_holdings` 기본값은 True다. `_read`는 `time.sleep(0.1)` 뒤에 `httpx.Client(timeout=30.0).post`를 부른다. 이 모든 것이 WebSocket `on_frame` 콜백 안에서 동기로 돈다. live 모드에서는 대기 포지션마다 `is_filled`→`holdings()`(5초 TTL)도 틱 경로에서 불린다(`order_executor.py:491-494`, `549-559`). Discord 웹훅도 같은 문제다(`alerts.py:86,101` 동기 `urlopen` 5초, 응답 객체를 닫지 않는다).
- **실패 시나리오**: 신호가 몰리는 09:00~09:30(가장 중요한 구간)에 키움 REST가 느려지면, 매수 신호 하나가 최대 30초 동안 틱 수신과 PING 응답을 멈춘다. 그동안 대장의 상한가 이탈 틱이 처리되지 않아 다른 포지션의 청산이 늦어지고, PING을 놓쳐 세션이 끊길 수 있다.
- **diff**(최소 수정: 타임아웃을 짧게. 근본 수정: REST를 스레드나 큐로 빼서 결과를 다음 틱에 반영):
```diff
-        self._client = client or httpx.Client(timeout=30.0)
+        self._client = client or httpx.Client(timeout=httpx.Timeout(3.0, connect=2.0))
```
```diff
-            urllib.request.urlopen(req, timeout=self.timeout)
+            with urllib.request.urlopen(req, timeout=self.timeout):
+                pass
```
  Discord 전송은 `asyncio.get_running_loop().run_in_executor(None, ...)`나 별도 큐 스레드로 뺀다.


## 2. 성능 및 리소스 병목

> 라이브 프로세스는 한 asyncio 루프에서 소켓 수신·on_frame 콜백·DB flush·감시 태스크를 모두 돌린다. 루프 안 동기 호출은 전부 틱 수신 지연이다.

### P1 — High · 확신 높음 — DB 순단 중 스풀을 매 flush마다 버퍼 전체로 다시 쓴다(이벤트 루프 안, O(N²))
`src/scalp_it/realtime/collector.py:820-835`, 호출부 `:897-913`
```python
def _write_spool(self, buf_attr: str, batch: list[dict]) -> None:
    ...
    text = "\n".join(json.dumps(row, default=str) for row in batch)
    path.write_text(text + "\n" if text else "")
```
`_try()`는 insert 실패(또는 `_conn is None`)마다 `list(buf)` 전체를 JSON으로 직렬화해 파일을 통째로 다시 쓴다. flush 주기가 1.5초이고
`_flush`는 `_flush_loop`에서 동기 호출된다. DB 순단 T초 동안 버퍼는 rate×T로 자라고, 매 flush가 그 전체를 다시 쓰므로 누적 비용은 O(rate·T²)다.
10-12 사례(13:59~15:20, 81분, insert 실패 2,682회)를 초당 틱·호가 200행으로 잡으면 마지막 무렵 버퍼는 약 100만 행이다. `json.dumps`는 행당 약 5µs라
flush 한 번에 5초 이상 걸리고, 그동안 소켓 수신·PING 응답·감지가 멈춘다. 장애가 날 때 가장 비싸지는 구조다.
틱·호가·VI 버퍼 3개가 각각 따로 다시 쓰인다.
```diff
-    def _write_spool(self, buf_attr: str, batch: list[dict]) -> None:
-        ...
-            text = "\n".join(json.dumps(row, default=str) for row in batch)
-            path.write_text(text + "\n" if text else "")
+    # 마지막으로 스풀에 쓴 길이를 기억하고 새로 붙은 꼬리만 append 한다.
+    def _write_spool(self, buf_attr: str, batch: list[dict]) -> None:
+        path = self._spool_path(buf_attr)
+        if path is None:
+            return
+        done = self._spooled.get(buf_attr, 0)          # __init__ 에서 {} 로 초기화, _clear_spool 에서 0 으로
+        tail = batch[done:]
+        if not tail:
+            return
+        path.parent.mkdir(parents=True, exist_ok=True)
+        with path.open("a") as fh:
+            fh.write("\n".join(json.dumps(r, default=str) for r in tail) + "\n")
+        self._spooled[buf_attr] = len(batch)
```
(파일이 "안 들어간 것 전부"라는 불변식은 버퍼가 앞에서부터만 비워지는 한 유지된다. 성공 시 `_clear_spool`이 파일과 카운터를 함께 지운다.)

### P2 — High · 확신 중상 — DB 재연결에 connect_timeout이 없고 이벤트 루프 안에서 동기 호출된다
`src/scalp_it/adapters/db.py:39-42`, `src/scalp_it/realtime/collector.py:786-813`, `:913`, `:915-916`
```python
import psycopg2
return psycopg2.connect(target)
```
`_reconnect_db()`는 `_flush()` 안, 즉 이벤트 루프 스레드에서 돈다. DSN에 `connect_timeout`이 없으면(DSN은 `.env`에 있어 확인하지 않았다)
PRIMARY 전환·호스트 불통으로 SYN이 버려질 때 libpq가 커널 TCP 재시도 한도(Linux 기본 약 127초)까지 막힌다. 그동안 프레임 수신이 0이 된다.
틱은 소급 수집이 불가능하므로 비용은 수신이 막힌 초만큼의 틱 유실이다. 컨테이너가 재시작 중이라 RST가 바로 오면 영향이 작다.
```diff
 def connect(dsn: str | None = None) -> Any:
     ...
     if target.startswith(_PG_PREFIXES):
         import psycopg2
-        return psycopg2.connect(target)
+        # DSN 이 따로 주지 않으면 3초에서 끊는다 — 라이브 수집기는 이벤트 루프에서 이걸 부른다.
+        kw = {} if "connect_timeout" in target else {"connect_timeout": 3}
+        return psycopg2.connect(target, **kw)
```
가능하면 `collector._flush` 전체를 `await asyncio.to_thread(self._flush)`로 옮기는 것도 함께 검토한다(P10).

### P3 — High(잠재, 지금은 dry-run이라 작동 안 함) · 확신 높음 — 실주문 모드의 체결 확인이 틱마다 동기 HTTP와 `time.sleep`을 부른다
`src/scalp_it/realtime/order_executor.py:491-493`, `:505`, `src/scalp_it/adapters/kiwoom_order.py:308-311`, `:429-451`
```python
if self._live and ord_no:
    try:
        return self._client.is_filled(ord_no, code)   # → holdings() → httpx 동기 + self._sleeper(0.1)
```
`OrderExecutor.on_tick` → `_advance` → `_check_fill` → `_is_buy_filled`는 `pending` 포지션이 있는 후속주의 **틱마다** 불린다(`on_frame` 안,
이벤트 루프 스레드). live이면 매 틱 잔고조회 HTTP 1회(RTT 수십 ms)와 `time.sleep(0.1)`이 붙는다. 급등 후속주는 초당 수십 틱이 오므로
루프가 포화되고 키움 조회 레이트리밋에도 걸린다. `--confirm-real`을 다시 넣으면 바로 드러나므로 PROMOTION_CHECKLIST 전에 고쳐야 한다.
```diff
     def _is_buy_filled(self, ord_no, ref_price, code, price) -> bool:
         if self._live and ord_no:
+            # 실조회는 종목당 최소 간격(예 1초)으로 제한한다 — 틱마다 부르면 루프가 막힌다.
+            now = time.monotonic()
+            if now - self._last_fill_poll.get(code, 0.0) < self._fill_poll_secs:
+                return False
+            self._last_fill_poll[code] = now
             try:
                 return self._client.is_filled(ord_no, code)
```
(근본 해법은 체결 통보 WS(00 type)로 체결을 받거나, 조회를 `asyncio.to_thread` 작업으로 빼는 것이다.)

### P4 — Medium · 확신 높음 — TigerShadow의 종목별 체결강도 이력이 하루 종일 무한히 자란다
`src/scalp_it/realtime/tiger_shadow.py:57-58`, `:143-146`, `:186`
```python
st_secs: list[int] = field(default_factory=list)
st_vals: list[float] = field(default_factory=list)
...
if st.strength == st.strength:
    st.st_secs.append(s)
    st.st_vals.append(st.strength)
```
조회는 `bisect_right(st.st_secs, s - 30)` 하나뿐이다(최근 30초만 쓴다). 그런데 잘라내지 않아서 거래가 있는 종목-초마다 int·float 객체가
하나씩 쌓인다(항목당 약 70B). 구독 100종목이 22,800초 중 절반만 거래해도 하루에 약 80MB이고, 최악이면 약 160MB다.
이 그림자는 라이브 감지기 프로세스 안에서 돈다(`--tiger-shadow`). 같은 호스트의 DB는 10-12에 OOM 재시작된 이력이 있다.
```diff
-    st_secs: list[int] = field(default_factory=list)
-    st_vals: list[float] = field(default_factory=list)
+    st_secs: deque = field(default_factory=deque)
+    st_vals: deque = field(default_factory=deque)
 ...
         if st.strength == st.strength:
             st.st_secs.append(s)
             st.st_vals.append(st.strength)
+        while len(st.st_secs) > 1 and st.st_secs[1] <= s - 30:   # s-30 이하 마지막 1개는 남긴다(ago 용)
+            st.st_secs.popleft(); st.st_vals.popleft()
 ...
-        i = bisect_right(st.st_secs, s - 30)
-        ago = st.st_vals[i - 1] if i else float("nan")
+        ago = st.st_vals[0] if st.st_secs and st.st_secs[0] <= s - 30 else float("nan")
```
(리플레이 `scripts/tiger_86/engine.py`와 동치인지 패리티 테스트로 확인한다.)

### P5 — Medium · 확신 높음 — TigerShadow 분위 문턱이 무한히 자라는 리스트를 매분 통째로 정렬한다(이벤트 루프 안)
`src/scalp_it/realtime/tiger_shadow.py:121-135`, `:190-192`
```python
if minute != self._q_minute:
    self._q_minute = minute
    vals = sorted(self._dstr_rows)
```
`_dstr_rows`는 top-30 종목의 결정 행마다(초당 최대 30개) 쌓이고 비워지지 않는다. 장 후반에는 최대 약 68만 개(float 약 22MB)가 되고,
09:35 이후 매분 전체 `sorted()`를 한다(68만 개면 100~200ms). 이 시간 동안 소켓 루프가 멈춘다.
```diff
-            vals = sorted(self._dstr_rows)
-            if len(vals) >= self.min_rows:
+            if len(self._dstr_rows) >= self.min_rows:
+                vals = np.asarray(self._dstr_rows, dtype=float)   # 또는 증분 정렬 리스트(bisect.insort)
+                self._q_value = float(np.quantile(vals, Q_SIG))    # 선형 보간 = 현재 수식과 동일
```
(`np.quantile` 기본값 linear는 지금 손으로 짠 `vals[lo] + (vals[hi]-vals[lo])*(k-lo)`와 같은 정의다. O(n)이고 C로 돈다.)

### P6 — Medium · 확신 높음 — 같은 REAL 프레임을 두 번 파싱한다
`src/scalp_it/realtime/collector.py:752-761`, `src/scalp_it/cli_pair_detect.py:1535`
```python
# collector._handle_raw
if self._on_frame is not None:
    self._on_frame(msg)
ticks, quotes, vis = parse_real_message(msg, self._trade_date, self._seq, ...)
# cli_pair_detect.on_frame
ticks, quotes, _vis = parse_real_message(msg, trade_date, seq, received_at=now)
```
라이브 감지기에서는 프레임마다 FID 문자열 파싱(행 dict 생성)이 두 번 일어나고 `SeqAssigner`도 두 벌이다. 프레임 처리 CPU 중 파싱 몫이 2배가 된다.
```diff
-        if self._on_frame is not None:
-            self._on_frame(msg)
         now = datetime.now()
         ticks, quotes, vis = parse_real_message(...)
+        if self._on_frame is not None:
+            self._on_frame(msg, ticks, quotes)     # 파싱 결과를 넘긴다(감지기는 읽기만)
```
`on_frame(msg, ticks=None, quotes=None)`로 받고 없을 때만 직접 파싱하게 하면 하위 호환이 된다. 주의: 수집기가 저장용 행에
`recv_ts`를 덧붙이므로(`:765-766`) 감지기 쪽이 이 dict를 바꾸지 않는 것을 테스트로 고정해야 한다.

### P7 — Medium · 확신 높음 — 대장 방아쇠가 매 틱 서지 수익률(역방향 선형 스캔 2회)을 먼저 계산한다
`src/scalp_it/realtime/pair_detector.py:1041-1043`, `_price_at` `:1215-1224`
```python
cfg = self.config
surge = self._ret(code, ts, cfg.surge_window)
if self._limitup_on:
    kind = self._limitup_kind(code, ts, price)
```
동적 모드에서는 유니버스 전 종목의 모든 틱이 `_leader_trigger`에 들어온다. 라이브 설정(`--limitup-near-ticks 3`)에서는 대부분의 틱이
상한가 근처가 아니라 `kind is None`으로 끝나는데도, 그 전에 `_ret`이 `_price_at`을 두 번 부른다. 두 번째 호출은 240초 deque를
뒤에서부터 30초 전까지 훑는다(활발한 종목이면 수백~수천 원소). 결국 틱마다 O(창 안 틱 수)만큼 낭비한다.
```diff
     cfg = self.config
-    surge = self._ret(code, ts, cfg.surge_window)
     if self._limitup_on:
         kind = self._limitup_kind(code, ts, price)
         ...
         if kind is None:
             return None
+        surge = self._ret(code, ts, cfg.surge_window)
         if cfg.limitup_require_surge and (surge is None or surge < cfg.surge_ret):
             return None
     else:
+        surge = self._ret(code, ts, cfg.surge_window)
         if surge is None or surge < cfg.surge_ret:
```
판정 결과는 그대로다(`_limitup_kind`/`_vi_kind`는 surge를 쓰지 않는다).

### P8 — Medium · 확신 높음 — 상한가 매수벽 이력과 매도 체결 이력을 실제 창보다 80배·24배 길게 보관하고 매번 전부 훑는다
`src/scalp_it/realtime/pair_detector.py:944-952`, `:720-724`, `:980-983`
```python
hist = self._wall[code]
hist.append((ts, qty))
self._trim(hist, ts)                       # history=240s 로 자른다
...
start = ts - timedelta(seconds=cfg.lock_wall_window)   # 실제 창 3s
peak = max((q for t, q in hist if start <= t <= ts), default=0.0)
```
상한가에 잠긴 대장은 0D 호가가 초당 수십 건 오므로 벽 이력이 240초 × 수십 = 수천 원소가 되고, **호가마다** 전체를 훑는다.
`_sells`도 `history`(240초)로 자르는데 `_sell_krw`는 `dump_window`(10초)만 쓰고, HOLDING 대장의 틱마다 전체 합을 다시 구한다.
```diff
-        self._trim(hist, ts)
+        cutoff = ts - timedelta(seconds=cfg.lock_wall_window)
+        while hist and hist[0][0] < cutoff:
+            hist.popleft()
         ...
-        peak = max((q for t, q in hist if start <= t <= ts), default=0.0)
+        peak = max((q for _, q in hist), default=0.0)
```
`_sells`는 `max(dump_window, …)`로 자르거나, 러닝 합(append 때 더하고 popleft 때 빼기)으로 O(1)로 만든다.
`_wall_now`는 마지막 원소만 쓰므로 창을 줄여도 영향이 없다.

### P9 — Low · 확신 높음 — `limit_up()`이 한 틱에 4~5번 다시 계산된다
`src/scalp_it/realtime/pair_detector.py:799-814` (호출: `_update_lock:839`, `_limitup_kind:998`, `_at_limit:1024`, `_wall_ok:976`, `_update_wall:937`)
```python
prev = self._prev_close.get(code)
...
return limit_up_price(prev)
```
`limit_up_price(prev)`(코어, 호가 단위 반올림)는 전일종가가 바뀌지 않으면 결과도 같다.
```diff
+        lim = self._limit_cache.get(code)
+        if lim is None:
+            lim = self._limit_cache[code] = limit_up_price(prev)
-        return limit_up_price(prev)
+        return lim
```
(`add_codes`가 `_prev_close`를 바꿀 때 캐시 항목을 지운다.)

### P10 — Medium · 확신 높음 — 틱·호가 DB insert가 1.5초마다 이벤트 루프 안에서 동기로 돈다
`src/scalp_it/realtime/collector.py:781-784`
```python
async def _flush_loop(self) -> None:
    while not self._stop.is_set():
        await self._sleep_or_stop(self._flush_interval)
        self._flush()
```
insert 자체는 `execute_values`로 배치 처리하므로 효율적이다(`intraday/store.py:186` `pg_write`). 그래도 1.5초 분량(틱+호가+quote_events,
초당 70건 이상)의 왕복·커밋이 루프를 막는다. 평소에는 수십 ms지만 DB가 느릴 때(체크포인트·압축 작업)는 그대로 수신 지연이 된다.
```diff
-        self._flush()
+        await asyncio.to_thread(self._flush)
```
(버퍼 스왑은 루프 스레드에서 하고, 스레드에는 복사본만 넘겨야 경합이 없다. `_handle_raw`가 같은 리스트에 `extend`하기 때문이다.)

### P11 — Medium · 확신 높음 — 장중 편입 경로가 매 회차 새 DB 연결을 동기로 연다(`_scan_sectors`는 닫지도 않는다)
`src/scalp_it/cli_pair_detect.py:895-907`, `:548-591`
```python
conn = connect(args.dsn or os.environ.get("KR_QUANT_DB"))
ph = _placeholder(conn)
cur = conn.cursor()
cur.execute(f"select code, sector from stocks where code in ...", codes)
return {...}            # conn.close() 없음
```
`_watch_leader_scan`(09:00~10:00, 10초 주기)은 대장 후보가 있으면 `_scan_sectors` → `_breaking_meta`(또 connect)를 연달아 부른다.
회차마다 PG 연결 2개(TCP+인증 핸드셰이크)가 async 함수 안에서 동기로 열린다. P2의 타임아웃 문제도 그대로 물려받는다. `_scan_sectors`의 연결은
CPython 참조 카운트로 회수되기 전까지 서버 슬롯을 잡고 있다.
```diff
-            sectors = _scan_sectors(args, [r.code for r in scanned])
+            sectors = await asyncio.to_thread(_scan_sectors, args, [r.code for r in scanned])
 ...
 def _scan_sectors(args, codes):
     try:
         conn = connect(...)
-        ...
-        return {...}
+        try:
+            ...
+            return {...}
+        finally:
+            conn.close()
```
`_breaking_meta`도 `await asyncio.to_thread(...)`로 부른다. 연결 하나를 워처 수명 동안 재사용하는 방법도 있다.

### P12 — Low · 확신 높음 — 돌발재료 조회의 sqlite 연결이 닫히지 않는다(`with`는 커밋만 한다)
`src/scalp_it/universe.py:890`, 같은 패턴 `:836`
```python
with sqlite3.connect(f"file:{p}?mode=ro", uri=True) as conn:
    return [...]
```
`sqlite3.Connection`의 컨텍스트 매니저는 트랜잭션만 끝내고 닫지 않는다. 90초마다 부르므로 하루 수백 개가 GC를 기다린다.
읽기 전용이라 실해는 작고, async 루프 안 동기 호출이지만 빠르다.
```diff
-        with sqlite3.connect(f"file:{p}?mode=ro", uri=True) as conn:
-            return [...]
+        with contextlib.closing(sqlite3.connect(f"file:{p}?mode=ro", uri=True)) as conn:
+            return [...]
```

### P13 — Medium · 확신 높음 — `filter_counterfactual.py`가 세션×영업일×통지마다 쿼리를 1건씩 날린다(N+1, 매일 밤 커진다)
`scripts/filter_counterfactual.py:124-160` (크론 `--from 2026-08-25 --to today`)
```python
for sess in sessions:
    for j in range(lo, len(days)):
        for p in sess:
            k = (p[3], day, p[0])
            if k not in cache:
                cache[k] = _has_tick_near(conn, p[3], day, p[0])   # select 1 ... limit 1
```
시작일이 고정이라 `days`가 매일 하나씩 늘어나고, 세션마다 `lo` 이후의 모든 날을 다시 본다. 왕복 수는 세션 × 남은 영업일 × 세션당 통지 수다.
캐시 키에 시각(`p[0]`)이 들어 있어 중복도 거의 없다.
```diff
+def _tick_seconds(conn, code, day, cache):
+    k = (code, day)
+    if k not in cache:   # 한 번에 그 종목·그날 틱 시각을 초 배열로
+        cur = conn.cursor()
+        cur.execute("select distinct extract(epoch from ts)::int from ticks "
+                    "where code=%s and ts >= %s and ts < %s::date + 1 order by 1", (code, day, day))
+        cache[k] = np.array([r[0] for r in cur.fetchall()])
+    return cache[k]
 ...
-                    cache[k] = _has_tick_near(conn, p[3], day, p[0])
+                    arr = _tick_seconds(conn, p[3], day, sec_cache); t = _epoch(day, p[0])
+                    i = np.searchsorted(arr, t - 120); cache[k] = i < len(arr) and arr[i] <= t + 120
```

### P14 — Medium · 확신 높음 — `news_judge_shadow.py`가 트리거마다 그 종목·그날 틱 전체를 다시 읽는다(캐시 없음, 매일 전 기간 재계산)
`scripts/news_judge_shadow.py:91-110`, `:234-238` (크론 16:05, `--from 2026-09-06 --to today`)
```python
for cand in candidates:
    ...
    data = _load_code_day_ticks(conn, cand["code"], date)
```
같은 (종목, 날짜)에 판정이 여러 건이면 하루치 틱(수만~수십만 행)을 그 수만큼 다시 끌어온다. 시작일이 고정이라 매일 밤 9월 6일부터
전부 재계산한다. 비교로 `filter_counterfactual.main`(`:298-303`)은 같은 패턴에 `(code, day)` 캐시를 두고 있다.
```diff
+    tick_cache: dict[tuple[str, str], tuple | None] = {}
     for cand in candidates:
         ...
-        data = _load_code_day_ticks(conn, cand["code"], date)
+        key = (cand["code"], date)
+        if key not in tick_cache:
+            tick_cache[key] = _load_code_day_ticks(conn, *key)
+        data = tick_cache[key]
```
(`candidates`를 `(code, date)`로 정렬하고 직전 키만 들고 있으면 메모리도 일정하게 유지된다.)

### P15 — Low · 확신 높음 — 장중 `scalp-tick-health`가 같은 20분 창의 ticks를 5번 따로 스캔한다
`src/scalp_it/cli_tick_health.py:150-197` (크론 09:10, 10:00 — 라이브 장중이고 같은 DB)
```python
cur.execute(f"select count(*), count(distinct code), max(ts) from ticks where ts >= {ph}", ...)
cur.execute(f"select side, count(*) from ticks where ts >= {ph} group by side", ...)
cur.execute("select count(*), count(strength), ... from ticks where ts >= {ph}", ...)
cur.execute("select count(*) filter (...) ... from ticks where ts >= {ph} ...", ...)
cur.execute(f"select code, min(price), max(price) from ticks where ts >= {ph} ... group by code", ...)
```
첫째·셋째·넷째 쿼리는 `count(*) filter (...)`로 하나로 합칠 수 있다(스캔 5→3). 하이퍼테이블 최근 청크라 비용은 작다.
```diff
-    cur.execute("select count(*), count(distinct code), max(ts) from ticks where ts >= %s", ...)
-    ...strength 쿼리..., ...bid>ask 쿼리...
+    cur.execute("select count(*), count(distinct code), max(ts), count(strength), min(strength), max(strength),"
+                " count(distinct strength),"
+                " count(*) filter (where best_bid > best_ask and best_bid > 0 and best_ask > 0),"
+                " count(*) filter (where best_ask = 0 and best_bid is not null)"
+                " from ticks where ts >= %s", (cut,))
```

### P16 — Low · 확신 높음 — 그림자 sink가 기록 1건마다 로그 파일을 열고 닫는다
`src/scalp_it/cli_pair_detect.py:1692-1694`(ETF), `:1761-1763`(RL), `:1884-1886`(호랑이)
```python
def sink(rec: dict) -> None:
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(...) + "\n")
```
호랑이 sink는 이벤트 루프 스레드에서 불린다. 이벤트(신호·주문·체결) 빈도가 낮아 실해는 작지만, 이벤트가 몰리면 open/close syscall이 그만큼 쌓인다.
```diff
-        def sink(rec): 
-            with log_path.open("a", encoding="utf-8") as fh:
-                fh.write(...)
+        fh = log_path.open("a", encoding="utf-8", buffering=1)   # 줄 버퍼 — 크래시해도 줄 단위로 남는다
+        def sink(rec):
+            fh.write(json.dumps({"day": trade_date.isoformat(), **rec}, ensure_ascii=False) + "\n")
```

### P17 — Low · 확신 중 — PING 응답 태스크를 참조 없이 만든다
`src/scalp_it/realtime/collector.py:745`
```python
asyncio.create_task(ws.send(raw))
```
asyncio 문서대로라면 참조 없는 태스크는 완료 전에 GC될 수 있다. 그러면 keep-alive 응답이 빠져 끊김과 재연결(틱 공백)로 이어질 수 있다.
```diff
-            asyncio.create_task(ws.send(raw))
+            t = asyncio.create_task(ws.send(raw))
+            self._bg.add(t); t.add_done_callback(self._bg.discard)
```

### P18 — Low · 확신 중 — RL 그림자 큐 상한 10만 개의 실제 메모리는 "수십 MB"보다 크다
`src/scalp_it/cli_pair_detect.py:1795-1797`
```python
worker = ShadowWorker(
    shadow, maxsize=100_000, ...
```
항목 하나가 `(kind, code, datetime, float, kw-dict 7키)`이므로 약 0.7~1KB다. 가득 차면 70~100MB가 되고 버리는 동안 그 상태가 유지된다.
P4와 겹치면 라이브 프로세스의 상주 메모리가 커진다. 크기 상한을 2만으로 내리거나(버리기 정책은 이미 있다) kw를 튜플로 바꾼다.
```diff
-            shadow, maxsize=100_000,
+            shadow, maxsize=20_000,
```

## 3. 운영 안정성 및 보안

### A-08 · Medium · 신뢰도 high — on_frame의 try 범위가 프레임 전체라서, 틱 하나가 예외를 내면 같은 프레임의 나머지 틱이 가드·청산 판정을 건너뛴다
- **위치**: `src/scalp_it/cli_pair_detect.py:1533-1563`
```python
        try:
            ...
            for t in ticks:
                ...
                if guard is not None:
                    guard.on_tick(code_s, ts_t, px_t)
                if executor is not None:
                    executor.on_tick(code_s, ts_t, px_t)
                for alert in detector.on_tick(...):
        except Exception as exc:  # noqa: BLE001
            print(f"[감지][경보] 프레임 처리 중 예외 — 소켓 루프 계속: {exc}", ...)
```
- **실패 시나리오**: 종목 X의 틱에서 detector가 예외를 낸다(예: 알 수 없는 섹터 메타). 그러면 같은 REAL 프레임 뒤쪽의 종목 Y(보유 포지션) 틱은 `guard.on_tick`/`executor.on_tick`에 도달하지 못해 손절·대장이탈 판정이 그 틱만큼 늦어진다. 버그가 그 종목에서 계속 나면 매 프레임이 이렇게 된다. 게다가 traceback이 없어서 원인을 추적할 수 없다.
- **diff**:
```diff
-            for t in ticks:
-                if t.get("price") is None:
-                    continue
-                ...
+            for t in ticks:
+                if t.get("price") is None:
+                    continue
+                try:
+                    ...  # 기존 본문(가드 → 실행기 → 감지기 순서 유지)
+                except Exception:  # noqa: BLE001 — 한 틱 오류가 다른 종목 청산을 막지 않게
+                    traceback.print_exc(file=sys.stderr)
```

### A-09 · Medium · 신뢰도 high — 재시도할 수 없는 insert 오류(poison batch)를 실패한 배치 그대로 영원히 재시도한다. 매번 버퍼가 커지고 스풀 전체를 다시 쓴다
- **위치**: `src/scalp_it/realtime/collector.py:891-902`, `820-835`
```python
            batch = list(buf)
            try:
                setattr(self, counter, getattr(self, counter) + insert_fn(self._conn, batch))
                ...
            except Exception as exc:
                ...
                self._write_spool(buf_attr, batch)
                self._reconnect_db()
                return False
```
- **실패 시나리오**: DB 순단이 아니라 **결정적 오류**인 경우다. 스키마 드리프트, 권한, 압축 청크 제약, 스풀에서 되살린 이상한 행 같은 것들이다. 이러면 같은 배치가 1.5초마다 실패하고, 그때마다 DB를 다시 연결하며, 커져만 가는 버퍼 전체를 JSON으로 디스크에 다시 쓴다(이벤트 루프 안 동기 I/O, O(n)). 몇 시간이면 수십만 행 × 1.5초 간격의 전체 재기록이 루프를 잡아먹는다. 메모리 상한도 없다(quote_events에만 `_QEVENT_BUF_CAP`이 있다).
- **diff**:
```diff
             except Exception as exc:  # noqa: BLE001
+                if _is_data_error(exc) and len(batch) > 1:
+                    # 결정적 오류 — 반으로 쪼개 범인 행만 격리(quarantine 파일)하고 나머지는 넣는다
+                    self._bisect_insert(buf_attr, insert_fn, counter, batch)
+                    return False
```
  (`_is_data_error`: `psycopg2.DataError`/`IntegrityError`/`ProgrammingError`처럼 SQLSTATE 22·23·42 계열.) 스풀은 "전체 재기록" 대신 append와 seq 커서로 바꾸거나, 실패 N회부터는 간격을 늘린다.

### A-10 · Medium · 신뢰도 high — 스풀 파일을 원자적으로 쓰지 않는다. 한 줄만 깨져도 파일 전체를 버리고, 다음 flush 때 덮어쓰거나 지운다
- **위치**: `src/scalp_it/realtime/collector.py:832`, `853-858`, `837-841`
```python
            path.write_text(text + "\n" if text else "")
...
                rows = [json.loads(ln) for ln in lines]
            except (OSError, json.JSONDecodeError) as exc:
                ... "spool 복구 실패({buf_attr}), 원본 파일 보존: {exc}"
                continue
```
- **실패 시나리오**: OOM-kill이나 전원 차단이 `write_text` 도중에 일어나면 마지막 줄이 잘린 채 남는다. 다음 프로세스는 그 한 줄 때문에 **파일 전체를 복구하지 않는다**("원본 파일 보존"). 그런데 같은 프로세스의 첫 insert가 성공하면 `_clear_spool`이 그 파일을 지우고(837-841), 실패하면 새 버퍼로 덮어쓴다. 어느 쪽이든 "보존"했다던 행은 사라진다. 스풀이 존재하는 목적(프로세스가 죽어도 살아남는 틱)이 바로 이 시나리오인데, 이 시나리오에서 스풀이 깨진다.
- **diff**:
```diff
-            path.write_text(text + "\n" if text else "")
+            tmp = path.with_suffix(".tmp")
+            tmp.write_text(text + "\n" if text else "")
+            os.replace(tmp, path)
```
```diff
-                rows = [json.loads(ln) for ln in lines]
-            except (OSError, json.JSONDecodeError) as exc:
+                rows, bad = [], 0
+                for ln in lines:
+                    try:
+                        rows.append(json.loads(ln))
+                    except json.JSONDecodeError:
+                        bad += 1          # 잘린 꼬리 한 줄만 버린다
+            except OSError as exc:
```

### A-11 · Medium · 신뢰도 medium — 장중 `add_codes`가 동시에 불리면 await 사이에 정원 검사와 반영 사이 경쟁(TOCTOU)이 생긴다
- **위치**: `src/scalp_it/realtime/collector.py:649-668`
```python
        ws, have = self._live_ws[grp_no]
        ok, rejected = plan_additions(have, codes, self._types, reg_limit=self._reg_limit)
        ...
        try:
            await ws.send(json.dumps(build_reg_message(ok, ...)))
        ...
        have.extend(ok)
```
  호출하는 쪽은 세 군데다. 대장스캔(`_watch_leader_scan`), 수집채움(`_watch_collect_fill`), 돌발재료(`_watch_breaking_materials`). 셋은 각자 다른 asyncio 태스크다. `ws.send`는 쓰기 버퍼가 차면 drain하면서 다른 태스크에 실행을 넘긴다.
- **실패 시나리오**: 두 태스크가 같은 `have`(남은 자리 N)를 보고 각각 N개를 고른 뒤 둘 다 REG를 보낸다. 그러면 등록 한도를 넘는다. 키움이 거절해도 A-04 때문에 아무도 모르고, 받아 준다면 한도를 넘긴 상태가 된다.
- **diff**:
```diff
+        self._sub_lock = asyncio.Lock()   # __init__
 ...
     async def add_codes(self, codes):
-        if not self._live_ws:
+        async with self._sub_lock:
+            return await self._add_codes_locked(codes)
```
  `remove_codes`도 같은 락을 쓴다.

### A-12 · Medium · 신뢰도 high — 런처와 크론의 `.env` 로더 `export $(grep … | xargs)`가 공백·따옴표·글롭 문자에 깨진다. preopen 점검은 이 로더를 재현하지 못한다
- **위치**: `scripts/pair_detect_daily.sh:23`, `deploy/crontab.simnode`(DB와 키움을 쓰는 거의 모든 줄), 대조 `scripts/preopen_check.sh:142-143`
```bash
export $(grep -v '^#' ../quant-airflow/.env | xargs)
```
  `xargs`는 따옴표와 백슬래시를 해석하고, `$(…)`는 따옴표가 없어 단어 분리와 글롭 확장을 한다. preopen_check는 "런처와 같은 방식으로 읽는다"는 주석과 달리 `set -a; . "$KQ_ENV"`(source)를 쓴다.
- **실패 시나리오**: 비밀번호에 `'`, 공백, `*`, `#`가 들어가도록 .env를 바꾸면 이렇게 된다. 런처에서는 `xargs: unmatched single quote`가 나서 아무것도 export되지 않거나 값이 잘린다. 07:45 preopen은 source로 읽으니 **초록**을 띄운다. 08:55 감지기는 빈 자격증명으로 15:20까지 재시작만 반복한다(CLAUDE.md의 09-11 사고와 같은 종류다). .env가 없으면 `export`가 인자 없이 실행되어 현재 환경 전체를 로그로 덤프한다.
- **diff**(전역 규칙의 로더로 통일):
```diff
-export $(grep -v '^#' ../quant-airflow/.env | xargs)
+set -a; . ../quant-airflow/.env || exit 1; set +a
```
  크론 줄은 `bash -c 'set -a; . ../quant-airflow/.env; set +a; exec …'`로 바꾼다. 재발 방지용으로 `tests/`에 "crontab·*.sh에 `| xargs)` 금지"라는 정적 테스트를 추가한다.

### A-13 · Medium · 신뢰도 high — 라이브 데몬 로그에 타임스탬프와 traceback이 없다(print 기반)
- **위치**: `src/scalp_it/realtime/collector.py:480`(`self._log = log or (lambda m: print(m, flush=True))`), `cli_pair_detect.py:1562`, `1577`, `realtime/alerts.py:89,103`, `order_executor.py`의 `notice=lambda s: print(s, flush=True)`(`cli_pair_detect.py:1271`)
- **문제**: `data/pair_detect.log`에 "끊김", "insert 실패", "프레임 처리 중 예외"가 시각 없이 쌓인다. 런처가 찍는 `=== [date]` 줄은 프로세스를 시작할 때 한 번뿐이다. 예외는 `{exc}` 문자열만 남고 스택은 남지 않는다.
- **실패 시나리오**: "몇 시 몇 분에 끊겼나"나 "어떤 틱에서 예외가 났나"를 복기하려면 DB 틱 공백에서 거꾸로 추정할 수밖에 없다. 10-02와 10-12 사고 분석이 이 비용을 치렀다.
- **diff**:
```diff
-        self._log = log or (lambda m: print(m, flush=True))
+        self._log = log or (lambda m: print(f"{datetime.now():%H:%M:%S.%f}"[:-3] + f" {m}", flush=True))
```
  예외를 처리하는 곳에서는 `traceback.print_exc()`나 `logging.exception`을 쓴다. CLI에서 사용자에게 보여 주는 print(유니버스 요약, 종료 요약)는 그대로 둬도 된다.

### A-14 · Low · 신뢰도 high — PING 응답을 참조 없는 `create_task`로 보낸다
- **위치**: `src/scalp_it/realtime/collector.py:745`
```python
            asyncio.create_task(ws.send(raw))
```
- **문제**: 태스크 참조를 들고 있지 않으면 GC될 수 있다(asyncio 문서가 경고한다). 소켓이 닫힌 뒤 send가 실패하면 "Task exception was never retrieved"만 남는다.
- **diff**:
```diff
-            asyncio.create_task(ws.send(raw))
+            t = asyncio.create_task(ws.send(raw))
+            self._bg.add(t); t.add_done_callback(self._bg.discard)
```

### A-15 · Low · 신뢰도 high — 끊긴 뒤에도 `_live_ws`에 죽은 소켓이 남는다. 추가에 실패해도 거절로 기록되지 않는다
- **위치**: `src/scalp_it/realtime/collector.py:596`(등록만 하고 해제하지 않음), `663-665`
```python
        except Exception as exc:  # noqa: BLE001
            self._log(f"[conn{grp_no}] 장중 REG 추가 실패: {exc}")
            return [], list(codes)
```
- **실패 시나리오**: 재연결 백오프 동안 대장스캔이 붙인 종목은 `rejected_codes`에 남지 않는다. 그래서 커버리지 거절 집계에서 빠진다. 그리고 반환값 `list(codes)`에는 이미 다른 이유로 거절된 것까지 다시 들어간다.
- **diff**: `_connection_loop` finally에서 `self._live_ws.pop(grp_no, None)`을 하고, 실패 분기에서 `self.rejected_codes.extend(ok)`를 한다.

### A-16 · Low · 신뢰도 high — `dry_run()`이 10-02에 고친 PING 오인 버그를 그대로 갖고 있다
- **위치**: `src/scalp_it/realtime/collector.py:1096-1106`
```python
        login = json.loads(await ws.recv())
        ...
        reg = json.loads(await ws.recv())
```
- **문제**: `_recv_reply`(696-715)가 고친 문제(사이에 온 PING을 응답으로 착각)가 여기에는 남아 있다. 타임아웃과 `open_timeout`도 없다. 그 결과 `scalp-tick-collect --dry-run` 스모크가 간헐적으로 "LOGIN return_code=None → -1"로 실패하거나, 무기한 대기한다.
- **diff**: 두 `json.loads(await ws.recv())`를 `await KiwoomRealtimeCollector._recv_reply(ws)`로 바꾸고, `websockets.connect(..., open_timeout=5.0)`을 준다.

### A-17 · Low · 신뢰도 high — `cli_tick` 종료 통계가 재연결 전의 낡은 커넥션을 쓰고, 전 테이블 COUNT를 한다
- **위치**: `src/scalp_it/cli_tick.py:179-181`
```python
              f"VI {collector.vi_stored:,} · 테이블 총 틱 {count_ticks(conn):,} · "
```
- **실패 시나리오**: 장중 DB 순단으로 collector가 `_conn`을 새로 만든 날이면, 여기 쓰인 `conn`은 죽은 객체다. 정상 종료 직전에 예외가 나서 exit≠0이 되고 통계도 사라진다. 하이퍼테이블 전체 `count(*)`는 몇 분이 걸릴 수도 있다.
- **diff**: `count_*` 호출을 try로 감싸고 `collector._conn`을 쓰거나, 당일 범위로 한정한다.

### A-18 · Low · 신뢰도 high — 수집채움 watcher가 collector A의 커넥션을 빌려 SELECT하고 commit·close를 하지 않는다
- **위치**: `src/scalp_it/cli_pair_detect.py:961-972`(`cur = conn.cursor(); cur.execute(...)`, 커서를 닫지 않고 커밋도 롤백도 없다)
- **실패 시나리오**: SELECT가 실패하면(예: 일시 오류) psycopg2 커넥션이 aborted 트랜잭션에 남는다. 그다음 collector의 틱 insert가 `InFailedSqlTransaction`으로 실패해 불필요한 재연결과 스풀 경로를 탄다. 성공해도 다음 insert 커밋까지 `idle in transaction` 상태가 된다.
- **diff**: `except` 분기에서 `conn.rollback()`을 하고 finally에서 `cur.close()`를 한다. 더 나은 방법은 전용 단명 커넥션을 쓰는 것이다.

### A-19 · Low · 신뢰도 high — `.gitignore` 시크릿 패턴에 구멍이 있다
- **위치**: `.gitignore`의 "자격증명" 블록(`.env`, `.env.*`, `*.key`, `secrets/`)
- **문제**: `held.env`처럼 `*.env` 형태의 파일은 `.env`나 `.env.*`에 걸리지 않는다. `.env` 패턴은 이름이 정확히 `.env`인 파일만 잡는다. `*.pem`, `*.p12`, `credentials*.json`, `token*.json`도 없다. 지금 추적 중인 시크릿은 없다(src/scripts/deploy/tests에서 키, 웹훅, DSN 비밀번호를 grep으로 확인했고 0건). 하지만 보유 종목 차단 파일(`~/.config/scalp-it/held.env`, 계좌에 묶인 정보)을 레포로 복사하는 순간 커밋될 수 있다. 이 레포는 공개본이 있다(`pair_detect_daily.sh:100` "공개본 미포함" 언급).
- **diff**:
```diff
 .env
 .env.*
+*.env
+!.env.example
+*.pem
+*.p12
+credentials*.json
+token*.json
 *.key
 secrets/
```

### A-20 · Low · 신뢰도 high — 기사·공시 LLM 채점이 Anthropic 동기 루프다(CLAUDE.md "Batch API 의무" 위반). 크론에서는 꺼져 있다
- **위치**: `src/scalp_it/score/batch.py:72-90`(`provider.complete` 건별 동기 호출과 재시도), `score/provider.py:198-210`(timeout 60초), 기동 경로 `cli_pair_detect.py:374-384`(`--material-llm`, 기본 상한 300)
- **실패 시나리오**: `--material-llm`을 켜는 날 캐시가 비어 있으면 08:55 기동이 300건 × (최대 3번 시도 × 60초) 동안 막힌다. `abort_after_consecutive=20`으로 줄여도 최악은 20×3×60초 = 60분이다. 지금 크론 실행줄에는 이 플래그가 없다.
- **diff**: Anthropic provider는 `score_articles` 대신 Message Batches(quant-airflow `collectors/news_judge.py` 참조)로 전환한다. 당장은 기동 경로에서 `limit`과 전체 데드라인(예: 60초)을 강제한다.

### A-21 · Low · 신뢰도 medium — 모든 시각이 naive `datetime.now()`/`date.today()`라서 호스트 TZ가 KST라는 암묵적 전제에 기대고 있다
- **위치**: `collector.py:477,755`, `cli_pair_detect.py:1528,1916,1927`, `kiwoom_order.py:267`
- **실패 시나리오**: 호스트 TZ가 UTC로 바뀌면(OS 재설치, 컨테이너화) `trade_date`가 장중에도 전날로 잡히고 `--duration` 데드라인이 9시간 어긋난다. 틱 ts는 키움 HHMMSS와 잘못된 날짜를 붙여 저장된다. 이를 막는 단언이 어디에도 없다.
- **diff**: `preopen_check.sh`에 `[ "$(date +%Z)" = "KST" ] || bad "호스트 TZ가 KST 아님"`을 추가하고, 기동할 때 `time.strftime('%z') == '+0900'`을 단언한다.


### 문서·설정 드리프트 (C-xx)

### C-01 · Medium · 신뢰도 high — 런처 주석이 실제 플래그와 반대다
- **위치**: `scripts/pair_detect_daily.sh:159-162` vs `:214`, `:186` vs `:209`
```bash
  #   대장 낙점 시간 창(--leader-scan-window)은 **안 건다**. ...
  #                      청산하므로 방어는 그쪽이 한다. **재난선(-0.7%)은 그대로 산다** —
    --take-profit 0 --stop-loss -0.005 --disaster-line -0.02 --hold 180 \
    --leader-scan-window 0900-1000 --no-entry-after 1000 --scout-gate-jo 8 \
```
- **실패 시나리오**: 사람이나 에이전트가 주석을 믿고 "오후에도 진입한다", "재난선은 −0.7%"라고 판단해 분석·리포트를 쓴다. 실제로는 10:00 이후 신규 진입이 없고 재난선은 −2%다.
- **diff**: 주석을 실행줄에 맞춘다(플래그 값은 테스트가 고정하므로 주석만 고친다).
```diff
-  #   대장 낙점 시간 창(--leader-scan-window)은 **안 건다**. 만쥬가 09:00~09:30 에
+  #   대장 낙점 시간 창(--leader-scan-window 0900-1000)과 --no-entry-after 1000 을 건다.
...
-  #                      청산하므로 방어는 그쪽이 한다. **재난선(-0.7%)은 그대로 산다** —
+  #                      청산하므로 방어는 그쪽이 한다. **재난선(-2%)은 그대로 산다** —
```

### C-02 · Medium · 신뢰도 high — `scripts/README.md` 색인이 없는 스크립트 18개를 가리키고, 크론이 부르는 스크립트는 빠져 있다
- **위치**: `scripts/README.md:3`("39개 파일 전부 살아있는 코드다")
- **문제**: `breakout_events`, `closebet2_events`, `dart_catalyst_events`, `dip_events`, `newlisting_events`, `openbet_events`, `traj_events`, `limitup_lock_study`, `verify_*`(10개)는 git에 없다. 반대로 크론이 부르는 `preopen_check.sh`, `collect_health.py`, `filter_counterfactual.py`, `etf_strength_81.py`, `nightly_pair_sweep.py`, `forward_verdicts.py`는 A절에 없다.
- **diff**: 색인을 `git ls-files scripts/` 기준으로 다시 만들고, 크론에서 부르는 것을 맨 위 "운영" 절로 올린다. 재발 방지로 "README에 적힌 `scripts/*.py`가 실제로 존재한다"는 정적 테스트를 둔다.

### C-03 · Low · 신뢰도 high — 패키지 설명이 스윙 시절 그대로다
- **위치**: `pyproject.toml:8`
```diff
-description = "한국 주식 2~8주 스윙 후보 리서치 툴 — 뉴스 재료 강도 + 수급 확증"
+description = "국장 일중 틱·호가 수집, 짝꿍 감지기(dry-run), 사전등록 단타 연구"
```

### C-04 · Low · 신뢰도 high — 15:45 분봉 크론만 `uv run` 대신 `.venv/bin/python`을 직접 부른다
- **위치**: `deploy/crontab.simnode:80`
- **문제**: AGENTS.md는 "항상 `uv run`"을 규칙으로 둔다. `.venv`가 lock과 어긋나도(예: 누가 `uv sync --extra dev`만 해서 extra가 지워진 경우) 이 줄은 동기화 없이 돈다. 의도(분봉 크론에서 lock 동기화 비용 회피)가 있다면 주석으로 남긴다.
```diff
-... nice -n 15 .venv/bin/python -m scalp_it.cli_intraday --universe-top 1400 --pages 6 ...
+... nice -n 15 uv run --extra pg scalp-intraday --universe-top 1400 --pages 6 ...
```

### C-05 · Low · 신뢰도 high — `docs/guide.md` 운영 수치가 낡았다
- **위치**: `docs/guide.md:109`("45종목"; 운영은 `--universe-size 12` + 장중 스캔), `docs/guide.md:120`("v0.7.0"; 핀은 `krx-quant-core[db]==0.9.0`)
- **diff**: 두 줄을 고치거나, 운영표를 지우고 `ARCHITECTURE.md`로 링크한다. 이 PR은 README에서 guide.md 설명을 "운영표는 옛 내용"으로 바꿨다.

### C-06 · Low · 신뢰도 high — 에이전트 규칙의 낡은 문구 (이 PR에서 수정)
- **위치**: 구 `CLAUDE.md:3`("전진 최종 판정 9/9" — 실제 `FINAL.lock` 10건), `:22`("CI 테스트가 없어서" — `.github/workflows/ci.yml`이 push·PR마다 `pytest -q`)
- **조치**: `AGENTS.md`로 옮기면서 고쳤다. `CLAUDE.md`는 `AGENTS.md` 심볼릭 링크다.

### C-07 · 참고 — `score/provider.py`의 Anthropic 경로는 A-20과 같다(Batch API 의무 위반, 크론에서는 꺼짐).

## 4. 데드 코드 및 의존성 클린업

방법: `src/`의 최상위 `def`/`class` 499개와 메서드 이름별로 `src/ scripts/ tests/ deploy/ pyproject.toml`의 단어 단위 출현 수를 셌다(정의 줄 포함).
"src 1회 = 정의뿐"인 것만 후보로 뽑고, 하나씩 Grep으로 다시 확인했다. 한 줄 import와 괄호 import를 이름별로 대조했지만
**확인된 미사용 import는 없다**(ruff F401에 맡긴다).

### D1 — Medium · 확신 높음 — `openpyxl` 의존성을 어디서도 쓰지 않는다
`pyproject.toml:17`
```toml
    "openpyxl>=3.1",
```
`src/ scripts/ tests/` 어디에도 `import openpyxl`, `read_excel`, `to_excel`, `xlsx`가 없다. 설치 시간과 의존성 표면만 늘린다.
```diff
-    "openpyxl>=3.1",
```
(제거한 뒤 `uv lock`과 전체 테스트를 돌린다.)

### D2 — Low · 확신 높음 — `load_earnings`는 어디서도 호출하지 않는다
`src/scalp_it/adapters/db.py:96-114`
```python
def load_earnings(conn: Any) -> pd.DataFrame:
    """``earnings`` 에서 PEAD 시그널 원자료를 읽는다.
```
src·scripts·tests·deploy 전체에서 정의 1회만 나온다(PEAD 연구의 잔재). `_EARNINGS_COLUMNS`(`:96`)와 함께 지운다.

### D3 — Low · 확신 높음 — `load_daily_bars_raw`는 호출부가 없고 정적 규칙 예외 목록에만 남아 있다
`src/scalp_it/adapters/db.py:80-93`, `tests/test_regular_session.py:276`
```python
("adapters/db.py", "load_daily_bars_raw"), # 기존 연구 재현용. 독스트링에 base_prices 를 쓰라고 적었다
```
애프터마켓 함정(2026-09-14~) 정적 규칙에서 `daily_bars` 종가 직접 SELECT를 허용하는 예외 항목이다. 실제로 부르는 곳이 없다.
함수와 예외 항목을 함께 지우면 오염된 종가를 읽는 정문 밖 경로가 하나 사라진다.

### D4 — Low · 확신 높음 — `news/dedupe.py`와 `news/hotness.py`는 테스트에서만 쓰는 모듈이다
`src/scalp_it/news/dedupe.py`(`cluster_duplicates` 등), `src/scalp_it/news/hotness.py`(`daily_counts:27`, `rank_daily:120`)
두 모듈을 import하는 곳은 `tests/test_news_dedupe.py`와 hotness 테스트뿐이다. 스윙 시절 뉴스 파이프라인이고, 핫함 값은 지금
quant-airflow DB(`adapters/news_db.py:65-116`)에서 읽는다. 모듈과 테스트를 함께 지우거나 `legacy`로 표시한다.

### D5 — Low · 확신 높음 — `news/store.py`의 쓰기 함수 3개는 테스트 전용이다
`src/scalp_it/news/store.py:73` `upsert_articles`, `:90` `upsert_article_codes`, `:105` `replace_daily_news`
src·scripts에 호출부가 없다(tests만 각각 4·3·8회). 뉴스 적재가 quant-airflow로 옮겨 간 뒤 남은 경로다.

### D6 — Low · 확신 높음 — 그 밖의 테스트 전용 최상위 함수
- `src/scalp_it/universe.py:711` `stale_sectors`(tests 4), `:897` `ipo_day_avoid`(tests 4)
- `src/scalp_it/dart/classify.py:77` `classify_frame`(tests 4)
- `src/scalp_it/intraday/features.py:150` `intraday_features`(tests 13). 스크립트도 import하지 않는다.

라이브·크론 경로에서 부르지 않는다. 지우기 전에 docs/research에 "재현용"으로 남아 있는지 확인한다(사전등록 재현 근거일 수 있다).

### D7 — Low · 확신 높음 — `scalp-dart-layers` 엔트리포인트는 크론·스크립트·테스트 어디서도 쓰지 않는다
`pyproject.toml:39`, `src/scalp_it/cli_dart_layers.py`
```toml
scalp-dart-layers = "scalp_it.cli_dart_layers:main"
```
다른 스윙 시절 엔트리포인트(`scalp-baseline`, `scalp-score`, `scalp-layers`, `scalp-today`, `scalp-watch`, `scalp-closebet`, `scalp-cbet-watch`)도
크론에는 없지만 테스트는 있다. `scalp-dart-layers`만 테스트도 없어서 깨져도 알 수 없다. 지우거나 스모크 테스트를 하나 붙인다.

### D8 — Low · 확신 높음 — 테스트 전용 메서드
- `src/scalp_it/adapters/kiwoom_order.py:402` `KiwoomOrderClient.current_price`
- `src/scalp_it/market_regime.py:97` `leader_healthy`
- `src/scalp_it/journal.py:91` `to_json`
- `src/scalp_it/realtime/tiger_shadow.py:75` `TigerShadow.pending_count`

모두 tests에서만 부른다. 실해는 없다. `current_price`는 주문 클라이언트에 있으므로 쓰지 않는다면 지워서 표면을 줄인다.

### D9 — Low · 확신 중 — `scikit-learn`은 레거시 모델 2개만 쓰는데 기본 의존성이다
`pyproject.toml:16`, 사용처 `src/scalp_it/model/baseline.py:7`, `src/scalp_it/model/layered.py:18`(+ 스크립트 1개)
라이브 감지기·수집 크론은 sklearn을 import하지 않는다. `optional-dependencies`의 `research` extra로 옮기면 운영 venv가 가벼워진다
(CLAUDE.md 경고대로 `uv sync`는 주지 않은 extra를 지우므로 크론 실행줄도 함께 점검해야 한다).
```diff
 dependencies = [
     ...
-    "scikit-learn>=1.3",
 ...
 [project.optional-dependencies]
+research = ["scikit-learn>=1.3"]
```

---

## 5. 실행 가능한 패치 로드맵

각 항목의 수정 전/후 diff는 위 1~4절의 같은 ID에 있다. 라이브 경로를 고치는 PR은 하나씩 작게 내고, 머지한 것은 다음 평일 07:50에 라이브가 된다는 점을 기억한다.
중복: P2는 A-06과, P17은 A-14와 같은 문제라 로드맵에서는 앞 ID로 묶는다. P1·A-09·A-10은 같은 함수(`_write_spool`/`_try`)를 고치므로 한 PR로 묶는다.

### Critical
없음.

### High — 다음 장 전에 (수집 손실·주문 정합성)

| 순서 | ID | 위치 | 수정 요지 | 묶음 PR | 검증 |
|---|---|---|---|---|---|
| 1 | A-01 | `src/scalp_it/cli_pair_detect.py:1502`, `adapters/kiwoom.py:284` | 보조 키 토큰 실패를 잡아 단일 키로 강등. `issue_token`에 HTTP 상태 검사 | `fix(realtime): degrade gracefully on optional key/REST failures` | 토큰 발급이 예외를 내는 목 테스트 |
| 2 | A-02 | `src/scalp_it/cli_pair_detect.py:1337` | `except (KiwoomError, httpx.HTTPError, ValueError, KeyError)` | 위와 같은 PR | 잔고조회 timeout 목 → 실행기만 `None` |
| 3 | A-06 (+P2·P10) | `src/scalp_it/adapters/db.py:42`, `realtime/collector.py:784` | `connect_timeout`·keepalive·`statement_timeout`, flush를 `asyncio.to_thread`로(버퍼 스왑 후) | `fix(realtime): bound DB calls and move flush off the event loop` | `test_realtime_collector.py`·`test_collector_reconnect.py`, env DSN 경로 포함 |
| 4 | P1 (+A-09·A-10) | `src/scalp_it/realtime/collector.py:820-858, 891-913` | 스풀 append+커서, `os.replace` 원자 쓰기, 깨진 줄만 버리기, 결정적 오류는 bisect 격리 | `fix(realtime): make the spool append-only and crash-safe` | 스풀 복구·중복 없음 테스트 |
| 5 | A-03 | `src/scalp_it/realtime/collector.py:591-607, 747` | 정상 close도 끊김으로 기록하고 백오프, `SYSTEM`·비0 `return_code` 로그 | `fix(realtime): back off and log on server-side close` | 목 WS가 정상 close → backoff·reconnects 증가 |
| 6 | A-04 | `src/scalp_it/realtime/collector.py:659-668, 747` | 장중 REG/REMOVE 응답의 `return_code` 확인, 거절 시 `have` 되돌림 | 위와 같은 PR | 거절 응답 목 → `rejected_codes`에 기록 |
| 7 | A-05 | `src/scalp_it/realtime/pair_detector.py:1343`, `order_executor.py:194` | 구간 경계마다 새 틱으로 올리고 상한가로 cap. 규칙은 krx-quant-core(`snap_up`)에 둔다 | 코어 PR → 핀 갱신 → `fix(detector): snap entry to tick grid and cap at limit-up` | 1,999·4,999·상한가−1틱 경계 테스트 |
| 8 | P3 | `src/scalp_it/realtime/order_executor.py:491` | 실조회를 종목당 최소 간격으로 제한하거나 스레드로. **`--confirm-real` 재개 전 필수** | `fix(executor): throttle live fill polling` | 틱 폭주 목 → 조회 횟수 상한 |

### Medium — 이번 주 안에

| ID | 위치 | 수정 요지 |
|---|---|---|
| A-07 | `src/scalp_it/adapters/kiwoom_order.py:481` | 잔고조회 timeout 30초 → 3초, REST·Discord 전송을 루프 밖으로 |
| A-08 | `src/scalp_it/cli_pair_detect.py:1533-1563` | try를 틱 단위로 좁히고 traceback 남김 |
| A-11 | `src/scalp_it/realtime/collector.py:649-668` | `add_codes`/`remove_codes`에 `asyncio.Lock` |
| A-12 | `scripts/pair_detect_daily.sh:23`, `deploy/crontab.simnode` | `.env` 로더를 `set -a; . …; set +a`로 통일, `| xargs)` 금지 정적 테스트 |
| A-13 | `src/scalp_it/realtime/collector.py:480` 외 | 라이브 로그에 타임스탬프, 예외에 traceback |
| P4·P5 | `src/scalp_it/realtime/tiger_shadow.py:57-58, 121-135` | 30초 창 deque로 잘라내기, 분위는 `np.quantile`. 리플레이 패리티 테스트 |
| P6 | `src/scalp_it/realtime/collector.py:752-761`, `cli_pair_detect.py:1535` | 파싱 결과를 `on_frame`에 넘겨 이중 파싱 제거 |
| P7 | `src/scalp_it/realtime/pair_detector.py:1041-1043` | 상한가 근접 판정 뒤에 서지 수익률 계산 |
| P8 | `src/scalp_it/realtime/pair_detector.py:944-952, 720-724` | 벽·매도 이력을 실제 창 길이로 자르기 |
| P11 | `src/scalp_it/cli_pair_detect.py:895-907, 548-591` | 장중 DB 조회를 `to_thread`로, 연결 닫기 |
| P13·P14 | `scripts/filter_counterfactual.py:124-160`, `scripts/news_judge_shadow.py:234` | (종목, 날짜) 단위 일괄 조회·캐시 |
| D1 | `pyproject.toml:17` | `openpyxl` 제거 → `uv lock` → 전체 테스트 |
| C-01·C-02 | `scripts/pair_detect_daily.sh:159-162,186`, `scripts/README.md` | 주석·색인을 실제와 맞춤 |

### Low — 정리할 때

A-14(PING 태스크 참조), A-15(죽은 소켓 정리), A-16(`dry_run` PING 오인), A-17(`cli_tick` 종료 통계), A-18(빌린 커넥션 rollback),
A-19(`.gitignore` 보강), A-20(LLM 채점 Batch API 전환·기동 데드라인), A-21(호스트 TZ 단언), P9(`limit_up` 캐시), P12(sqlite `closing`),
P15(헬스체크 쿼리 합치기), P16(그림자 sink 파일 핸들 유지), P18(RL 큐 상한), D2~D9(미사용·테스트 전용 코드 정리, 사전등록 재현 근거인지 먼저 확인),
C-03~C-05(패키지 설명·크론 `uv run`·guide.md 수치).

### 재발 방지 장치 (전역 규칙 "원인을 고치고 검사를 남긴다")
- 진입가·주문가가 호가 단위에 있고 상한가를 넘지 않는다는 속성 테스트(A-05).
- 라이브 셸·크론에 `| xargs)` `.env` 로더가 없다는 정적 테스트(A-12).
- `scripts/README.md`가 가리키는 파일이 실제로 있다는 정적 테스트(C-02).
- 이벤트 루프 안 동기 I/O를 찾는 리뷰 체크(A-06·A-07·P1·P10·P11) — `AGENTS.md` 검증 체크리스트에 한 줄 추가를 권한다.

## 부록: 확인했지만 문제가 아니었던 것 (오탐 방지)

- `risk_guard._observe_date`(`risk_guard.py:511-528`)는 날짜가 바뀌면 포지션과 집계를 리셋한다. 일 경계 오염 없음.
- `pair_detector.on_quote`(`pair_detector.py:661-671`)는 bid1이 0이나 None이면 갱신하지 않는다. 진입가 0에 따른 ZeroDivision 경로 없음.
- DualKey 스풀은 `a/`와 `b/` 하위 폴더로 분리돼 있다(`cli_pair_detect.py:1570,1578`). 두 인스턴스가 서로 덮어쓰지 않는다.
- 로그에 토큰이나 계좌번호가 찍히지 않는다. `masked_account`, `HttpProvider.__repr__`, `KiwoomError` 메시지는 키를 빼고 응답 키 이름만 출력한다.
- `scripts/_envload.py`는 `setdefault`라 기존 환경을 덮지 않는다. `_bad_days.record_auto`는 tmp 파일과 `replace`로 원자적으로 쓴다(`promote`는 비원자적이지만 사람이 수동으로 돌리는 경로라 제외).
- `PairDetector`의 `_prices/_flows/_big/_sells/_wall` deque는 틱이 올 때 `history`(240초)로 잘리므로 무한히 자라지 않는다. 다만 창보다 길게 남는다(P8).
  `drain_*` 큐 3개는 틱마다 `_drain_*`으로 비워진다(`cli_pair_detect.py:1558-1560`).
- `insert_ticks/quotes/quote_events/vi_events`는 `pg_write`의 `execute_values`로 배치 처리한다(N+1 아님).
- `quote_events` 버퍼는 `_QEVENT_BUF_CAP=200_000`으로 상한이 있다. 틱·호가·VI 버퍼에는 상한이 없지만 대신 스풀로 보존한다(P1은 그 비용 문제다).
- `ShadowWorker`는 별도 스레드이고 큐에 상한이 있다. `RiskGuard.on_tick`과 `OrderExecutor.on_tick`은 열린 포지션 수(수 개)에 비례할 뿐이다.
- src의 `iterrows`(`cli_watch`, `cli_cbet_watch`, `report/cards`, `dart/store`, `score/batch`)는 후보 수십 건이나 오프라인 경로라 핫패스가 아니다.
