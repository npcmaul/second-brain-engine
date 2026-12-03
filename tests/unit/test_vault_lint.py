from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def _load_linter() -> ModuleType:
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "vault_lint.py"
    spec = importlib.util.spec_from_file_location("vault_lint", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["vault_lint"] = module
    spec.loader.exec_module(module)
    return module


def _write(root: Path, rel: str, content: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def test_vault_lint_passes_valid_vault_and_ignores_code_fenced_links(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "10-me/profile.md",
        "---\ntype: profile\nstatus: active\nupdated: 2026-12-03\n---\n# Me\nSee [[alpha]].\n",
    )
    _write(
        tmp_path,
        "20-projects/alpha.md",
        "---\ntype: project\nstatus: active\nupdated: 2026-12-03\n---\n"
        "# Alpha\n```markdown\n[[nonexistent-example]]\n```\nInline `[[also-ignored]]`.\n",
    )
    _write(tmp_path, "00-inbox/raw-capture.md", "Raw untrusted note without YAML.\n")

    linter = _load_linter()
    issues = linter.lint_vault(tmp_path)
    assert issues == []


def test_vault_lint_flags_missing_frontmatter_and_invalid_superseded(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "30-wiki/no-yaml.md", "# Missing YAML\nJust text.\n")
    _write(
        tmp_path,
        "20-projects/old-dec.md",
        "---\ntype: decision\nstatus: superseded\nupdated: 2026-12-03\n---\n# Old\n",
    )

    linter = _load_linter()
    codes = {(issue.path, issue.code) for issue in linter.lint_vault(tmp_path)}
    assert ("30-wiki/no-yaml.md", "MISSING_FRONTMATTER") in codes
    assert ("20-projects/old-dec.md", "MISSING_SUPERSEDED_BY") in codes


def test_vault_lint_flags_broken_wikilink_and_stale_superseded_ref(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "20-projects/new-dec.md",
        "---\ntype: decision\nstatus: active\nupdated: 2026-12-03\n---\n# New\n",
    )
    _write(
        tmp_path,
        "20-projects/old-dec.md",
        "---\ntype: decision\nstatus: superseded\nsuperseded_by: '[[new-dec]]'\nupdated: 2026-11-01\n---\n# Old\n",
    )
    _write(
        tmp_path,
        "30-wiki/concept.md",
        "---\ntype: concept\nstatus: active\nupdated: 2026-12-03\n---\n"
        "# Concept\nDepends on [[old-dec]] and [[missing-note]].\n",
    )

    linter = _load_linter()
    codes = {(issue.path, issue.code) for issue in linter.lint_vault(tmp_path)}
    assert ("30-wiki/concept.md", "BROKEN_WIKILINK") in codes
    assert ("30-wiki/concept.md", "STALE_SUPERSEDED_REF") in codes


def test_vault_lint_flags_oversized_profile_note(tmp_path: Path) -> None:
    body = "\n".join(f"- fact {i}" for i in range(105))
    _write(
        tmp_path,
        "10-me/too-long.md",
        f"---\ntype: profile\nstatus: active\nupdated: 2026-12-03\n---\n{body}\n",
    )

    linter = _load_linter()
    codes = {(issue.path, issue.code) for issue in linter.lint_vault(tmp_path)}
    assert ("10-me/too-long.md", "LINE_LIMIT_EXCEEDED") in codes
