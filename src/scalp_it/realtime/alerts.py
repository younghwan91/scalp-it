"""짝꿍 알림 채널 — 사람에게 알린다. **주문 자동화는 하지 않는다(알림만).**

채널(옵션):

* :class:`LogFileSink` — 항상. ``data/pair_alerts.log`` 에 JSON 한 줄 + 사람이 읽는
  한 줄. stdout 로도 찍고, ``bell`` 이면 터미널 벨(\\a)을 울린다.
* :class:`DiscordSink` — **훅 자리**. 환경변수 ``PAIR_ALERT_DISCORD_WEBHOOK`` 에 웹훅
  URL 이 있으면 stdlib ``urllib`` 로 POST 한다(외부 의존성 없음). 없으면 조용히 끈다.
  전송은 전용 데몬 스레드가 큐에서 꺼내 한다 — 감지 루프는 웹훅을 기다리지 않는다.
  이 레포의 discord 플러그인(MCP)은 대화형 에이전트용이라 데몬 프로세스에서 직접 못
  부른다 — 데몬은 웹훅으로, 감지 결과를 사람이 대화로 받고 싶으면 로그를 태우면 된다.

:class:`AlertBus` 가 여러 sink 를 묶는다. ``dry_run`` 이면 어떤 sink 도 실제로 쓰지
않고 stdout 로만 미리보기한다(리플레이·검증용).
"""

from __future__ import annotations

import atexit
import json
import sys
import threading
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ..settings import AlertSettings
from .logutil import log_line

if TYPE_CHECKING:
    from .pair_detector import Alert

__all__ = ["AlertBus", "AlertSink", "DiscordSink", "LogFileSink", "build_default_bus"]

#: Discord 웹훅 POST 타임아웃(초) 기본값. 알림이 감지 루프를 오래 붙잡지 않게 짧게 둔다.
DISCORD_TIMEOUT_S = 5.0
#: 웹훅 알림 줄 크기. 넘치면 가장 오래된 알림부터 버린다(통지는 버리지 않는다).
DISCORD_QUEUE_MAX = 200
#: 종료 때 남은 웹훅을 보내며 기다리는 최대 시간(초).
DISCORD_FLUSH_TIMEOUT_S = 10.0


class AlertSink(Protocol):
    def emit(self, alert: Alert) -> None: ...


class LogFileSink:
    """``data/pair_alerts.log`` 에 append + stdout. 항상 켠다."""

    def __init__(self, path: str | Path = "data/pair_alerts.log", *,
                 echo: bool = True, bell: bool = False) -> None:
        self.path = Path(path)
        self.echo = echo
        self.bell = bell
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, alert: Alert) -> None:
        line = alert.to_line()
        record = json.dumps(alert.to_dict(), ensure_ascii=False, separators=(",", ":"))
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(record + "\n")
        if self.echo:
            prefix = "\a" if self.bell else ""
            print(prefix + line, flush=True)

    def notice(self, text: str) -> None:
        """알림이 아닌 상태 메시지(킬스위치 배너 등)를 로그·stdout 에 남긴다."""
        # 통지 본문엔 시각만 있어 날짜를 같이 남긴다 — 일지가 날짜로 걸러 읽는다.
        day = date.today().isoformat()  # noqa: DTZ011 — KST naive, 프로젝트 표준
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"notice": text, "day": day}, ensure_ascii=False) + "\n")
        if self.echo:
            print(text, flush=True)


