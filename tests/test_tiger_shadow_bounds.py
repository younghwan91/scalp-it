"""TigerShadow 메모리·정렬 상한(#29, AUDIT P4·P5) — 판정은 예전 구현과 비트 단위로 같아야 한다.

예전 `_finalize`·`_threshold` 를 아래에 그대로 베껴 둔 참조 구현(`_OldShadow`)과 같은 합성 하루를 돌려
emit 된 사건, 결정 행 dstr30(체결강도 30초 전 조회 결과), 분위 문턱을 `repr` 로 비교한다.
"""
import math
import random
from bisect import bisect_right
from collections import Counter
from datetime import datetime, timedelta

import numpy as np

from scalp_it.realtime import tiger_shadow as TS
from scalp_it.realtime.tiger_shadow import TigerShadow


class _OldShadow(TigerShadow):
    """2d7e5c2 의 구현 그대로: 체결강도 이력을 자르지 않고, 매분 전체를 sorted() 한다."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self._dstr_rows: list[float] = []

    def _threshold(self, sec: int) -> float:
        if sec < TS.WARMUP_SEC:
            return self.prev_q if self.prev_q is not None else float("inf")
        minute = sec // 60
        if minute != self._q_minute:
            self._q_minute = minute
            vals = sorted(self._dstr_rows)
            if len(vals) >= self.min_rows:
                k = TS.Q_SIG * (len(vals) - 1)
                lo = int(k)
                hi = min(lo + 1, len(vals) - 1)
                self._q_value = vals[lo] + (vals[hi] - vals[lo]) * (k - lo)
            else:
                self._q_value = float("inf")
        return self._q_value

    def _finalize(self, code, st) -> None:   # 예전 본문 그대로
        s = st.sec
        if st.strength == st.strength:
            st.st_secs.append(s)
            st.st_vals.append(st.strength)
        st.flow.append((s, st.buyval, st.sellval))
        while st.flow and st.flow[0][0] < s - 2:
            st.flow.popleft()
        while st.buys and st.buys[0][0] < s - 9:
            st.buys.popleft()

        p = st.pending
        if p is not None:
            if p.get("P") is None:
                if s >= p["j"]:
                    if st.bid > 0 and st.bidqty1 == st.bidqty1:
                        p.update(P=st.bid, Qa=st.bidqty1, peak=st.strength, tick=TS._tick(st.bid))
                        self._emit(event="order", code=code, sec=s, price=st.bid, queue_ahead=st.bidqty1)
                    else:
                        st.pending = None
            else:
                P = p["P"]
                p["cum"] += sum(q for px, q in st.sells_at if px == P)
                if st.min_px < P or p["cum"] >= p["Qa"] + 1:
                    st.open = {"P": P, "e": s, "peak": st.strength, "stop": P - TS.STOP_TICKS * p["tick"]}
                    st.pending = None
                    self._emit(event="fill", code=code, sec=s, price=P)
                else:
                    if st.strength == st.strength:
                        p["peak"] = st.strength if p["peak"] != p["peak"] else max(p["peak"], st.strength)
                    if st.strength <= p["peak"] - TS.SDROP or s >= p["j"] + TS.CANCEL_SECS:
                        st.pending = None
                        st.free = p["j"] + TS.CANCEL_SECS + 1   # 2026-12-25 엔진에 맞춘 규칙 변경만 반영
                        self._emit(event="cancel", code=code, sec=s, price=P)
        o = st.open
        if o is not None and s > o["e"]:
            reason = None
            if st.bid <= o["stop"]:
                reason = "손절"
            elif st.strength == st.strength:
                o["peak"] = st.strength if o["peak"] != o["peak"] else max(o["peak"], st.strength)
                if st.strength <= o["peak"] - TS.SDROP:
                    reason = "불꺼짐"
            if reason:
                self._emit(event="close", code=code, sec=s, entry=o["P"], exit=st.bid, reason=reason,
                           hold=s - o["e"], ret=st.bid / o["P"] - 1 - TS.COST)
                st.open = None
                st.free = s + 1

        if not (st.n_tr > 0 and TS.ENTRY_LO <= s <= TS.ENTRY_HI and st.last >= TS.MIN_PRICE and st.ask > st.bid > 0):
            return
        if self._rank(code) > self.top_n:
            return
        i = bisect_right(st.st_secs, s - 30)
        ago = st.st_vals[i - 1] if i else float("nan")
        dstr30 = st.strength - ago
        if dstr30 == dstr30:  # noqa: PLR0124
            self._dstr_rows.append(dstr30)
        if st.pending is not None or st.open is not None or s < st.free:
            return
        buy3 = sum(b for _, b, _ in st.flow)
        sell3 = sum(x for _, _, x in st.flow)
        same = max(Counter(v for _, v in st.buys).values(), default=0)
        if dstr30 == dstr30 and dstr30 >= self._threshold(s) and same >= TS.SAME_SIZE_MIN and buy3 > sell3:  # noqa: PLR0124
            st.pending = {"j": s + 1, "cum": 0.0, "P": None}
            self._emit(event="signal", code=code, sec=s, dstr30=dstr30, same_size=same)


class _NewRecording(TigerShadow):
    """새 구현 + 결정 행 dstr30 을 입력 순서대로 기록(예전 `_dstr_rows` 와 비교용)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.rows: list[float] = []

    def _add_dstr(self, v: float) -> None:
        self.rows.append(v)
        super()._add_dstr(v)


