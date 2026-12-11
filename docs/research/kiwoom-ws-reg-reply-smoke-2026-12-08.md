# 키움 WebSocket 장중 REG·REMOVE 응답 실서버 스모크 (2026-12-08)

이슈 [#28](https://github.com/younghwan91/scalp-it/issues/28)(AUDIT A-04 나머지)의 전제 확인이다. 장중 추가 REG 의
응답을 어느 배치와 짝지을 수 있는지 실서버에서 본다.

## 조건

- 2026-12-08 00:14~00:15 KST, **장외**. 라이브 App key, 라이브 프로세스 없음(세션 충돌 없음).
- 한 커넥션에서 LOGIN 뒤 요청을 **4초 간격으로 하나씩** 보내고 각 응답을 기록했다. 토큰은 가렸다.

## 응답 원문 (발췌)

```text
>> LOGIN  {"trnm": "LOGIN", "token": "<redacted>"}
<< LOGIN  {"trnm":"LOGIN","return_code":0,"return_msg":"","sor_yn":"Y"}
>> REG    {"trnm": "REG", "grp_no": "1", "refresh": "1", "data": [{"item": ["005930", "000660"], "type": ["0B", "0D"]}]}
<< REG    {"trnm":"REG","return_code":0,"return_msg":""}
>> REG    {"trnm": "REG", "grp_no": "1", "refresh": "1", "data": [{"item": ["005930"], "type": ["ZZ"]}]}
<< REG    {"trnm":"REG","return_code":305005,"return_msg":"사용하지 않은 실시간 타입이 포함되어 있어서 실시간 등록에 실패했습니다. (사용하지 않는 실시간 타입=ZZ)"}
>> REMOVE {"trnm": "REMOVE", "grp_no": "1", "refresh": "0", "data": [{"item": ["068270"], "type": ["0B", "0D"]}]}
<< REMOVE {"trnm":"REMOVE","return_code":0,"return_msg":""}
```

## 결과

| 요청 | return_code |
|---|---|
| REG 정상 종목(grp 1, 이어서 추가 1종목) | 0 |
| REG 없는 종목 `999999` | 0 |
| REG 형식이 틀린 종목 `ABC` | 0 |
| REG 60종목 × 2 type = 120건(`REG_LIMIT` 100 초과) | 0 |
| REG 없는 실시간 type `ZZ` | **305005** |
| REMOVE 등록된 종목 / 등록 안 된 종목 | 0 / 0 |
| REG grp 2 | 0 |
| REMOVE grp 1 전부 | 0 |

- 응답 모양은 `{"trnm":"REG"|"REMOVE","return_code":<int>,"return_msg":"..."}` 뿐이다. **`grp_no`도 종목 목록도 없다.**
  LOGIN 응답에만 `sor_yn`이 더 붙는다.
- 응답은 요청마다 하나씩, 약 0.1초 안에, 다음 요청을 보내기 전에 왔다. 순서는 요청 순서와 같았다.
- 관찰한 거절은 type 수준(305005) 하나뿐이다.

## 보장되는 것과 아닌 것

- 확인됨: 요청 하나에 응답 하나, 보낸 순서대로. 그래서 커넥션별 FIFO로 짝지을 수 있다.
- 확인 안 됨: 연달아 보낸 요청(응답을 기다리지 않고 send를 겹친 경우)의 순서. 장중 추가는 `_sub_lock`으로 직렬화되지만
  응답을 기다리지는 않으므로, 순서가 뒤바뀌면 짝이 어긋날 수 있다.
- 확인 안 됨: **장중** 등록 한도 초과 동작. 장외에는 120건도 0으로 받았다. 장중에 한도를 넘기면 거절(rc≠0)이 오는지,
  조용히 일부만 등록되는지는 모른다. 그래서 `plan_additions`의 자리 계산(`REG_LIMIT`)은 그대로 둔다.

## 운영 결론

- **키움은 없는 종목·형식이 틀린 종목도 `return_code=0`으로 받는다.** 잘못된 구독은 REG 거절로 드러나지 않는다.
  드러나는 방식은 침묵(그 종목의 REAL 프레임이 오지 않음)이다. 구독 건전성은 종목별 틱 도착으로 봐야 한다.
- 응답 짝짓기가 잡는 것은 type 수준·서버 거절뿐이다. 그래도 그런 거절이 오면 해당 배치를 구독 목록에서 되돌려야
  커버리지 집계가 거짓 음성이 되지 않는다.

## 코드 반영

`src/scalp_it/realtime/collector.py`:

- 장중 `add_codes`·`remove_codes`가 send 직전에 `(trnm, 배치)`를 grp별 대기열(`_pending_replies`, 상한 64)에 올린다.
  핸드셰이크 REG는 `_recv_reply`로 받으므로 올리지 않는다. send가 실패하면 그 항목을 지운다.
- `_handle_control`이 REG·REMOVE 응답마다 같은 trnm의 가장 오래된 대기 항목을 꺼낸다.
  REG 거절이면 그 배치를 `have`·`added_codes`에서 빼고 `rejected_codes`에 넣는다. REMOVE 거절은 로그와 카운터만 남긴다.
  짝 없는 응답은 로그만 남기고 아무것도 바꾸지 않는다.
- 재연결·소켓 정리 때 그 grp의 대기열을 비운다. 끊긴 소켓에 보낸 요청의 응답은 오지 않는다.