class DiscordSink:
    """Discord 웹훅 훅. URL 없으면 비활성(``enabled=False``).

    전송은 **백그라운드 데몬 스레드**가 한다(감사 A-07). ``emit``/``notice`` 는 본문을 줄에
    넣고 바로 돌아온다 — 웹훅이 느리거나(최대 ``timeout`` 초) 실패해도 on_frame 이 멈추지
    않는다.

    * 알림(``emit``) 줄은 ``max_queue`` 칸이다. 차면 가장 오래된 알림을 버리고 ``dropped``
      를 센다.
    * 상태 통지(``notice`` — 킬스위치 배너·잔고 갱신 경보)는 **따로 줄을 서고 버리지 않는다**.
      드물게 나오고 놓치면 안 되는 것이라 알림보다 먼저 보낸다.
    * 종료 때 :meth:`close` 가 남은 것을 ``flush_timeout`` 안에서 보내고 스레드를 멈춘다.
      비정상 종료에서도 큐가 비도록 전송 스레드를 띄울 때 ``atexit`` 에 ``close`` 를 건다.
    """

    def __init__(self, webhook_url: str | None = None, *,
                 timeout: float = DISCORD_TIMEOUT_S,
                 max_queue: int = DISCORD_QUEUE_MAX,
                 flush_timeout: float = DISCORD_FLUSH_TIMEOUT_S,
                 sender: Callable[[str], None] | None = None) -> None:
        self.webhook_url = webhook_url or AlertSettings.from_env().discord_webhook
        self.timeout = timeout
        self.flush_timeout = flush_timeout
        self.max_queue = max(1, int(max_queue))
        #: 알림 줄이 차서 버린 수(가장 오래된 것부터). 통지는 버리지 않는다.
        self.dropped = 0
        self._send = sender or self._post
        self._alerts: deque[str] = deque()
        self._notices: deque[str] = deque()
        self._cond = threading.Condition()
        self._closed = False
        self._thread: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.webhook_url)

    def emit(self, alert: Alert) -> None:
        if not self.enabled:
            return
        self._enqueue(alert.to_line(), notice=False)

    def notice(self, text: str) -> None:
        """상태 메시지(킬스위치 배너 등)를 웹훅으로. 큐가 차도 버리지 않는다."""
        if not self.enabled:
            return
        self._enqueue(text, notice=True)

    def _enqueue(self, text: str, *, notice: bool) -> None:
        """줄에 넣고 바로 돌아온다(호출자를 막지 않는다)."""
        with self._cond:
            if self._closed:
                self.dropped += 1
                return
            if notice:
                self._notices.append(text)
            else:
                while len(self._alerts) >= self.max_queue:
                    self._alerts.popleft()
                    self.dropped += 1
                self._alerts.append(text)
            self._ensure_thread()
            self._cond.notify()

    def _ensure_thread(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._worker, name="discord-webhook",
                                            daemon=True)
            self._thread.start()
            atexit.register(self.close)

    def pending(self) -> int:
        with self._cond:
            return len(self._alerts) + len(self._notices)

    def _next(self) -> str | None:
        """다음 보낼 본문(통지 먼저). 닫혔고 비었으면 None."""
        with self._cond:
            while not (self._notices or self._alerts or self._closed):
                self._cond.wait()
            if self._notices:
                return self._notices.popleft()
            if self._alerts:
                return self._alerts.popleft()
            return None

    def _worker(self) -> None:
        while True:
            text = self._next()
            if text is None:
                return
            try:
                self._send(text)
            except Exception as exc:  # noqa: BLE001 — 전송 실패가 전송 스레드를 죽이면 안 된다
                # 예외 문구는 찍지 않는다 — 주소가 잘못되면 urllib 이 토큰이 든 URL 을 문구에 넣는다.
                status = f" HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else ""
                log_line(f"[알림] Discord 웹훅 실패: {type(exc).__name__}{status}", file=sys.stderr)

    def close(self, timeout: float | None = None) -> None:
        """남은 것을 보내고(최대 ``timeout`` 초) 전송 스레드를 멈춘다. 이후 emit 은 버린다.

        여러 번 불러도 된다(종료 정리 + ``atexit``).
        """
        with self._cond:
            already = self._closed
            self._closed = True
            self._cond.notify_all()
        thread = self._thread
        if thread is not None:
            thread.join(self.flush_timeout if timeout is None else timeout)
        if already:
            return
        left = self.pending()
        if self.dropped or left:
            log_line(f"[알림] Discord 웹훅 — 큐 넘침으로 버림 {self.dropped}건"
                     + (f", 종료 때 못 보냄 {left}건" if left else ""), file=sys.stderr)

    def _post(self, text: str) -> None:
        """웹훅 POST 한 번(전송 스레드에서만 부른다)."""
        payload = json.dumps({"content": text}).encode("utf-8")
        req = urllib.request.Request(
            self.webhook_url, data=payload,
            headers={"Content-Type": "application/json"},
        )
        try:
            # 응답을 닫아야 소켓이 GC 를 기다리며 쌓이지 않는다(A-07).
            with urllib.request.urlopen(req, timeout=self.timeout):
                pass
        except (urllib.error.URLError, OSError) as exc:
            # 알림 채널 실패가 감지 루프를 죽이면 안 된다 — 경고만.
            log_line(f"[알림] Discord 웹훅 실패: {exc}", file=sys.stderr)


class AlertBus:
    """여러 sink 를 묶어 한 번에 emit. ``dry_run`` 이면 stdout 미리보기만."""

    def __init__(self, sinks: list[AlertSink] | None = None, *, dry_run: bool = False) -> None:
        self.sinks = sinks or []
        self.dry_run = dry_run
        self.count = 0

    def emit(self, alert: Alert) -> None:
        self.count += 1
        if self.dry_run:
            print("[dry-run] " + alert.to_line(), flush=True)
            return
        for sink in self.sinks:
            sink.emit(alert)

    def notice(self, text: str) -> None:
        """알림이 아닌 상태 메시지를 sink 로 전달(킬스위치 배너 등)."""
        if self.dry_run:
            print("[dry-run] " + text, flush=True)
            return
        for sink in self.sinks:
            fn = getattr(sink, "notice", None)
            if fn is not None:
                fn(text)

    def close(self) -> None:
        """종료 정리 — 백그라운드 전송이 있는 sink(웹훅)의 큐를 비우고 멈춘다."""
        for sink in self.sinks:
            fn = getattr(sink, "close", None)
            if fn is not None:
                fn()


def build_default_bus(*, log_path: str | Path = "data/pair_alerts.log",
                      bell: bool = False, discord: bool = True,
                      dry_run: bool = False) -> AlertBus:
    """로그(항상) + Discord(웹훅 있으면) 로 기본 버스를 만든다."""
    sinks: list[AlertSink] = [LogFileSink(log_path, bell=bell)]
    if discord:
        ds = DiscordSink()
        if ds.enabled:
            sinks.append(ds)
    return AlertBus(sinks, dry_run=dry_run)