# 그림자는 벽시계 시:분:초만 본다(naive).
T_OPEN = datetime(2026, 9, 16, 9, 0, 0)  # noqa: DTZ001
# (코드, 초당 활동 확률) — 촘촘한 종목과 30초 넘게 비는 성긴 종목을 섞는다.
CODES = [("A00001", 0.9), ("A00002", 0.6), ("A00003", 0.3), ("A00004", 0.03)]


def _day_events(seed: int, last_sec: int = 22_800):
    """09:00~15:20 합성 하루. 종목별 시각은 단조 증가(소켓 프레임 순서). 결정적(seed 고정)."""
    rng = random.Random(seed)
    px = {c: 10_000 + 10 * rng.randint(-50, 50) for c, _ in CODES}
    stg = {c: 100.0 + rng.uniform(-5, 5) for c, _ in CODES}
    for sec in range(last_sec):
        ts = T_OPEN + timedelta(seconds=sec)
        for code, p in CODES:
            if rng.random() >= p:
                continue
            px[code] = max(1_000, px[code] + 10 * rng.choice((-1, 0, 0, 1)))
            r = rng.random()
            stg[code] += rng.uniform(4, 9) if r < 0.01 else (-rng.uniform(1, 3) if r < 0.02 else rng.gauss(0, 0.3))
            bid, ask = px[code] - 10, px[code]
            if rng.random() < 0.5:
                yield ("q", code, ts, {"bid1": bid, "ask1": ask, "bidqty1": rng.choice((0, 3, 5, 50, 500))})
            for _ in range(rng.randint(1, 4)):
                side = rng.choice((1, 1, -1, None))
                trade_px = bid if side == -1 else ask
                strength = None if rng.random() < 0.05 else round(stg[code], 2)
                yield ("t", code, ts, {"price": trade_px, "volume": rng.choice((7, 7, 7, 1, 2, 5, 10, 13)),
                                       "side": side, "strength": strength, "best_bid": bid, "best_ask": ask})


def _feed(shadow, ev):
    kind, code, ts, kw = ev
    if kind == "q":
        shadow.on_quote(code, ts, **kw)
    else:
        price = kw.pop("price")
        shadow.on_tick(code, ts, price, **kw)
        kw["price"] = price


