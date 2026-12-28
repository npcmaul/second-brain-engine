#!/usr/bin/env python3
"""Deterministic linter for bi-temporal Obsidian Second Brain vaults."""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Final

import yaml

_EXCLUDED_DIRS: Final[frozenset[str]] = frozenset(
    {".git", ".mcp", ".obsidian", ".trash", "graphify-out"}
)
_EXEMPT_YAML_PREFIXES: Final[tuple[str, ...]] = ("00-inbox/", "40-ops/templates/")
_VALID_STATUSES: Final[frozenset[str]] = frozenset({"active", "superseded", "archived"})
_WIKILINK_RE: Final[re.Pattern[str]] = re.compile(r"\[\[([^\[\]]+)\]\]")
_INLINE_CODE_RE: Final[re.Pattern[str]] = re.compile(r"`[^`]*`")
_ME_MAX_LINES: Final[int] = 100
_NOTE_MAX_LINES: Final[int] = 400


@dataclass(frozen=True)
class LintIssue:
    path: str
    code: str
    message: str


@dataclass(frozen=True)
class _ParsedVaultFile:
    rel_path: str
    stem_key: str
    status: str | None
    frontmatter: dict[str, Any] | None
    frontmatter_error: str | None
    body: str
    line_count: int


def lint_vault(vault_root: Path) -> list[LintIssue]:
    """Validate frontmatter, wikilinks, superseded references, and line budgets."""
    root = vault_root.resolve()
    parsed_files = _load_vault_files(root)
    known_targets, superseded_targets = _build_target_maps(parsed_files)

    issues: list[LintIssue] = []
    for item in parsed_files:
        issues.extend(_check_frontmatter(item))
        issues.extend(_check_line_limits(item))
        issues.extend(_check_wikilinks(item, known_targets, superseded_targets))
    return issues


def _load_vault_files(root: Path) -> list[_ParsedVaultFile]:
    results: list[_ParsedVaultFile] = []
    for file_path in sorted(root.rglob("*.md")):
        rel_parts = file_path.relative_to(root).parts
        if any(part in _EXCLUDED_DIRS for part in rel_parts):
            continue
        rel_path = file_path.relative_to(root).as_posix()
        raw = file_path.read_text(encoding="utf-8")
        frontmatter, fm_error, body = _split_frontmatter(raw)
        status = _extract_status(frontmatter)
        results.append(
            _ParsedVaultFile(
                rel_path=rel_path,
                stem_key=file_path.stem.casefold(),
                status=status,
                frontmatter=frontmatter,
                frontmatter_error=fm_error,
                body=body,
                line_count=len(raw.splitlines()),
            )
        )
    return results


def _split_frontmatter(raw: str) -> tuple[dict[str, Any] | None, str | None, str]:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, None, raw
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return None, "unclosed frontmatter block", raw
    yaml_text = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :])
    try:
        loaded = yaml.safe_load(yaml_text)
    except yaml.YAMLError as err:
        return None, f"invalid YAML frontmatter: {err}", body
    if not isinstance(loaded, dict):
        return None, "frontmatter must be a YAML mapping", body
    return loaded, None, body


def _extract_status(frontmatter: dict[str, Any] | None) -> str | None:
    if not frontmatter:
        return None
    raw = frontmatter.get("status")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()
    return None


def _build_target_maps(
    parsed_files: list[_ParsedVaultFile],
) -> tuple[set[str], set[str]]:
    known: set[str] = set()
    superseded: set[str] = set()
    for item in parsed_files:
        rel_no_ext = item.rel_path[:-3].casefold()
        keys = {item.stem_key, rel_no_ext}
        known.update(keys)
        if item.status == "superseded":
            superseded.update(keys)
    return known, superseded


