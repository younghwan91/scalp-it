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

import json
import queue
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ..settings import AlertSettings

if TYPE_CHECKING:
    from .pair_detector import Alert

__all__ = ["AlertBus", "AlertSink", "DiscordSink", "LogFileSink", "build_default_bus"]

#: Discord 웹훅 POST 타임아웃(초) 기본값. 알림이 감지 루프를 오래 붙잡지 않게 짧게 둔다.
DISCORD_TIMEOUT_S = 5.0
#: 웹훅 전송 큐 크기. 넘치면 가장 오래된 것부터 버린다(감지 루프를 막지 않는다).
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

    전송은 **백그라운드 데몬 스레드**가 한다(감사 A-07). ``emit``/``notice`` 는 본문을 큐에
    넣고 바로 돌아온다 — 웹훅이 느리거나(최대 ``timeout`` 초) 실패해도 on_frame 이 멈추지
    않는다. 큐가 차면(``max_queue``) 가장 오래된 것을 버리고 ``dropped`` 를 센다. 종료 때
    :meth:`close` 가 남은 것을 ``flush_timeout`` 안에서 보내고 스레드를 멈춘다.
    """

    def __init__(self, webhook_url: str | None = None, *,
                 timeout: float = DISCORD_TIMEOUT_S,
                 max_queue: int = DISCORD_QUEUE_MAX,
                 flush_timeout: float = DISCORD_FLUSH_TIMEOUT_S,
                 sender: Callable[[str], None] | None = None) -> None:
        self.webhook_url = webhook_url or AlertSettings.from_env().discord_webhook
        self.timeout = timeout
        self.flush_timeout = flush_timeout
        #: 큐가 차서 버린 메시지 수(가장 오래된 것부터 버린다).
        self.dropped = 0
        self._send = sender or self._post
        self._queue: queue.Queue[str] = queue.Queue(maxsize=max(1, int(max_queue)))
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._closed = False
        self._thread: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.webhook_url)

    def emit(self, alert: Alert) -> None:
        if not self.enabled:
            return
        self._enqueue(alert.to_line())

    def notice(self, text: str) -> None:
        """상태 메시지(킬스위치 배너 등)를 웹훅으로."""
        if not self.enabled:
            return
        self._enqueue(text)

    def _enqueue(self, text: str) -> None:
        """큐에 넣고 바로 돌아온다. 가득 차면 가장 오래된 것을 버린다(호출자를 막지 않는다)."""
        with self._lock:
            if self._closed:
                self.dropped += 1
                return
            self._ensure_thread()
            while True:
                try:
                    self._queue.put_nowait(text)
                    return
                except queue.Full:
                    try:
                        self._queue.get_nowait()
                        self.dropped += 1
                    except queue.Empty:
                        pass

    def _ensure_thread(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._worker, name="discord-webhook",
                                            daemon=True)
            self._thread.start()

    def _worker(self) -> None:
        while True:
            try:
                text = self._queue.get(timeout=0.2)
            except queue.Empty:
                if self._stop.is_set():
                    return
                continue
            try:
                self._send(text)
            except Exception as exc:  # noqa: BLE001 — 전송 실패가 전송 스레드를 죽이면 안 된다
                print(f"[알림] Discord 웹훅 실패: {exc}", file=sys.stderr, flush=True)

    def close(self, timeout: float | None = None) -> None:
        """남은 메시지를 보내고(최대 ``timeout`` 초) 전송 스레드를 멈춘다. 이후 emit 은 버린다."""
        with self._lock:
            self._closed = True
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(self.flush_timeout if timeout is None else timeout)
        left = self._queue.qsize()
        if self.dropped or left:
            print(f"[알림] Discord 웹훅 — 큐 넘침으로 버림 {self.dropped}건"
                  + (f", 종료 때 못 보냄 {left}건" if left else ""),
                  file=sys.stderr, flush=True)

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
            print(f"[알림] Discord 웹훅 실패: {exc}", file=sys.stderr, flush=True)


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
