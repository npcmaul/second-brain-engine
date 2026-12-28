from __future__ import annotations

import importlib.util
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import ModuleType


def _load_connectors() -> ModuleType:
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "sync_connectors.py"
    spec = importlib.util.spec_from_file_location("sync_connectors", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_connectors"] = module
    spec.loader.exec_module(module)
    return module


def test_secret_scrubber_redacts_common_credentials() -> None:
    mod = _load_connectors()
    gh_prefix = "ghp_"
    oa_prefix = "sk-" + "proj-"
    aws_key = "AKIA" + "IOSFODNN7EXAMPLE"
    jwt_tok = "eyJ" + "hbGciOiJIUzI1NiJ9.payload.sig"
    raw = " ".join(
        [
            f"token={gh_prefix}{'0' * 10}{'a' * 26}",
            f"openai={oa_prefix}{'b' * 32}",
            f"aws={aws_key}",
            f"bearer Bearer {jwt_tok}",
        ]
    )
    cleaned = mod.scrub_secrets(raw)
    assert gh_prefix not in cleaned
    assert oa_prefix not in cleaned
    assert aws_key not in cleaned
    assert "eyJ" not in cleaned
    assert "[REDACTED]" in cleaned


def _init_git_repo(repo_dir: Path, message: str) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# Demo Repo\nClean project.\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", message], cwd=repo_dir, check=True, capture_output=True)


def test_projects_connector_excludes_vault_and_sandboxes_and_is_idempotent(
    tmp_path: Path,
) -> None:
    mod = _load_connectors()
    projects_root = tmp_path / "Projects"
    vault = projects_root / "second-brain"
    (vault / "20-projects").mkdir(parents=True)
    (vault / ".mcp").mkdir(parents=True)

    _init_git_repo(vault, "vault internal commit")
    _init_git_repo(projects_root / "agy-sandbox", "sandbox commit")
    _init_git_repo(projects_root / "github" / "owner" / "demo-app", "feat: initial architecture")
    _init_git_repo(projects_root / "github" / "alpha" / "dup-app", "feat: alpha")
    _init_git_repo(projects_root / "github" / "beta" / "dup-app", "feat: beta")

    cursor_db = vault / ".mcp" / "connectors.sqlite3"
    run1 = mod.sync_projects(
        projects_root=projects_root,
        vault_root=vault,
        cursor_db=cursor_db,
        exclude_names={"second-brain", "agy-sandbox", "workflow-lab-sandbox"},
    )
    assert run1.status == "OK"
    assert run1.items_written == 3
    assert (vault / "20-projects" / "radar-demo-app.md").is_file()
    assert (vault / "20-projects" / "radar-alpha-dup-app.md").is_file()
    assert (vault / "20-projects" / "radar-beta-dup-app.md").is_file()
    assert not (vault / "20-projects" / "radar-second-brain.md").exists()
    assert not (vault / "20-projects" / "radar-agy-sandbox.md").exists()

    # Second run with no new commits must be idempotent (0 writes).
    run2 = mod.sync_projects(
        projects_root=projects_root,
        vault_root=vault,
        cursor_db=cursor_db,
        exclude_names={"second-brain", "agy-sandbox", "workflow-lab-sandbox"},
    )
    assert run2.status == "OK"
    assert run2.items_written == 0


def test_projects_connector_prunes_radar_for_deleted_repos_and_slug_changes(
    tmp_path: Path,
) -> None:
    mod = _load_connectors()
    projects_root = tmp_path / "Projects"
    vault = projects_root / "second-brain"
    (vault / "20-projects").mkdir(parents=True)
    (vault / ".mcp").mkdir(parents=True)
    _init_git_repo(vault, "vault internal commit")
    _init_git_repo(projects_root / "github" / "alpha" / "dup-app", "feat: alpha")
    _init_git_repo(projects_root / "github" / "beta" / "dup-app", "feat: beta")
    _init_git_repo(projects_root / "github" / "solo-app", "feat: solo")

    manual = vault / "20-projects" / "my-manual-note.md"
    manual.write_text("---\ntype: project\nstatus: active\n---\n# Manual\n", encoding="utf-8")

    cursor_db = vault / ".mcp" / "connectors.sqlite3"
    kwargs = {
        "projects_root": projects_root,
        "vault_root": vault,
        "cursor_db": cursor_db,
        "exclude_names": {"second-brain"},
    }
    assert mod.sync_projects(**kwargs).items_written == 3
    assert (vault / "20-projects" / "radar-alpha-dup-app.md").is_file()
    assert (vault / "20-projects" / "radar-beta-dup-app.md").is_file()

    # One duplicate is deleted: slug of the survivor changes, orphans must be pruned.
    shutil.rmtree(projects_root / "github" / "beta")
    # A whole repo is deleted too.
    shutil.rmtree(projects_root / "github" / "solo-app")

    run = mod.sync_projects(**kwargs)
    assert run.status == "OK"
    assert (vault / "20-projects" / "radar-dup-app.md").is_file()
    assert not (vault / "20-projects" / "radar-alpha-dup-app.md").exists()
    assert not (vault / "20-projects" / "radar-beta-dup-app.md").exists()
    assert not (vault / "20-projects" / "radar-solo-app.md").exists()
    assert manual.is_file()
    assert "pruned 3" in run.detail

    # Fully idempotent afterwards.
    again = mod.sync_projects(**kwargs)
    assert again.items_written == 0
    assert "pruned 0" in again.detail


def test_agentsview_connector_filters_secret_leaks_and_writes_daily_digest(
    tmp_path: Path,
) -> None:
    mod = _load_connectors()
    db_path = tmp_path / "sessions.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                project TEXT,
                agent TEXT,
                display_name TEXT,
                started_at TEXT,
                ended_at TEXT,
                message_count INTEGER,
                peak_context_tokens INTEGER,
                health_grade TEXT,
                outcome TEXT,
                git_branch TEXT,
                deleted_at TEXT,
                secret_leak_count INTEGER
            )
            """
        )
        conn.execute(
            """
            INSERT INTO sessions VALUES
            ('s1', 'dotfiles', 'agy', 'Fix bwrap worktree mount', '2026-12-03T01:00:00Z', '2026-12-03T01:30:00Z', 12, 18000, 'A', 'completed', 'master', NULL, 0),
            ('s2', 'dotfiles', 'agy', 'Leaked ghp_secret12345678901234567890', '2026-12-03T02:00:00Z', '2026-12-03T02:10:00Z', 5, 5000, 'C', 'aborted', 'master', NULL, 1)
            """
        )
        conn.commit()

    vault = tmp_path / "vault"
    (vault / "40-ops" / "daily").mkdir(parents=True)
    (vault / ".mcp").mkdir(parents=True)
    cursor_db = vault / ".mcp" / "connectors.sqlite3"

    run1 = mod.sync_agentsview(
        sessions_db=db_path,
        vault_root=vault,
        cursor_db=cursor_db,
        since_days=30,
        reference_date="2026-12-03",
    )
    assert run1.status == "OK"
    assert run1.items_written == 1
    digest = (vault / "40-ops" / "daily" / "sessions-2026-12-03.md").read_text(
        encoding="utf-8"
    )
    assert "Fix bwrap worktree mount" in digest
    assert "ghp_secret" not in digest

    run2 = mod.sync_agentsview(
        sessions_db=db_path,
        vault_root=vault,
        cursor_db=cursor_db,
        since_days=30,
        reference_date="2026-12-03",
    )
    assert run2.items_written == 0

    stale = mod.sync_agentsview(
        sessions_db=db_path,
        vault_root=vault,
        cursor_db=cursor_db,
        since_days=7,
        reference_date="2026-12-28",
    )
    assert stale.status == "WARN"
    assert "STALE" in stale.detail
    assert "2026-12-03" in stale.detail


def test_projects_connector_deduplicates_symlink_aliases(tmp_path: Path) -> None:
    mod = _load_connectors()
    projects_root = tmp_path / "Projects"
    vault = projects_root / "second-brain"
    (vault / "20-projects").mkdir(parents=True)
    (vault / ".mcp").mkdir(parents=True)
    _init_git_repo(vault, "vault internal commit")
    real_repo = projects_root / "github" / "nominaru"
    _init_git_repo(real_repo, "feat: real repo")
    alias = projects_root / "github" / "scale-idr"
    alias.symlink_to(real_repo)

    cursor_db = vault / ".mcp" / "connectors.sqlite3"
    run = mod.sync_projects(
        projects_root=projects_root,
        vault_root=vault,
        cursor_db=cursor_db,
        exclude_names={"second-brain"},
    )
    assert run.status == "OK"
    assert run.items_written == 1
    assert (vault / "20-projects" / "radar-nominaru.md").is_file()
    assert not (vault / "20-projects" / "radar-scale-idr.md").exists()


def test_zotero_connector_handles_empty_and_populated_db(tmp_path: Path) -> None:
    mod = _load_connectors()
    zotero_db = tmp_path / "zotero.sqlite"
    with sqlite3.connect(zotero_db) as conn:
        conn.executescript(
            """
            CREATE TABLE items (itemID INTEGER PRIMARY KEY, key TEXT, dateModified TEXT);
            CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
            CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
            CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value TEXT);
            CREATE TABLE itemData (itemID INTEGER, fieldID INTEGER, valueID INTEGER);
            INSERT INTO fields VALUES (1, 'title'), (2, 'url'), (3, 'date');
            """
        )
        conn.commit()

    vault = tmp_path / "vault"
    (vault / "30-wiki" / "sources").mkdir(parents=True)
    (vault / ".mcp").mkdir(parents=True)
    cursor_db = vault / ".mcp" / "connectors.sqlite3"

    empty_run = mod.sync_zotero(
        zotero_db=zotero_db, vault_root=vault, cursor_db=cursor_db
    )
    assert empty_run.status == "OK"
    assert empty_run.items_written == 0

    with sqlite3.connect(zotero_db) as conn:
        conn.executescript(
            """
            INSERT INTO items VALUES (10, 'ABC12345', '2026-12-03 10:00:00');
            INSERT INTO itemDataValues VALUES (100, 'Bi-Temporal Agent Memory'), (101, 'https://arxiv.org/abs/2606.09900');
            INSERT INTO itemData VALUES (10, 1, 100), (10, 2, 101);
            """
        )
        conn.commit()

    pop_run = mod.sync_zotero(
        zotero_db=zotero_db, vault_root=vault, cursor_db=cursor_db
    )
    assert pop_run.status == "OK"
    assert pop_run.items_written == 1
    assert (vault / "30-wiki" / "sources" / "zotero-ABC12345.md").is_file()


def test_write_health_report_writes_valid_yaml_note(tmp_path: Path) -> None:
    mod = _load_connectors()
    vault = tmp_path / "vault"
    (vault / "40-ops").mkdir(parents=True)
    results = [
        mod.ConnectorResult("projects", "OK", 2, "Synced 2 repos"),
        mod.ConnectorResult("zotero", "ERROR", 0, "Database missing"),
    ]
    out = mod.write_health_report(vault, results, updated="2026-12-03")
    text = out.read_text(encoding="utf-8")
    assert "status: active" in text
    assert "| projects | OK | 2 |" in text
    assert "| zotero | ERROR | 0 |" in text
