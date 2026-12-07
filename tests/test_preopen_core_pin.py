"""preopen_check.sh 의 krx-quant-core 핀 추출 줄이 실제 pyproject 핀을 읽는지 지킨다.

핀 표기가 `krx-quant-core[db]==` 로 바뀐 뒤 grep 이 빈 값을 내 버전 대조가 몇 주 동안 꺼져 있었다.
스크립트의 그 줄을 그대로 꺼내 돌리므로, 핀 표기나 추출 줄이 다시 어긋나면 여기서 깨진다.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _pinned_version() -> str:
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "dependencies"
    ]
    for dep in deps:
        m = re.fullmatch(r"krx-quant-core(\[[^\]]*\])?==([0-9.]+)", dep.strip())
        if m:
            return m.group(2)
    raise AssertionError("pyproject 에 krx-quant-core 정확 핀이 없다")


def test_preopen_check_reads_core_pin() -> None:
    script = (ROOT / "scripts" / "preopen_check.sh").read_text(encoding="utf-8")
    line = next(ln for ln in script.splitlines() if ln.startswith("KQC_PIN="))
    out = subprocess.run(
        ["bash", "-c", f'{line}\nprintf %s "$KQC_PIN"'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    assert out == _pinned_version()
