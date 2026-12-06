"""라이브 데몬 운영 로그의 시각 접두·traceback (AUDIT A-13, 이슈 #32 1단계).

``data/pair_detect.log`` 는 런처가 stdout·stderr 를 그대로 붙여 쓰는 파일이라 줄에 시각이
없었다. 끊김·insert 실패·프레임 예외가 언제 났는지 DB 틱 공백에서 거꾸로 추정해야 했다
(10-02, 10-12). 여기 함수는 메시지 **앞에** ``HH:MM:SS.mmm `` 만 붙이고 본문은 그대로 둔다 —
로그를 읽는 스크립트는 본문을 ``re.search``·``in`` 으로 찾으므로 접두가 붙어도 걸린다.

사용자용 요약(유니버스·종료 요약)과 ``pair_alerts.log`` JSON 기록 형식에는 쓰지 않는다.
"""

from __future__ import annotations

import sys
import traceback
from collections.abc import Callable
from datetime import datetime
from typing import TextIO

__all__ = ["log_exc", "log_line", "stamp"]

Clock = Callable[[], datetime]


def _now() -> datetime:
    return datetime.now()  # noqa: DTZ005 — KST naive, 프로젝트 표준


def stamp(msg: str, *, now: Clock | None = None) -> str:
    """``"HH:MM:SS.mmm msg"`` — 밀리초까지(소켓 끊김·재연결 순서를 가르려면 초로는 모자란다)."""
    t = (now or _now)()
    return f"{t:%H:%M:%S}.{t.microsecond // 1000:03d} {msg}"


def log_line(msg: str, *, file: TextIO | None = None, now: Clock | None = None) -> None:
    """시각 접두를 붙여 한 줄 찍고 바로 flush. ``file`` 기본은 호출 시점의 stdout."""
    print(stamp(msg, now=now), file=file or sys.stdout, flush=True)


def log_exc(prefix: str, *, file: TextIO | None = None, now: Clock | None = None) -> None:
    """``except`` 블록 안에서 부른다. 시각 붙은 ``prefix`` 한 줄 + 지금 처리 중인 예외의 traceback.

    traceback 줄에는 접두를 붙이지 않는다(첫 줄의 시각이 그 묶음 전체의 시각이다).
    ``file`` 기본은 호출 시점의 stderr.
    """
    out = file or sys.stderr
    print(stamp(prefix, now=now), file=out)
    tb = traceback.format_exc()
    if tb and tb.strip() != "NoneType: None":
        out.write(tb if tb.endswith("\n") else tb + "\n")
    out.flush()