def _pair(min_rows=200, prev_q=2.0):
    new_log: list[dict] = []
    old_log: list[dict] = []
    new = _NewRecording(prev_quantile=prev_q, top_n=30, sink=new_log.append, min_quantile_rows=min_rows)
    old = _OldShadow(prev_quantile=prev_q, top_n=30, sink=old_log.append, min_quantile_rows=min_rows)
    return new, new_log, old, old_log


def test_long_day_identical_to_old_and_history_bounded():
    new, new_log, old, old_log = _pair()
    max_hist = 0
    for n, ev in enumerate(_day_events(seed=29)):
        _feed(new, ev)
        _feed(old, ev)
        if n % 97 == 0:
            max_hist = max(max_hist, *(len(c.st_secs) for c in new.codes.values()))
    new.flush()
    old.flush()

    # 판정 동일: 사건 로그·결정 행 dstr30(30초 전 체결강도 조회 결과) 전부 repr 까지 같다.
    assert repr(new_log) == repr(old_log)
    assert repr(new.rows) == repr(old._dstr_rows)
    assert repr(new._q_value) == repr(old._q_value)
    kinds = Counter(x["event"] for x in new_log)
    assert kinds["signal"] > 0, kinds                     # 비교가 빈 로그끼리가 아니다
    assert len(new.rows) > 1_000

    # 상한: 30초 창(s−29..s) + 창 밖 마지막 1개 = 31.
    for c in new.codes.values():
        assert len(c.st_secs) == len(c.st_vals) <= 31
    assert max_hist <= 31
    assert max(len(c.st_secs) for c in old.codes.values()) > 10_000   # 예전엔 하루 종일 자랐다


def test_quantile_identical_to_old_sorted_formula():
    rng = random.Random(5)
    pool = [0.0, -0.0, 1.5, -1.5, float("inf"), float("-inf")]
    s = TigerShadow(prev_quantile=None, sink=lambda _: None, min_quantile_rows=50)
    allv: list[float] = []
    sec = TS.WARMUP_SEC
    for minute in range(400):
        for _ in range(rng.randint(0, 120)):
            v = rng.choice(pool) if rng.random() < 0.05 else round(rng.gauss(0, 3), rng.choice((1, 6, 12)))
            allv.append(v)
            s._add_dstr(v)
        got = s._threshold(sec + 60 * minute)
        vals = sorted(allv)
        if len(vals) >= 50:
            k = TS.Q_SIG * (len(vals) - 1)
            lo = int(k)
            hi = min(lo + 1, len(vals) - 1)
            want = vals[lo] + (vals[hi] - vals[lo]) * (k - lo)
        else:
            want = float("inf")
        assert repr(got) == repr(want), minute
        assert repr(s._dstr_sorted) == repr(vals)          # 같은 값(0.0/−0.0)의 순서까지 sorted() 와 같다
        assert s._dstr_new == []


def test_quantile_close_to_replay_engine_np_quantile():
    """리플레이 엔진은 np.quantile(linear) 을 쓴다. 손 수식과 정의가 같아 끝자리 반올림 차이만 있다."""
    rng = random.Random(7)
    s = TigerShadow(prev_quantile=None, sink=lambda _: None, min_quantile_rows=1)
    allv = []
    for _ in range(5_000):
        v = rng.gauss(0, 3)
        allv.append(v)
        s._add_dstr(v)
    got = s._threshold(TS.WARMUP_SEC)
    assert math.isclose(got, float(np.quantile(np.array(allv), TS.Q_SIG)), rel_tol=1e-12, abs_tol=1e-12)


def test_threshold_before_warmup_does_not_touch_rows():
    s = TigerShadow(prev_quantile=3.0, sink=lambda _: None, min_quantile_rows=1)
    s._add_dstr(1.0)
    assert s._threshold(TS.WARMUP_SEC - 1) == 3.0
    assert s._dstr_new == [1.0] and s._dstr_sorted == []
