"""``scripts/_bad_days.py`` — 깨진 파일·빈 파일·중복 등록·승격의 정확한 동작(tmp_path 만 쓴다).

실제 ``research/bad_days.json``·``data/bad_days_auto.json`` 은 건드리지 않는다 — 모든 호출에
``tracked=``·``auto=`` 를 명시한다. import 는 기존 ``test_bad_days_gate.py`` 와 같은 방식.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _mod():
    spec = importlib.util.spec_from_file_location("_bad_days_static", ROOT / "scripts" / "_bad_days.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _write(path: Path, doc) -> Path:
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


# ------------------------------------------------------------------ _days · load


@pytest.mark.parametrize(
    "content",
    [
        None,                    # 파일 없음 → OSError
        "{not json",             # ValueError
        "[1, 2, 3]",             # list.get → AttributeError
        '{"days": null}',        # None or {} → {}
        '{"other": 1}',          # days 키 없음
    ],
)
def test_days_degrades_to_empty(tmp_path, content):
    m = _mod()
    p = tmp_path / "x.json"
    if content is not None:
        p.write_text(content, encoding="utf-8")
    assert m._days(p) == {}


def test_load_both_missing_is_empty(tmp_path):
    m = _mod()
    assert m.load(tracked=tmp_path / "t.json", auto=tmp_path / "a.json") == {}


def test_load_sorts_by_date(tmp_path):
    m = _mod()
    t = _write(tmp_path / "t.json", {"days": {"2026-10-02": {"why": "b"}}})
    a = _write(tmp_path / "a.json", {"days": {"2026-11-01": {"why": "c"}, "2026-09-01": {"why": "a"}}})
    assert list(m.load(tracked=t, auto=a)) == ["2026-09-01", "2026-10-02", "2026-11-01"]


def test_load_survives_a_corrupt_auto_file(tmp_path):
    m = _mod()
    t = _write(tmp_path / "t.json", {"days": {"2026-10-02": {"why": "b"}}})
    a = tmp_path / "a.json"
    a.write_text("garbage", encoding="utf-8")
    assert m.load(tracked=t, auto=a) == {"2026-10-02": {"why": "b"}}


# ------------------------------------------------------------------ record_auto


def test_record_auto_creates_parent_dir_and_leaves_no_tmp(tmp_path):
    m = _mod()
    auto = tmp_path / "data" / "nested" / "auto.json"
    assert m.record_auto("2026-11-19", {"cover": 0.8, "why": "자동"},
                         tracked=tmp_path / "t.json", auto=auto) is True
    doc = json.loads(auto.read_text(encoding="utf-8"))
    assert doc["days"] == {"2026-11-19": {"cover": 0.8, "why": "자동"}}
    assert "_why" in doc
    assert not auto.with_suffix(".tmp").exists()


def test_record_auto_refuses_a_day_already_in_tracked(tmp_path):
    m = _mod()
    t = _write(tmp_path / "t.json", {"days": {"2026-11-19": {"why": "사람"}}})
    auto = tmp_path / "a.json"
    assert m.record_auto("2026-11-19", {"why": "자동"}, tracked=t, auto=auto) is False
    assert not auto.exists()


def test_record_auto_refuses_a_duplicate_and_keeps_others_sorted(tmp_path):
    m = _mod()
    t = tmp_path / "t.json"
    auto = tmp_path / "a.json"
    assert m.record_auto("2026-11-20", {"why": "1"}, tracked=t, auto=auto) is True
    assert m.record_auto("2026-11-19", {"why": "2"}, tracked=t, auto=auto) is True
    assert m.record_auto("2026-11-20", {"why": "덮어쓰기 시도"}, tracked=t, auto=auto) is False
    days = json.loads(auto.read_text(encoding="utf-8"))["days"]
    assert list(days) == ["2026-11-19", "2026-11-20"]
    assert days["2026-11-20"] == {"why": "1"}


# ------------------------------------------------------------------ promote


def test_promote_moves_only_new_days_and_deletes_auto(tmp_path):
    m = _mod()
    t = _write(tmp_path / "t.json", {"_measure": "keep me",
                                     "days": {"2026-11-19": {"why": "사람"}}})
    a = _write(tmp_path / "a.json", {"days": {"2026-11-19": {"why": "자동"},
                                              "2026-11-21": {"why": "자동"},
                                              "2026-11-20": {"why": "자동"}}})
    assert m.promote(tracked=t, auto=a) == ["2026-11-20", "2026-11-21"]
    doc = json.loads(t.read_text(encoding="utf-8"))
    assert doc["_measure"] == "keep me"
    assert doc["days"]["2026-11-19"] == {"why": "사람"}          # 사람 항목은 그대로
    assert list(doc["days"]) == ["2026-11-19", "2026-11-20", "2026-11-21"]
    assert not a.exists()


def test_promote_without_auto_file_is_a_noop_rewrite(tmp_path):
    m = _mod()
    t = _write(tmp_path / "t.json", {"days": {"2026-11-19": {"why": "사람"}}})
    assert m.promote(tracked=t, auto=tmp_path / "missing.json") == []
    assert json.loads(t.read_text(encoding="utf-8")) == {"days": {"2026-11-19": {"why": "사람"}}}


def test_promote_creates_days_key_when_absent(tmp_path):
    m = _mod()
    t = _write(tmp_path / "t.json", {})
    a = _write(tmp_path / "a.json", {"days": {"2026-11-19": {"why": "자동"}}})
    assert m.promote(tracked=t, auto=a) == ["2026-11-19"]
    assert json.loads(t.read_text(encoding="utf-8"))["days"] == {"2026-11-19": {"why": "자동"}}


def test_promote_missing_tracked_file_raises_and_keeps_auto(tmp_path):
    m = _mod()
    a = _write(tmp_path / "a.json", {"days": {"2026-11-19": {"why": "자동"}}})
    with pytest.raises(FileNotFoundError):
        m.promote(tracked=tmp_path / "missing.json", auto=a)
    assert a.exists()                                          # 실패하면 자동분을 지우지 않는다


def test_promote_corrupt_tracked_file_raises_value_error(tmp_path):
    m = _mod()
    t = tmp_path / "t.json"
    t.write_text("{broken", encoding="utf-8")
    a = _write(tmp_path / "a.json", {"days": {"2026-11-19": {"why": "자동"}}})
    with pytest.raises(ValueError):
        m.promote(tracked=t, auto=a)
    assert a.exists()
