"""런처·크론은 ``quant-airflow/.env`` 를 ``set -a; . .env; set +a`` 로 읽는다.

옛 로더 ``export $(grep -v '^#' ../quant-airflow/.env | xargs)`` 는 두 가지로 깨졌다(감사 A-12).

* ``xargs`` 가 따옴표·백슬래시를 해석하고, 따옴표 없는 ``$(…)`` 가 단어 분리·글롭 확장을 한다.
  비밀번호에 ``'``·공백·``*`` 가 들어가면 자격증명이 잘리거나 아무것도 export 되지 않는데,
  07:45 preopen 은 source 로 읽으니 초록을 띄운다 — 감지기만 빈 자격증명으로 재시작을 반복한다.
* 파일이 없으면 ``export`` 가 인자 없이 돌아 현재 환경 전체를 로그에 찍는다.

여기서는 추적 중인 셸 스크립트와 크론 파일에 옛 패턴이 다시 들어오지 않는지, 런처가
``.env`` 를 못 읽으면 감지기를 띄우기 전에 죽는지를 문자열로 고정한다.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "scripts" / "pair_detect_daily.sh"
CRONTAB = ROOT / "deploy" / "crontab.simnode"
XARGS_EXPORT = re.compile(r"\|\s*xargs\s*\)")
CRON_LOADER = "set -a && . ../quant-airflow/.env && set +a && "


def _targets() -> list[Path]:
    """추적 중인 ``*.sh`` 와 ``deploy/crontab.*``. git 이 없으면(압축본) 디렉터리를 훑는다."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "*.sh", "deploy/crontab.*"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout
        files = [ROOT / p for p in out.splitlines() if p]
    except (OSError, subprocess.CalledProcessError):
        files = list((ROOT / "deploy").glob("crontab.*"))
        files += [p for d in ("scripts", "deploy") for p in (ROOT / d).rglob("*.sh")]
    files = sorted({f for f in files if f.is_file()})
    assert CRONTAB in files and LAUNCHER in files, "검사 대상에 런처·크론이 빠졌다"
    return files


def _code_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def test_pattern_detects_the_old_loader():
    assert XARGS_EXPORT.search("export $(grep -v '^#' ../quant-airflow/.env | xargs)")
    assert XARGS_EXPORT.search('export $(grep -E "^DART_API_KEY" ../quant-airflow/.env | xargs) && x')
    assert not XARGS_EXPORT.search(CRON_LOADER + "uv run x")


def test_no_xargs_env_export_in_shell_or_cron():
    bad = [
        f"{f.relative_to(ROOT)}: {ln.strip()[:120]}"
        for f in _targets()
        for ln in _code_lines(f.read_text(encoding="utf-8"))
        if XARGS_EXPORT.search(ln)
    ]
    assert not bad, "옛 `export $(… | xargs)` 로더가 남았다 — `set -a; . .env; set +a` 로 읽을 것:\n" + "\n".join(bad)


def test_every_cron_line_that_reads_env_sources_it():
    lines = [ln for ln in _code_lines(CRONTAB.read_text(encoding="utf-8")) if "quant-airflow/.env" in ln]
    assert lines, "크론에 .env 를 읽는 줄이 하나도 없다 — 파일 구조가 바뀌었으면 이 테스트를 고칠 것"
    bad = [ln[:120] for ln in lines if CRON_LOADER not in ln]
    assert not bad, "크론 줄은 `cd … && set -a && . ../quant-airflow/.env && set +a && <cmd>` 로 읽는다:\n" + "\n".join(bad)


def test_launcher_dies_when_env_is_missing():
    """런처는 set -e 가 없다(크래시 재시작 루프용). 그래서 .env 를 못 읽으면 명시적으로 죽어야 한다."""
    code = _code_lines(LAUNCHER.read_text(encoding="utf-8"))
    loader = "set -a; . ../quant-airflow/.env || exit 1; set +a"
    assert loader in [ln.strip() for ln in code], f"런처에 `{loader}` 줄이 없다"
    i_cd = next(i for i, ln in enumerate(code) if ln.startswith("cd ") and ln.rstrip().endswith("|| exit 1"))
    i_env = next(i for i, ln in enumerate(code) if ln.strip() == loader)
    i_run = next(i for i, ln in enumerate(code) if "scalp-pair-detect \\" in ln)
    assert i_cd < i_env < i_run, "cd → .env 로드 → 감지기 실행 순서여야 한다"
