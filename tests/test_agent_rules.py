"""에이전트 규칙 파일이 실제로 읽히는 상태인지 본다.

``CLAUDE.md`` 는 ``AGENTS.md`` 로 가는 심볼릭 링크다. 2026-12-13(#51)에 링크 대상 문자열 뒤에 본문을
덧붙인 일반 파일로 바뀌어, Claude Code 가 라이브 금지 규칙 없이 돌았다.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_claude_md_is_a_link_to_agents_md():
    link = ROOT / "CLAUDE.md"
    assert link.is_symlink(), "CLAUDE.md 를 고치지 말고 AGENTS.md 를 고친다(링크를 유지한다)"
    assert link.resolve() == (ROOT / "AGENTS.md").resolve()


def test_ci_runs_on_both_protected_branches():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "branches: [main, develop]" in ci
