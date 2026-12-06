"""라이브 데몬 운영 로그의 시각 접두·traceback (AUDIT A-13, 이슈 #32).

``data/pair_detect.log`` 의 끊김·insert 실패·프레임 예외 줄에 시각이 없어 10-02·10-12 사고를
DB 틱 공백에서 거꾸로 추정했다. 접두는 붙이되 본문은 그대로여야 로그를 읽는 스크립트가 깨지지 않는다.
"""

import io
import re
import urllib.error
from datetime import datetime
from pathlib import Path

from scalp_it.realtime.logutil import log_exc, log_line, stamp

FIXED = datetime(2026, 12, 7, 9, 5, 7, 42_999)  # noqa: DTZ001 — KST naive. 42.999ms → .042(버림)
STAMP_RE = re.compile(r"^\d{2}:\d{2}:\d{2}\.\d{3} ")
ROOT = Path(__file__).resolve().parents[1]


def _clock():
    return FIXED


def test_stamp_format_with_fixed_clock():
    assert stamp("[conn1] 끊김: x", now=_clock) == "09:05:07.042 [conn1] 끊김: x"


def test_stamp_pads_milliseconds():
    t = datetime(2026, 12, 7, 15, 0, 0, 5_000)  # noqa: DTZ001
    assert stamp("m", now=lambda: t) == "15:00:00.005 m"


def test_stamp_default_clock_shape():
    assert STAMP_RE.match(stamp("insert 실패(_tick_buf)"))


def test_log_line_writes_stamped_line():
    buf = io.StringIO()
    log_line("[주문] dedup", file=buf, now=_clock)
    assert buf.getvalue() == "09:05:07.042 [주문] dedup\n"


def test_log_line_defaults_to_stdout(capsys):
    log_line("hello")
    out = capsys.readouterr().out
    assert STAMP_RE.match(out) and out.endswith("hello\n")


def test_log_exc_emits_stamped_prefix_and_traceback():
    buf = io.StringIO()
    try:
        raise ValueError("boom")
    except ValueError as exc:
        log_exc(f"[감지][경보] 프레임 처리 중 예외 — 소켓 루프 계속: {exc}", file=buf, now=_clock)
    text = buf.getvalue()
    first, rest = text.split("\n", 1)
    assert first == "09:05:07.042 [감지][경보] 프레임 처리 중 예외 — 소켓 루프 계속: boom"
    assert rest.startswith("Traceback (most recent call last):")
    assert "test_log_exc_emits_stamped_prefix_and_traceback" in rest
    assert rest.rstrip().endswith("ValueError: boom")


def test_log_exc_defaults_to_stderr(capsys):
    try:
        raise RuntimeError("x")
    except RuntimeError:
        log_exc("[경보] p")
    cap = capsys.readouterr()
    assert cap.out == ""
    assert STAMP_RE.match(cap.err) and "RuntimeError: x" in cap.err


def test_log_exc_outside_except_prints_only_prefix():
    buf = io.StringIO()
    log_exc("p", file=buf, now=_clock)
    assert buf.getvalue() == "09:05:07.042 p\n"


# ------------------------------------------------------------------ 배선


def test_collector_default_log_is_timestamped(capsys):
    from scalp_it.realtime.collector import KiwoomRealtimeCollector

    c = KiwoomRealtimeCollector("tok", ["005930"], conn=None, store=False,
                                trade_date=FIXED.date())
    c._log("[conn1] 끊김: closed — 1s 후 재연결·재REG")
    out = capsys.readouterr().out
    assert STAMP_RE.match(out)
    assert out.endswith(" [conn1] 끊김: closed — 1s 후 재연결·재REG\n")


def test_collector_injected_log_is_untouched():
    from scalp_it.realtime.collector import KiwoomRealtimeCollector

    got: list[str] = []
    c = KiwoomRealtimeCollector("tok", ["005930"], conn=None, store=False,
                                trade_date=FIXED.date(), log=got.append)
    c._log("insert 실패")
    assert got == ["insert 실패"]


