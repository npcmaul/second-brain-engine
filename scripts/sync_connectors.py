#!/usr/bin/env python3
"""Read-only incremental connectors for Obsidian Second Brain (in-place sources)."""

from __future__ import annotations

import argparse
import re
import sqlite3
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final

_SECRET_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),
    re.compile(r"Bearer\s+(?!Bearer\b)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(
        r"-----BEGIN [A-Z ]+ PRIVATE KEY-----.*?-----END [A-Z ]+ PRIVATE KEY-----",
        re.DOTALL,
    ),
)

_DEFAULT_EXCLUDES: Final[frozenset[str]] = frozenset(
    {"second-brain", "agy-sandbox", "workflow-lab-sandbox"}
)


@dataclass(frozen=True)
class ConnectorResult:
    name: str
    status: str
    items_written: int
    detail: str


def scrub_secrets(text: str) -> str:
    """Redact common API tokens, keys, and JWT strings before writing to vault."""
    cleaned = text
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned


def _init_cursor_db(cursor_db: Path) -> None:
    cursor_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(cursor_db) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS connector_cursors (
                connector TEXT NOT NULL,
                item_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                synced_at TEXT NOT NULL,
                PRIMARY KEY (connector, item_key)
            )
            """
        )
        conn.commit()


def _get_cursor(cursor_db: Path, connector: str, item_key: str) -> str | None:
    with sqlite3.connect(cursor_db) as conn:
        row = conn.execute(
            "SELECT fingerprint FROM connector_cursors WHERE connector = ? AND item_key = ?",
            (connector, item_key),
        ).fetchone()
    return str(row[0]) if row else None


def _set_cursor(
    cursor_db: Path, connector: str, item_key: str, fingerprint: str
) -> None:
    now = datetime.now(UTC).isoformat()
    with sqlite3.connect(cursor_db) as conn:
        conn.execute(
            """
            INSERT INTO connector_cursors (connector, item_key, fingerprint, synced_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(connector, item_key)
            DO UPDATE SET fingerprint = excluded.fingerprint, synced_at = excluded.synced_at
            """,
            (connector, item_key, fingerprint, now),
        )
        conn.commit()


def _discover_git_repos(
    projects_root: Path, exclude_names: set[str], max_depth: int = 3
) -> list[Path]:
    candidates: list[Path] = []
    if not projects_root.is_dir():
        return candidates

    def _walk(current: Path, depth: int) -> None:
        if depth > max_depth:
            return
        for child in sorted(current.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            if child.name in exclude_names:
                continue
            if (child / ".git").exists():
                candidates.append(child)
                continue
            if not child.is_symlink():
                _walk(child, depth + 1)

    _walk(projects_root, 0)
    # Deduplicate symlink aliases pointing to the same repo, preferring non-symlinks.
    seen: dict[Path, Path] = {}
    for repo in sorted(candidates, key=lambda p: (p.is_symlink(), p.as_posix())):
        real = repo.resolve()
        if real not in seen:
            seen[real] = repo
    return sorted(seen.values(), key=lambda p: p.as_posix())


def _git_output(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def sync_projects(
    *,
    projects_root: Path,
    vault_root: Path,
    cursor_db: Path,
    exclude_names: set[str] | None = None,
) -> ConnectorResult:
    """Read-only in-place scan of local Git repos into 20-projects/radar-*.md."""
    _init_cursor_db(cursor_db)
    excludes = set(_DEFAULT_EXCLUDES) if exclude_names is None else set(exclude_names)
    excludes.add(vault_root.name)
    if not projects_root.is_dir():
        return ConnectorResult("projects", "ERROR", 0, f"Missing {projects_root}")

    written = 0
    repos = _discover_git_repos(projects_root, excludes)
    name_counts: dict[str, int] = defaultdict(int)
    for repo in repos:
        name_counts[repo.name.lower()] += 1

    out_dir = vault_root / "20-projects"
    out_dir.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()

    expected_notes: set[str] = set()
    for repo in repos:
        rel_key = repo.relative_to(projects_root).as_posix()
        raw_slug = (
            f"{repo.parent.name}-{repo.name}"
            if name_counts[repo.name.lower()] > 1
            else repo.name
        )
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw_slug).strip("-").lower()
        note_path = out_dir / f"radar-{slug}.md"
        expected_notes.add(note_path.name)

        head_sha = _git_output(repo, "rev-parse", "--short", "HEAD") or "unborn"
        branch = _git_output(repo, "branch", "--show-current") or "detached"
        fingerprint = f"{branch}:{head_sha}"
        if note_path.is_file() and _get_cursor(cursor_db, "projects", rel_key) == fingerprint:
            continue

        log_lines = _git_output(repo, "log", "-n", "5", "--pretty=format:- `%h` (%cs) %s")
        safe_log = scrub_secrets(log_lines) if log_lines else "- No commits yet."
        docs_present = [
            name
            for name in ("AGENTS.md", "ARCHITECTURE.md", "DECISION_LOG.md", "README.md")
            if (repo / name).is_file()
        ]
        docs_str = ", ".join(docs_present) if docs_present else "none"
        content = (
            "---\n"
            "type: project\n"
            "status: active\n"
            'superseded_by: ""\n'
            f"updated: {today}\n"
            f'project: "{slug}"\n'
            f"aliases:\n  - {repo.name}\n"
            f'summary_id: "Radar progres repositori lokal {rel_key} pada branch {branch} (HEAD {head_sha})."\n'
            f'summary_en: "Local repository radar for {rel_key} on branch {branch} (HEAD {head_sha})."\n'
            "search_queries:\n"
            f'  - "proyek {repo.name}"\n'
            f'  - "repo {rel_key} commits"\n'
            f'source_ref: "in-place git repo: {rel_key}"\n'
            "---\n\n"
            f"# Project Radar: {rel_key}\n\n"
            f"- **Branch:** `{branch}`\n"
            f"- **HEAD:** `{head_sha}`\n"
            f"- **Key Docs:** {docs_str}\n\n"
            "## Recent Commits\n\n"
            f"{safe_log}\n"
        )
        note_path.write_text(content, encoding="utf-8")
        _set_cursor(cursor_db, "projects", rel_key, fingerprint)
        written += 1


    pruned = 0
    for note in sorted(out_dir.glob("radar-*.md")):
        if note.name in expected_notes:
            continue
        head = note.read_text(encoding="utf-8", errors="ignore")[:2000]
        if 'source_ref: "in-place git repo:' not in head:
            continue
        note.unlink()
        pruned += 1

    return ConnectorResult(
        "projects", "OK", written, f"Scanned {len(repos)} repos, updated {written}, pruned {pruned}"
    )


def sync_agentsview(
    *,
    sessions_db: Path,
    vault_root: Path,
    cursor_db: Path,
    since_days: int = 7,
    reference_date: str | None = None,
) -> ConnectorResult:
    """Read-only incremental daily session digest from agentsview sessions.db."""
    _init_cursor_db(cursor_db)
    if not sessions_db.is_file():
        return ConnectorResult("agentsview", "ERROR", 0, f"Missing {sessions_db}")

    ref_day = date.fromisoformat(reference_date) if reference_date else date.today()
    cutoff = (ref_day - timedelta(days=since_days)).isoformat()
    uri = f"file:{sessions_db.resolve().as_posix()}?mode=ro"
    latest_row: tuple[object, ...] | None = None
    try:
        conn = sqlite3.connect(uri, uri=True)
        rows = conn.execute(
            """
            SELECT id, project, agent, display_name, started_at, message_count,
                   peak_context_tokens, health_grade, outcome, git_branch
            FROM sessions
            WHERE deleted_at IS NULL
              AND COALESCE(secret_leak_count, 0) = 0
              AND COALESCE(message_count, 0) >= 2
              AND started_at >= ?
            ORDER BY started_at DESC
            LIMIT 200
            """,
            (cutoff,),
        ).fetchall()
        if not rows:
            latest_row = conn.execute(
                """
                SELECT MAX(started_at)
                FROM sessions
                WHERE deleted_at IS NULL
                  AND COALESCE(secret_leak_count, 0) = 0
                  AND COALESCE(message_count, 0) >= 2
                """
            ).fetchone()
        conn.close()
    except sqlite3.Error as err:
        return ConnectorResult("agentsview", "ERROR", 0, f"SQLite error: {err}")

    grouped: dict[str, list[tuple[object, ...]]] = defaultdict(list)
    for row in rows:
        day = str(row[4] or "")[:10]
        if len(day) == 10:
            grouped[day].append(row)

    out_dir = vault_root / "40-ops" / "daily"
    out_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for day, day_rows in sorted(grouped.items()):
        fingerprint = f"{len(day_rows)}:{day_rows[0][0]}"
        if _get_cursor(cursor_db, "agentsview", day) == fingerprint:
            continue

        projects = sorted({str(r[1] or "unknown") for r in day_rows})
        lines = [
            "---",
            "type: daily",
            "status: active",
            'superseded_by: ""',
            f"updated: {day}",
            'project: ""',
            f'summary_id: "Ringkasan {len(day_rows)} sesi coding agent pada {day} untuk proyek: {", ".join(projects[:5])}."',
            f'summary_en: "Digest of {len(day_rows)} local agent sessions on {day} across: {", ".join(projects[:5])}."',
            "search_queries:",
            f'  - "sesi coding {day}"',
            f'  - "agent sessions {day}"',
            'source_ref: "agentsview/sessions.db (read-only metadata)"',
            "---",
            "",
            f"# Agent Sessions Digest - {day}",
            "",
            "| Project | Agent | Branch | Msgs | Peak Tok | Grade | Outcome | Title |",
            "|---|---|---|---:|---:|---|---|---|",
        ]
        for r in day_rows[:40]:
            title = scrub_secrets(str(r[3] or "untitled")).replace("|", "/").replace("\n", " ")[:80]
            proj = scrub_secrets(str(r[1] or "unknown")).replace("|", "/")
            branch = scrub_secrets(str(r[9] or "-")).replace("|", "/")
            lines.append(
                f"| {proj} | {r[2] or '-'} | `{branch}` | {r[5] or 0} | {r[6] or 0} | {r[7] or '-'} | {r[8] or '-'} | {title} |"
            )
        (out_dir / f"sessions-{day}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        _set_cursor(cursor_db, "agentsview", day, fingerprint)
        written += 1

    if not rows:
        latest_ts = str(latest_row[0] or "")[:10] if latest_row and latest_row[0] else ""
        if latest_ts:
            try:
                stale_days = (ref_day - date.fromisoformat(latest_ts)).days
            except ValueError:
                stale_days = -1
            if stale_days >= since_days:
                return ConnectorResult(
                    "agentsview",
                    "WARN",
                    0,
                    f"STALE: 0 clean sessions in last {since_days}d (latest: {latest_ts}, {stale_days}d ago)",
                )
        return ConnectorResult(
            "agentsview",
            "WARN",
            0,
            f"STALE: 0 clean sessions in last {since_days}d (no recent data in {sessions_db.name})",
        )

    return ConnectorResult(
        "agentsview",
        "OK",
        written,
        f"Aggregated {len(rows)} clean sessions into {len(grouped)} days ({written} updated)",
    )


def sync_zotero(
    *,
    zotero_db: Path,
    vault_root: Path,
    cursor_db: Path,
) -> ConnectorResult:
    """Read-only incremental metadata sync from Zotero zotero.sqlite into 30-wiki/sources/."""
    _init_cursor_db(cursor_db)
    if not zotero_db.is_file():
        return ConnectorResult("zotero", "ERROR", 0, f"Missing {zotero_db}")

    uri = f"file:{zotero_db.resolve().as_posix()}?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True)
        rows = conn.execute(
            """
            SELECT i.itemID, i.key, i.dateModified,
                   MAX(CASE WHEN f.fieldName = 'title' THEN v.value END) AS title,
                   MAX(CASE WHEN f.fieldName = 'url' THEN v.value END) AS url,
                   MAX(CASE WHEN f.fieldName = 'date' THEN v.value END) AS pub_date
            FROM items i
            LEFT JOIN itemData id ON id.itemID = i.itemID
            LEFT JOIN fields f ON f.fieldID = id.fieldID
            LEFT JOIN itemDataValues v ON v.valueID = id.valueID
            WHERE i.itemID NOT IN (SELECT itemID FROM deletedItems)
            GROUP BY i.itemID, i.key, i.dateModified
            HAVING title IS NOT NULL AND TRIM(title) != ''
            ORDER BY i.dateModified DESC
            LIMIT 100
            """
        ).fetchall()
        conn.close()
    except sqlite3.Error as err:
        return ConnectorResult("zotero", "ERROR", 0, f"SQLite error: {err}")

    out_dir = vault_root / "30-wiki" / "sources"
    out_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for item_id, key, date_mod, title, url, pub_date in rows:
        item_key = str(key or item_id)
        fingerprint = str(date_mod or title)
        if _get_cursor(cursor_db, "zotero", item_key) == fingerprint:
            continue
        safe_title = scrub_secrets(str(title)).replace('"', "'")
        safe_url = scrub_secrets(str(url or ""))
        updated = str(date_mod or date.today().isoformat())[:10]
        content = (
            "---\n"
            "type: source\n"
            "status: active\n"
            'superseded_by: ""\n'
            f"updated: {updated}\n"
            'project: ""\n'
            f'summary_id: "Referensi Zotero: {safe_title}."\n'
            f'summary_en: "Zotero reference: {safe_title}."\n'
            "search_queries:\n"
            f'  - "{safe_title}"\n'
            f'  - "zotero {item_key}"\n'
            f'source_ref: "zotero:{item_key}"\n'
            "---\n\n"
            f"# {safe_title}\n\n"
            f"- **Zotero Key:** `{item_key}`\n"
            f"- **Published:** {pub_date or 'UNKNOWN'}\n"
            f"- **URL:** {safe_url or 'N/A'}\n"
        )
        (out_dir / f"zotero-{item_key}.md").write_text(content, encoding="utf-8")
        _set_cursor(cursor_db, "zotero", item_key, fingerprint)
        written += 1

    return ConnectorResult(
        "zotero", "OK", written, f"Found {len(rows)} titled items, updated {written}"
    )


def write_health_report(
    vault_root: Path, results: list[ConnectorResult], *, updated: str | None = None
) -> Path:
    """Write fail-loud connector health report to 40-ops/health.md."""
    day = updated or date.today().isoformat()
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    out_path = vault_root / "40-ops" / "health.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        "type: sop",
        "status: active",
        'superseded_by: ""',
        f"updated: {day}",
        'project: "second-brain"',
        'summary_id: "Status kesehatan konektor read-only incremental untuk Second Brain."',
        'summary_en: "Read-only incremental connector health status for Second Brain."',
        "search_queries:",
        '  - "connector health status"',
        '  - "kesehatan konektor second brain"',
        'source_ref: "scripts/sync_connectors.py"',
        "---",
        "",
        "# Connector Health Report",
        "",
        f"- **Last Run (UTC):** `{now_iso}`",
        "",
        "| Connector | Status | Items Updated | Detail |",
        "|---|---|---:|---|",
    ]
    for res in results:
        safe_detail = scrub_secrets(res.detail).replace("|", "/")
        lines.append(f"| {res.name} | {res.status} | {res.items_written} | {safe_detail} |")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run read-only incremental connectors into an Obsidian vault."
    )
    parser.add_argument("--vault", type=Path, required=True)
    parser.add_argument("--projects-root", type=Path, default=Path.home() / "Projects")
    parser.add_argument(
        "--agentsview-db",
        type=Path,
        default=Path.home() / ".agentsview" / "sessions.db",
    )
    parser.add_argument(
        "--zotero-db", type=Path, default=Path.home() / "Zotero" / "zotero.sqlite"
    )
    parser.add_argument("--since-days", type=int, default=7)
    args = parser.parse_args(argv)

    cursor_db = args.vault / ".mcp" / "connectors.sqlite3"
    results = [
        sync_projects(
            projects_root=args.projects_root,
            vault_root=args.vault,
            cursor_db=cursor_db,
        ),
        sync_agentsview(
            sessions_db=args.agentsview_db,
            vault_root=args.vault,
            cursor_db=cursor_db,
            since_days=args.since_days,
        ),
        sync_zotero(
            zotero_db=args.zotero_db,
            vault_root=args.vault,
            cursor_db=cursor_db,
        ),
    ]
    report_path = write_health_report(args.vault, results)
    for res in results:
        print(f"[{res.status}] {res.name}: {res.detail}")
    print(f"Health report written to {report_path}")
    return 0 if all(res.status == "OK" for res in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
