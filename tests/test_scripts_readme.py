"""``scripts/README.md`` 색인이 실제 파일과 어긋나지 않게 고정한다(감사 C-02, 이슈 #34).

예전 색인은 "39개 파일 전부 살아있는 코드"라고 적었지만 가리키던 파일 18개가 없었고, 크론이 부르는
``preopen_check.sh``·``collect_health.py``·``filter_counterfactual.py`` 등은 빠져 있었다.
CLAUDE.md/AGENTS.md 가 이 파일을 스크립트 색인으로 안내하므로 세 가지를 문자열로 검사한다.

1. README 에 적힌 ``scripts/...`` 경로와 백틱 안의 ``*.py``·``*.sh`` 이름이 모두 존재한다.
2. ``deploy/crontab.simnode``·``research/nightly.toml`` 이 부르는 ``scripts/*`` 가 모두 README 에 있다.
3. git 이 추적하는 ``scripts/`` 아래 파이썬·셸 스크립트가 모두 README 에 있다.

README 의 경로는 ``scripts/`` 기준(``tiger_86/prevq.py``)으로 백틱에 적는다.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "scripts" / "README.md"
CRON_SOURCES = [ROOT / "deploy" / "crontab.simnode", ROOT / "research" / "nightly.toml"]

# ASCII 만 — 한글 조사("scripts/foo.py가")가 경로에 붙지 않게. 끝은 단어 문자여야 마침표가 안 붙는다.
SCRIPTS_PATH = re.compile(r"(?<![A-Za-z0-9_/.])scripts/[A-Za-z0-9_./-]*[A-Za-z0-9_]")
BACKTICK_SCRIPT = re.compile(r"`([A-Za-z0-9_./-]+\.(?:py|sh))`")
CRON_SCRIPT = re.compile(r"scripts/([A-Za-z0-9_./-]+\.(?:py|sh))\b")


def _readme() -> str:
    return README.read_text(encoding="utf-8")


def _indexed(text: str) -> set[str]:
    """README 백틱 안의 스크립트 이름을 ``scripts/`` 기준 상대경로로."""
    return {t.removeprefix("scripts/") for t in BACKTICK_SCRIPT.findall(text)}


def _tracked_scripts() -> list[str]:
    """추적 중인 ``scripts/**/*.py|sh``(``scripts/`` 기준). git 이 없으면(압축본) 디렉터리를 훑는다."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "scripts/*.py", "scripts/*.sh"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout
        paths = [p for p in out.splitlines() if p]
    except (OSError, subprocess.CalledProcessError):
        paths = [
            p.relative_to(ROOT).as_posix()
            for ext in ("*.py", "*.sh")
            for p in (ROOT / "scripts").rglob(ext)
            if "__pycache__" not in p.parts
        ]
    return sorted(p.removeprefix("scripts/") for p in paths)


def test_readme_paths_exist() -> None:
    text = _readme()
    missing = [p for p in sorted(set(SCRIPTS_PATH.findall(text))) if not (ROOT / p).exists()]
    for name in sorted(set(BACKTICK_SCRIPT.findall(text))):
        if not ((ROOT / name).exists() or (ROOT / "scripts" / name).exists()):
            missing.append(name)
    assert not missing, f"scripts/README.md 가 없는 파일을 가리킨다: {missing}"


def test_cron_scripts_are_indexed() -> None:
    referenced: set[str] = set()
    for src in CRON_SOURCES:
        referenced |= set(CRON_SCRIPT.findall(src.read_text(encoding="utf-8")))
    # 정규식이 조용히 아무것도 못 잡는 회귀를 막는다.
    assert {"pair_detect_daily.sh", "preopen_check.sh", "nightly_pair_sweep.py"} <= referenced
    missing = sorted(referenced - _indexed(_readme()))
    assert not missing, f"크론·nightly 가 부르는데 scripts/README.md 에 없다: {missing}"


def test_tracked_scripts_are_indexed() -> None:
    tracked = _tracked_scripts()
    assert "pair_detect_daily.sh" in tracked
    missing = sorted(set(tracked) - _indexed(_readme()))
    assert not missing, f"scripts/README.md 색인에 빠졌다: {missing}"


def test_readme_has_no_hardcoded_file_count() -> None:
    """파일 수를 적으면 곧 틀린다("39개 파일" 사고)."""
    assert not re.search(r"\d+\s*개\s*파일", _readme())
