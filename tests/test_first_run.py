"""처음 받은 사람이 자격증명·DB 없이 명령을 쳤을 때 — 도움말이 뜨고, 없으면 한 줄로 이유를 말한다."""

from __future__ import annotations

import importlib
import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPTS = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]


@pytest.fixture(autouse=True)
def _stranger(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("socket.gethostname", lambda: "laptop")
    for name in ("KR_QUANT_DB", "SWING_LLM_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def _main(target: str):
    module, func = target.split(":")
    return getattr(importlib.import_module(module), func)


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_help_works_on_any_machine(name, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [name, "--help"])
    with pytest.raises(SystemExit) as stop:
        _main(SCRIPTS[name])()
    assert stop.value.code == 0
    assert "usage:" in capsys.readouterr().out


@pytest.mark.parametrize(("name", "argv", "says"), [
    ("scalp-baseline", [], "KR_QUANT_DB"),
    ("scalp-coverage", [], "KR_QUANT_DB"),
    ("scalp-score", ["--start", "2026-01-01", "--end", "2026-01-02"], "API 키"),
    ("scalp-closebet", ["--start", "2026-01-01", "--end", "2026-01-02"], "simnode"),
    ("scalp-today", [], "--news-db"),
])
def test_missing_setup_is_one_clear_message(name, argv, says, capsys):
    assert _main(SCRIPTS[name])(argv) == 1
    assert says in capsys.readouterr().err


def test_tick_sanity_without_a_dsn(monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("tick_sanity_first_run", ROOT / "scripts/tick_sanity.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, mod)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "_load_env", lambda _p: None)
    assert mod.main(["--date", "2026-01-02"]) == 1
    assert "KR_QUANT_DB" in capsys.readouterr().err
