"""``scalp_it.journal`` 문장 조립의 정확한 출력 — 빈 입력·누락 필드·형식 경계.

기존 ``test_pair_journal.py`` 는 "단어가 들어 있나" 를 본다. 여기서는 분기마다 정확한 문자열과
정렬·상한(그림자 10건)을 고정한다.
"""

from __future__ import annotations

from scalp_it.journal import JournalEntry, build_entries, render_journal, why_entered, why_exited

# ------------------------------------------------------------------ why_entered


def test_why_entered_with_nothing_uses_placeholders():
    assert why_entered({}) == "대장 급등 — 대장 대장, 같은 섹터 후속주 후속주 매수"


def test_why_entered_legacy_surge_formats_percent():
    text = why_entered({"leader": "100000", "follower": "200000", "leader_surge": 0.021})
    assert text == "대장 서지 +2.10% — 대장 100000, 같은 섹터 후속주 200000 매수"


def test_why_entered_unknown_trigger_falls_back_to_surge_path():
    assert why_entered({"trigger": "mystery"}).startswith("대장 급등 — ")


def test_why_entered_full_record_exact():
    alert = {"leader_name": "A", "follower_name": "B", "trigger": "touch", "sector": "S",
             "fol_rank": 1, "buy_ratio": 0.62, "lock_krw": 2.34e9}
    assert why_entered(alert) == (
        "대장이 상한가에 닿는 순간(상한가터치) — 대장 A, 같은 섹터 후속주 B 매수"
        " (섹터 S 등락률 1위) · 후속 매수체결비율 62% · 대장 상한가 매수벽 23.4억"
    )


def test_why_entered_rank_without_sector():
    assert why_entered({"fol_rank": 3}).endswith("매수 (같은 섹터 등락률 3위)")


def test_why_entered_skips_invalid_numbers():
    base = why_entered({})
    # 음수 비율(미측정 −1)·문자열 비율·0 매수벽·0 순위는 덧붙이지 않는다.
    assert why_entered({"buy_ratio": -1}) == base
    assert why_entered({"buy_ratio": "0.5"}) == base
    assert why_entered({"lock_krw": 0}) == base
    assert why_entered({"fol_rank": 0}) == base


def test_why_entered_zero_buy_ratio_is_shown():
    assert why_entered({"buy_ratio": 0.0}).endswith("· 후속 매수체결비율 0%")


# ------------------------------------------------------------------ why_exited


def test_why_exited_missing_reason():
    assert why_exited({}) == "사유 미기록"
    assert why_exited({"exit_reason": None}) == "사유 미기록"
    assert why_exited({"exit_reason": "   "}) == "사유 미기록"


def test_why_exited_unknown_reason_is_echoed():
    assert why_exited({"exit_reason": "이상청산"}) == "이상청산 으로 청산"


def test_why_exited_appends_mae_mfe_only_when_both_present():
    full = why_exited({"exit_reason": "익절", "mae": -0.001, "mfe": 0.02})
    assert full == "후속주 탄력이 목표에 닿아 수익 실현 · 최대순행 +2.00% / 최대역행 -0.10%"
    assert why_exited({"exit_reason": "익절", "mfe": 0.02}) == "후속주 탄력이 목표에 닿아 수익 실현"


# ------------------------------------------------------------------ build_entries


def test_build_entries_empty():
    assert build_entries([], []) == []
    assert build_entries([], [], notices=None) == []


def test_build_entries_ignores_non_close_events():
    alert = {"ts": "10:00:00", "follower": "200000"}
    partial = {"event": "partial", "alert_ts": "10:00:00", "follower": "200000",
               "exit_reason": "익절"}
    [e] = build_entries([alert], [partial])
    assert e.exit_reason == "미청산"
    assert e.why_exit == "아직 청산되지 않음"


def test_build_entries_matches_on_ts_when_alert_ts_missing():
    alert = {"ts": "10:00:00", "follower": "200000"}
    close = {"ts": "10:00:00", "follower": "200000", "exit_reason": "손절", "pnl_krw": -300.0}
    [e] = build_entries([alert], [close])
    assert e.exit_reason == "손절" and e.pnl_krw == -300.0


def test_build_entries_close_without_reason_is_marked_open():
    alert = {"ts": "10:00:00", "follower": "200000"}
    close = {"alert_ts": "10:00:00", "follower": "200000", "event": "close"}
    [e] = build_entries([alert], [close])
    assert e.exit_reason == "미청산"
    assert e.why_exit == "사유 미기록"


def test_build_entries_notice_parsing_and_skips():
    notices = [
        {"notice": "짝꿍 필터배제(spread)  대장(100000) → 후속(200000)"},   # 시각 없음
        {"notice": "관계없는 문장"},
        {"notice": ""},
        "not-a-dict",
    ]
    [e] = build_entries([], [], notices=notices)
    assert e.ts == ""
    assert (e.leader, e.leader_name, e.follower, e.follower_name) == ("100000", "대장", "200000", "후속")
    assert e.exit_reason == "배제"
    assert e.why_entry == "방아쇠는 통과했으나 spread 필터에 걸려 진입하지 않음"


# ------------------------------------------------------------------ render_journal


def _e(ts, fol, pnl_krw, *, blocked=False, reason="익절"):
    return JournalEntry(ts=ts, leader="100000", leader_name="", follower=fol, follower_name="",
                        why_entry="진입", why_exit="청산", exit_reason=reason,
                        blocked=blocked, pnl_krw=pnl_krw)


def test_render_journal_empty_day_exact():
    assert render_journal([], day="2026-12-01") == (
        "# 매매일지 2026-12-01\n\n"
        "진입 **0건**. 만쥬 방아쇠(대장 상한가)는 하루 2~3건짜리 희소 이벤트라 신호가 없는 날은 정상이다.\n"
    )


def test_render_journal_summary_and_order_by_abs_pnl():
    out = render_journal([_e("t1", "F_SMALL", -200.0), _e("t2", "F_BIG", 1_500.0),
                          _e("t3", "F_NONE", None)], day="2026-12-01", note="메모")
    assert "**시황**" not in out
    assert "\n메모\n" in out
    assert "진입 **3건** · 승 1 · 누적 +1,300원" in out
    big = out.index("## t2  F_BIG  +1,500원")
    small = out.index("## t1  F_SMALL  -200원")
    none = out.index("## t3  F_NONE  —")
    assert big < small < none


def test_render_journal_shadows_are_capped_at_ten_and_not_traded():
    shadows = [_e(f"s{i:02d}", f"F{i:02d}", -100.0 * i, blocked=True, reason="손절")
               for i in range(1, 13)]
    out = render_journal(shadows, day="2026-12-01")
    assert "진입 **0건**" in out                      # 그림자는 매매가 아니다
    assert "## 안 샀지만 기록 12건" in out
    assert "샀다면 승 0 · 합계 -7,800원." in out       # −100×(1+…+12) = −7,800
    # |손익| 큰 10건만: F12…F03. F01·F02 는 잘린다.
    assert "F12" in out and "F03" in out
    assert "F02" not in out and "F01" not in out


def test_render_journal_skipped_section():
    out = render_journal([_e("09:10:00", "200000", None, reason="배제")], day="2026-12-01")
    assert "진입 **0건**" in out
    assert "## 배제된 신호 1건" in out
    assert "- 09:10:00 200000 — 진입" in out