def _check_frontmatter(item: _ParsedVaultFile) -> list[LintIssue]:
    if item.rel_path.startswith(_EXEMPT_YAML_PREFIXES):
        return []
    issues: list[LintIssue] = []
    if item.frontmatter_error is not None:
        return [LintIssue(item.rel_path, "INVALID_FRONTMATTER", item.frontmatter_error)]
    if item.frontmatter is None:
        return [
            LintIssue(
                item.rel_path,
                "MISSING_FRONTMATTER",
                "Curated note requires YAML frontmatter.",
            )
        ]

    for required in ("type", "status", "updated"):
        if not item.frontmatter.get(required):
            issues.append(
                LintIssue(
                    item.rel_path,
                    "MISSING_FIELD",
                    f"Missing required frontmatter field '{required}'.",
                )
            )

    if item.status is not None and item.status not in _VALID_STATUSES:
        issues.append(
            LintIssue(
                item.rel_path,
                "INVALID_STATUS",
                f"Invalid status '{item.status}'; expected active|superseded|archived.",
            )
        )

    if item.status == "superseded" and not str(
        item.frontmatter.get("superseded_by") or ""
    ).strip():
        issues.append(
            LintIssue(
                item.rel_path,
                "MISSING_SUPERSEDED_BY",
                "Superseded note must declare non-empty 'superseded_by'.",
            )
        )

    updated_val = item.frontmatter.get("updated")
    if updated_val is not None and not _is_valid_date(updated_val):
        issues.append(
            LintIssue(
                item.rel_path,
                "INVALID_UPDATED_DATE",
                f"Field 'updated' must be ISO YYYY-MM-DD, got {updated_val!r}.",
            )
        )
    return issues


def _is_valid_date(value: object) -> bool:
    if isinstance(value, (date, datetime)):
        return True
    if isinstance(value, str):
        try:
            date.fromisoformat(value.strip()[:10])
            return True
        except ValueError:
            return False
    return False


def _check_line_limits(item: _ParsedVaultFile) -> list[LintIssue]:
    if item.rel_path.startswith("10-me/") and item.line_count > _ME_MAX_LINES:
        return [
            LintIssue(
                item.rel_path,
                "LINE_LIMIT_EXCEEDED",
                f"10-me note has {item.line_count} lines (max {_ME_MAX_LINES}).",
            )
        ]
    if (
        item.rel_path.startswith(("20-projects/", "30-wiki/"))
        and item.line_count > _NOTE_MAX_LINES
    ):
        return [
            LintIssue(
                item.rel_path,
                "NOTE_TOO_LONG",
                f"Curated note has {item.line_count} lines (max {_NOTE_MAX_LINES}).",
            )
        ]
    return []


def _check_wikilinks(
    item: _ParsedVaultFile,
    known_targets: set[str],
    superseded_targets: set[str],
) -> list[LintIssue]:
    if item.rel_path.startswith(_EXEMPT_YAML_PREFIXES):
        return []
    issues: list[LintIssue] = []
    for target in _extract_body_wikilinks(item.body):
        normalized = _normalize_link_target(target)
        if not normalized:
            continue
        if normalized not in known_targets:
            issues.append(
                LintIssue(
                    item.rel_path,
                    "BROKEN_WIKILINK",
                    f"Broken wikilink '[[{target}]]'.",
                )
            )
            continue
        if (
            item.status == "active"
            and item.rel_path != "99-system/changelog.md"
            and normalized in superseded_targets
        ):
            issues.append(
                LintIssue(
                    item.rel_path,
                    "STALE_SUPERSEDED_REF",
                    f"Active note references superseded note '[[{target}]]'.",
                )
            )
    return issues


def _extract_body_wikilinks(body: str) -> list[str]:
    targets: list[str] = []
    in_fence = False
    for line in body.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        cleaned = _INLINE_CODE_RE.sub("", line)
        for match in _WIKILINK_RE.finditer(cleaned):
            targets.append(match.group(1))
    return targets


def _normalize_link_target(raw_target: str) -> str:
    without_alias = raw_target.split("|", 1)[0]
    without_heading = without_alias.split("#", 1)[0].strip()
    if without_heading.lower().endswith(".md"):
        without_heading = without_heading[:-3]
    return without_heading.casefold()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lint an Obsidian Second Brain vault.")
    parser.add_argument(
        "vault_path",
        type=Path,
        nargs="?",
        help="Path to the Obsidian vault root",
    )
    parser.add_argument(
        "--vault",
        dest="vault_opt",
        type=Path,
        help="Path to the Obsidian vault root (flag alias for vault_path)",
    )
    args = parser.parse_args(argv)
    target = args.vault_opt or args.vault_path
    if target is None:
        parser.error("Provide vault_path or --vault <path>.")
    issues = lint_vault(target)
    if not issues:
        print(f"VAULT LINT PASS: {target} (0 issues)")
        return 0
    for issue in issues:
        print(f"FAIL [{issue.code}] {issue.path}: {issue.message}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
