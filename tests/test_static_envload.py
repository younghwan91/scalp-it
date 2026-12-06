"""``scripts/_envload.py`` 의 ``.env`` 파싱 규칙과 없는 경우의 분기.

모듈은 import 시점에 자기 위치(``Path(__file__)``)의 조상에서 ``quant-airflow/.env`` 를 찾는다.
그래서 원본 파일을 ``tmp_path`` 의 가짜 트리(``git/scalp-it/scripts/``)에 **복사**해서 실행한다 —
진짜 ``../quant-airflow/.env`` 는 읽지 않는다. ``os.environ`` 은 테스트마다 통째로 되돌린다.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "scripts" / "_envload.py"

PREFIX = "SCALP_STATIC_ENVLOAD_"


@pytest.fixture()
def restore_environ():
    saved = dict(os.environ)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _tree(tmp_path: Path, env_text: str | None) -> Path:
    """가짜 ``git/scalp-it/scripts/_envload.py`` (+ 선택적으로 ``git/quant-airflow/.env``)."""
    scripts = tmp_path / "git" / "scalp-it" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SRC, scripts / "_envload.py")
    if env_text is not None:
        env = tmp_path / "git" / "quant-airflow" / ".env"
        env.parent.mkdir(parents=True)
        env.write_text(env_text)
    return scripts / "_envload.py"


def _exec(path: Path):
    spec = importlib.util.spec_from_file_location("_envload_static", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ENV_TEXT = f"""\
# 주석 줄은 무시
{PREFIX}A=plain

{PREFIX}B="double quoted"
{PREFIX}C='single'
   {PREFIX}D =  spaced value
LINE_WITHOUT_EQUALS
{PREFIX}E=a=b=c
{PREFIX}F=
"""


def test_parses_quotes_spaces_and_equals(tmp_path, restore_environ):
    for k in "ABCDEF":
        os.environ.pop(PREFIX + k, None)
    mod = _exec(_tree(tmp_path, ENV_TEXT))
    assert mod._env == (tmp_path / "git" / "quant-airflow" / ".env").resolve()
    assert os.environ[PREFIX + "A"] == "plain"
    assert os.environ[PREFIX + "B"] == "double quoted"
    assert os.environ[PREFIX + "C"] == "single"
    assert os.environ[PREFIX + "D"] == "spaced value"
    assert os.environ[PREFIX + "E"] == "a=b=c"            # 첫 '=' 에서만 자른다
    assert os.environ[PREFIX + "F"] == ""
    assert "LINE_WITHOUT_EQUALS" not in os.environ


def test_existing_environment_wins(tmp_path, restore_environ):
    os.environ[PREFIX + "A"] = "from-shell"
    _exec(_tree(tmp_path, f"{PREFIX}A=from-file\n"))
    assert os.environ[PREFIX + "A"] == "from-shell"       # setdefault — 덮지 않는다


def test_empty_env_file_sets_nothing(tmp_path, restore_environ):
    before = dict(os.environ)
    _exec(_tree(tmp_path, ""))
    assert dict(os.environ) == before


def test_missing_env_is_loud_without_the_optional_flag(tmp_path, restore_environ):
    os.environ.pop("SCALP_ENVLOAD_OPTIONAL", None)
    with pytest.raises(FileNotFoundError, match="quant-airflow/.env 를 찾을 수 없다"):
        _exec(_tree(tmp_path, None))


def test_missing_env_is_tolerated_with_the_optional_flag(tmp_path, restore_environ):
    os.environ["SCALP_ENVLOAD_OPTIONAL"] = "1"
    mod = _exec(_tree(tmp_path, None))
    assert mod._env is None


def test_optional_flag_must_be_exactly_one(tmp_path, restore_environ):
    os.environ["SCALP_ENVLOAD_OPTIONAL"] = "true"
    with pytest.raises(FileNotFoundError):
        _exec(_tree(tmp_path, None))


def test_find_env_prefers_the_nearest_ancestor(tmp_path, restore_environ):
    mod = _exec(_tree(tmp_path, "X=1\n"))
    # 더 가까운 조상(git/scalp-it/)에도 quant-airflow/.env 가 있으면 그쪽이 먼저다.
    near = tmp_path / "git" / "scalp-it" / "quant-airflow" / ".env"
    near.parent.mkdir(parents=True)
    near.write_text("Y=2\n")
    start = tmp_path / "git" / "scalp-it" / "scripts"
    assert mod.find_env(start) == near.resolve()
