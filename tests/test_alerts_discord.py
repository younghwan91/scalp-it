"""Discord 웹훅 백그라운드 전송 테스트(감사 A-07, issue #26). 네트워크 없음.

웹훅이 느리거나 실패해도 ``emit``/``notice`` 를 부른 쪽(on_frame)은 기다리지 않는다.
큐가 차면 가장 오래된 것을 버리며 세고, 종료(close) 때 남은 것을 보낸다.
"""

import threading
import time

from scalp_it.realtime import alerts
from scalp_it.realtime.alerts import AlertBus, DiscordSink, LogFileSink

URL = "https://example.invalid/hook"


class _Alert:
    def __init__(self, text: str):
        self.text = text

    def to_line(self) -> str:
        return self.text


class SlowSender:
    """``gate`` 가 열릴 때까지 매 전송을 붙잡는 가짜 전송기."""

    def __init__(self):
        self.gate = threading.Event()
        self.in_flight = threading.Event()
        self.sent: list[str] = []
        self.threads: list[str] = []

    def __call__(self, text: str) -> None:
        self.threads.append(threading.current_thread().name)
        self.in_flight.set()
        self.gate.wait(10)
        self.sent.append(text)


def test_emit_never_blocks_on_slow_webhook():
    snd = SlowSender()
    sink = DiscordSink(URL, sender=snd)
    t0 = time.perf_counter()
    for i in range(5):
        sink.emit(_Alert(f"a{i}"))
    sink.notice("배너")
    assert time.perf_counter() - t0 < 0.5         # 전송기가 막혀 있어도 즉시 돌아온다
    assert snd.in_flight.wait(5)
    assert snd.threads[0] == "discord-webhook"     # 호출 스레드가 아니라 전송 스레드
    snd.gate.set()
    sink.close()
    # 통지는 알림보다 먼저 나갈 수 있다(우선 줄). 알림끼리는 순서를 지킨다.
    assert sorted(snd.sent) == sorted(["a0", "a1", "a2", "a3", "a4", "배너"])
    assert [s for s in snd.sent if s.startswith("a")] == ["a0", "a1", "a2", "a3", "a4"]
    assert sink.dropped == 0


def test_queue_overflow_drops_oldest_with_counter():
    snd = SlowSender()
    sink = DiscordSink(URL, sender=snd, max_queue=2)
    sink.emit(_Alert("first"))
    assert snd.in_flight.wait(5)                   # first 는 전송 중(큐 밖)
    for name in ("b", "c", "d", "e"):
        sink.emit(_Alert(name))                    # 큐 2칸 — b·c 가 밀려난다
    assert sink.dropped == 2
    snd.gate.set()
    sink.close()
    assert snd.sent == ["first", "d", "e"]


def test_close_flushes_pending_and_drops_after_close():
    sent: list[str] = []

    def sender(text: str) -> None:
        time.sleep(0.02)
        sent.append(text)

    sink = DiscordSink(URL, sender=sender)
    for i in range(10):
        sink.emit(_Alert(str(i)))
    sink.close()
    assert sent == [str(i) for i in range(10)]
    sink.emit(_Alert("late"))                      # 닫힌 뒤엔 보내지 않고 센다
    time.sleep(0.05)
    assert "late" not in sent
    assert sink.dropped == 1


def test_sender_failure_does_not_kill_worker(capsys):
    sent: list[str] = []

    def sender(text: str) -> None:
        if text == "boom":
            raise RuntimeError("webhook down")
        sent.append(text)

    sink = DiscordSink(URL, sender=sender)
    sink.emit(_Alert("boom"))
    sink.emit(_Alert("ok"))
    sink.close()
    assert sent == ["ok"]
    assert "Discord 웹훅 실패" in capsys.readouterr().err


def test_real_post_runs_off_caller_thread_and_closes_response(monkeypatch):
    """기본 전송기(urlopen)도 호출 스레드에서 돌지 않는다. 응답은 with 로 닫는다."""
    calls: list[tuple[str, float]] = []
    closed: list[bool] = []
    gate = threading.Event()

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            closed.append(True)
            return False

    def fake_urlopen(req, timeout):
        calls.append((threading.current_thread().name, timeout))
        gate.wait(10)
        return _Resp()

    monkeypatch.setattr(alerts.urllib.request, "urlopen", fake_urlopen)
    sink = DiscordSink(URL, timeout=5.0)
    t0 = time.perf_counter()
    sink.emit(_Alert("x"))
    assert time.perf_counter() - t0 < 0.5
    gate.set()
    sink.close()
    assert calls == [("discord-webhook", 5.0)]
    assert closed == [True]


def test_disabled_sink_starts_no_thread():
    sink = DiscordSink(None, sender=lambda _t: None)
    sink.webhook_url = None
    sink.emit(_Alert("x"))
    assert sink._thread is None
    sink.close()


def test_alert_bus_close_closes_sinks(tmp_path):
    sent: list[str] = []
    ds = DiscordSink(URL, sender=sent.append)
    bus = AlertBus([LogFileSink(tmp_path / "a.log", echo=False), ds])
    bus.notice("hi")
    bus.close()                                    # LogFileSink 엔 close 가 없어도 된다
    assert sent == ["hi"]


def test_notices_are_never_dropped_and_go_first():
    """킬스위치 배너 같은 통지는 알림 줄이 넘쳐도 버리지 않고 먼저 보낸다."""
    snd = SlowSender()
    sink = DiscordSink(URL, sender=snd, max_queue=1)
    sink.emit(_Alert("first"))
    assert snd.in_flight.wait(5)
    for i in range(5):
        sink.emit(_Alert(f"a{i}"))
        sink.notice(f"n{i}")
    assert sink.dropped == 4                       # 알림만 버렸다(마지막 a4 만 남음)
    snd.gate.set()
    sink.close()
    assert snd.sent == ["first", "n0", "n1", "n2", "n3", "n4", "a4"]


def test_close_is_idempotent_and_registered_atexit(monkeypatch):
    registered: list = []
    monkeypatch.setattr(alerts.atexit, "register", registered.append)
    sent: list[str] = []
    sink = DiscordSink(URL, sender=sent.append)
    sink.emit(_Alert("x"))
    assert registered == [sink.close]              # 비정상 종료에도 큐를 비운다
    sink.close()
    sink.close()
    assert sent == ["x"]
