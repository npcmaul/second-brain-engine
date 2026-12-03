from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import yaml

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "refresh_vault.py"


def _load_refresh_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("refresh_vault", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _init_git_repo(repo_dir: Path, message: str) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", message], cwd=repo_dir, check=True, capture_output=True)


def _create_mini_vault(projects_root: Path) -> Path:
    vault = projects_root / "second-brain"
    (vault / "10-me").mkdir(parents=True)
    (vault / "20-projects").mkdir(parents=True)
    (vault / "40-ops").mkdir(parents=True)
    (vault / "memory-mcp.yaml").write_text(
        yaml.safe_dump(
            {
                "vault_path": str(vault),
                "index_db_location": ".mcp/memory-index.sqlite3",
                "context_packs": [
                    {
                        "name": "core",
                        "description": "Core notes",
                        "paths": ["**/*.md"],
                        "token_budget": 4000,
                    }
                ],
                "write_constraints": {
                    "read": {"allow": ["**/*.md"], "deny": [".mcp/**", "00-inbox/**"]},
                    "write": {"allow": ["**/*.md"], "deny": [".mcp/**"]},
                },
            }
        ),
        encoding="utf-8",
    )
    (vault / "10-me" / "profile.md").write_text(
        """---
type: profile
status: active
superseded_by: ""
updated: 2026-12-03
summary_id: "Profil ringkas."
summary_en: "Compact profile."
search_queries:
  - "profil ringkas"
---

# Profile

- Active builder profile.
""",
        encoding="utf-8",
    )
    _init_git_repo(projects_root / "github" / "sample-app", "feat: init")
    return vault


def test_refresh_vault_runs_sync_index_and_lint(tmp_path: Path) -> None:
    mod = _load_refresh_module()
    vault = _create_mini_vault(tmp_path / "Projects")

    report = mod.refresh_vault(
        vault_root=vault,
        projects_root=tmp_path / "Projects",
        agentsview_db=tmp_path / "missing-agentsview.db",
        zotero_db=tmp_path / "missing-zotero.sqlite",
    )
    assert report.ok is True
    assert report.index_errors == 0
    assert report.lint_issues == 0
    assert (vault / "20-projects" / "radar-sample-app.md").is_file()
    assert (vault / "40-ops" / "health.md").is_file()


def test_refresh_vault_hook_json_emits_valid_json_only(
    tmp_path: Path, capsys: object
) -> None:
    mod = _load_refresh_module()
    vault = _create_mini_vault(tmp_path / "Projects")

    exit_code = mod.main(
        [
            "--vault",
            str(vault),
            "--projects-root",
            str(tmp_path / "Projects"),
            "--agentsview-db",
            str(tmp_path / "missing-agentsview.db"),
            "--zotero-db",
            str(tmp_path / "missing-zotero.sqlite"),
            "--hook-json",
        ]
    )
    assert exit_code == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    payload = json.loads(captured.out)
    assert payload == {}

    # Introduce a lint violation (broken wikilink) -> hook must report via injectSteps.
    (vault / "10-me" / "profile.md").write_text(
        """---
type: profile
status: active
superseded_by: ""
updated: 2026-12-03
---

# Profile

- Broken link [[nonexistent-target]].
""",
        encoding="utf-8",
    )
    exit_code_warn = mod.main(
        [
            "--vault",
            str(vault),
            "--projects-root",
            str(tmp_path / "Projects"),
            "--agentsview-db",
            str(tmp_path / "missing-agentsview.db"),
            "--zotero-db",
            str(tmp_path / "missing-zotero.sqlite"),
            "--hook-json",
        ]
    )
    assert exit_code_warn == 0
    captured_warn = capsys.readouterr()  # type: ignore[attr-defined]
    payload_warn = json.loads(captured_warn.out)
    assert "injectSteps" in payload_warn
    msg = payload_warn["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "lint" in msg.lower()