def test_order_executor_notice_is_timestamped(capsys):
    from scalp_it.cli_pair_detect import build_order_executor, build_parser, resolve_pairs

    class _FakeOrderClient:
        def masked_account(self) -> str:
            return "0000******"

        def holdings(self):
            return []

    args = build_parser().parse_args(["--live-order"])
    ex = build_order_executor(args, resolve_pairs(args), client=_FakeOrderClient())
    assert ex is not None
    capsys.readouterr()
    ex._notice("[주문] dedup — x 이미 활성 포지션, 매수 생략")
    out = capsys.readouterr().out
    assert STAMP_RE.match(out)
    assert out.endswith(" [주문] dedup — x 이미 활성 포지션, 매수 생략\n")


def test_discord_failure_is_timestamped(capsys, monkeypatch):
    from scalp_it.realtime import alerts

    def boom(*a, **k):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(alerts.urllib.request, "urlopen", boom)
    sink = alerts.DiscordSink("https://example.invalid/hook")
    sink.notice("킬스위치")
    sink.close()   # 전송은 백그라운드 스레드(#26) — 닫으며 flush 한 뒤 본다
    err = capsys.readouterr().err
    assert STAMP_RE.match(err) and "[알림] Discord 웹훅 실패: " in err


def test_live_exception_prints_use_log_exc():
    """틱배치·돌발재료 예외는 traceback 을 남긴다 — 문자열만 찍던 print 로 돌아가지 않게.

    소켓 프레임(``on_frame``) 예외는 단계·틱 단위 ``FrameErrorLog`` 로 옮겨 갔다(A-08, #30) —
    아래 ``test_frame_error_log_is_stamped_with_traceback`` 가 본다.
    """
    src = (ROOT / "src" / "scalp_it" / "cli_pair_detect.py").read_text(encoding="utf-8")
    for prefix in ("[감지][경보] 틱 처리 중 예외", "[돌발재료][경보] 감시 중 예외"):
        assert f'log_exc(f"{prefix}' in src, prefix
        assert f'print(f"{prefix}' not in src, prefix
    assert "frame_errors.record(" in src and "_process_tick(t, " in src


def test_frame_error_log_is_stamped_with_traceback(capsys):
    """``on_frame`` 단계 예외: 첫 줄에 시각 접두, 이어서 traceback(접두 없음)."""
    from scalp_it.cli_pair_detect import FrameErrorLog

    errors = FrameErrorLog()
    try:
        raise RuntimeError("boom")
    except RuntimeError as exc:
        errors.record("감지기", "000001", exc)
    err = capsys.readouterr().err
    first, rest = err.split("\n", 1)
    assert STAMP_RE.match(first)
    assert "[감지][경보] 감지기 예외(000001) RuntimeError: boom" in first
    assert rest.startswith("Traceback (most recent call last)")


def test_detect_log_parsers_still_match_stamped_lines():
    """``pair_detect.log`` 를 읽는 스크립트는 본문을 search 로 찾는다 — 접두가 붙어도 걸린다."""
    import ast

    # 스크립트를 import 하면 sys.path 를 건드리므로 정규식 리터럴만 AST 로 꺼낸다.
    tree = ast.parse((ROOT / "scripts" / "filter_counterfactual.py").read_text(encoding="utf-8"))
    pat = next(n.value.args[0].value for n in ast.walk(tree)
               if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "_NOTICE")
    notice = re.compile(pat)
    line = ("[09:05:07] 짝꿍 필터배제(roundtrip_bp)  A(000001)  →  B(000002)  진입 1,000"
            "  10,000,000원 왕복충격 25.0bp > 20.0bp")
    plain, stamped = notice.search(line), notice.search(stamp(line, now=_clock))
    assert plain is not None and stamped is not None
    assert stamped.groups() == plain.groups()
