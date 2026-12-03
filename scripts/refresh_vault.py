#!/usr/bin/env python3
"""Single-command refresh pipeline: sync connectors -> incremental index -> lint -> optional eval/graph."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import logging
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from obsidian_memory_mcp.config import load_project_config
from obsidian_memory_mcp.indexing import IndexMode, run_index

_SCRIPTS_DIR = Path(__file__).resolve().parent


def _load_sibling(name: str) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    path = _SCRIPTS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load sibling script: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class RefreshReport:
    vault_path: str
    connector_summaries: tuple[str, ...]
    connector_errors: int
    files_processed: int
    files_deleted: int
    index_errors: int
    lint_issues: int
    lint_details: tuple[str, ...]
    eval_summary: str | None
    eval_passed: bool | None
    graph_summary: str | None

    @property
    def ok(self) -> bool:
        eval_ok = self.eval_passed is not False
        return (
            self.connector_errors == 0
            and self.index_errors == 0
            and self.lint_issues == 0
            and eval_ok
        )


def refresh_vault(
    *,
    vault_root: Path,
    projects_root: Path | None = None,
    agentsview_db: Path | None = None,
    zotero_db: Path | None = None,
    since_days: int = 14,
    with_eval: bool = False,
    golden_path: Path | None = None,
    with_graph: bool = False,
) -> RefreshReport:
    vault = vault_root.resolve()
    connectors = _load_sibling("sync_connectors")
    linter = _load_sibling("vault_lint")

    cursor_db = vault / ".mcp" / "connectors.sqlite3"
    proj_root = (projects_root or (Path.home() / "Projects")).resolve()
    av_db = (agentsview_db or (Path.home() / ".agentsview" / "sessions.db")).resolve()
    zot_db = (zotero_db or (Path.home() / "Zotero" / "zotero.sqlite")).resolve()

    results = [
        connectors.sync_projects(
            projects_root=proj_root,
            vault_root=vault,
            cursor_db=cursor_db,
        ),
        connectors.sync_agentsview(
            sessions_db=av_db,
            vault_root=vault,
            cursor_db=cursor_db,
            since_days=since_days,
        ),
        connectors.sync_zotero(
            zotero_db=zot_db,
            vault_root=vault,
            cursor_db=cursor_db,
        ),
    ]
    connectors.write_health_report(vault, results)

    # Missing optional external sources (agentsview/zotero) should not fail refresh
    # if projects connector succeeded; only count unexpected runtime errors when file exists.
    connector_errors = sum(
        1
        for r in results
        if r.status == "ERROR"
        and not (
            r.name in {"agentsview", "zotero"} and r.detail.startswith("Missing ")
        )
    )
    connector_summaries = tuple(f"{r.name}={r.status}({r.detail})" for r in results)

    config = load_project_config(vault)
    idx = run_index(config, mode=IndexMode.INCREMENTAL)

    issues = linter.lint_vault(vault)
    lint_details = tuple(f"{i.path}: [{i.code}] {i.message}" for i in issues[:5])

    eval_summary: str | None = None
    eval_passed: bool | None = None
    if with_eval:
        target_golden = golden_path or (vault / "99-system" / "golden-eval.yaml")
        if target_golden.is_file():
            evaluator = _load_sibling("run_golden_eval")
            ev = evaluator.evaluate_vault(vault, target_golden, top_k=5)
            eval_passed = bool(ev.overall_pass)
            eval_summary = (
                f"{'PASS' if ev.overall_pass else 'FAIL'} "
                f"({ev.total_passed}/{ev.total_queries}, median={ev.median_ms:.2f}ms)"
            )
        else:
            eval_summary = f"SKIPPED (missing {target_golden.name})"

    graph_summary: str | None = None
    if with_graph:
        graphify_bin = shutil.which("graphify")
        if graphify_bin:
            proc = subprocess.run(
                [graphify_bin, "update", "."],
                cwd=vault,
                capture_output=True,
                text=True,
                check=False,
            )
            graph_summary = "OK" if proc.returncode == 0 else f"ERROR(rc={proc.returncode})"
        else:
            graph_summary = "SKIPPED (graphify not on PATH)"

    return RefreshReport(
        vault_path=str(vault),
        connector_summaries=connector_summaries,
        connector_errors=connector_errors,
        files_processed=idx.files_processed,
        files_deleted=idx.files_deleted,
        index_errors=idx.errors,
        lint_issues=len(issues),
        lint_details=lint_details,
        eval_summary=eval_summary,
        eval_passed=eval_passed,
        graph_summary=graph_summary,
    )


def _format_hook_json(report: RefreshReport) -> dict[str, object]:
    if report.ok:
        return {}
    parts: list[str] = ["Second Brain SessionStart refresh detected issues:"]
    if report.connector_errors:
        parts.append(f"connector_errors={report.connector_errors}")
    if report.index_errors:
        parts.append(f"index_errors={report.index_errors}")
    if report.lint_issues:
        parts.append(f"lint_issues={report.lint_issues} ({'; '.join(report.lint_details)})")
    if report.eval_passed is False and report.eval_summary:
        parts.append(f"golden_eval={report.eval_summary}")
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": " ".join(parts),
                }
            }
        ]
    }


def _format_text(report: RefreshReport) -> str:
    status = "PASS" if report.ok else "FAIL"
    lines = [
        f"Second Brain Refresh: {status} ({report.vault_path})",
        f"  connectors: {', '.join(report.connector_summaries)}",
        f"  index: processed={report.files_processed} deleted={report.files_deleted} errors={report.index_errors}",
        f"  lint: issues={report.lint_issues}",
    ]
    if report.lint_details:
        for detail in report.lint_details:
            lines.append(f"    - {detail}")
    if report.eval_summary is not None:
        lines.append(f"  eval: {report.eval_summary}")
    if report.graph_summary is not None:
        lines.append(f"  graph: {report.graph_summary}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Refresh a Second Brain vault (connectors -> incremental index -> lint)."
    )
    parser.add_argument("--vault", type=Path, required=True, help="Vault root directory.")
    parser.add_argument("--projects-root", type=Path, default=None)
    parser.add_argument("--agentsview-db", type=Path, default=None)
    parser.add_argument("--zotero-db", type=Path, default=None)
    parser.add_argument("--since-days", type=int, default=14)
    parser.add_argument("--with-eval", action="store_true", help="Also run 5-class golden eval.")
    parser.add_argument("--golden", type=Path, default=None, help="Override golden-eval.yaml path.")
    parser.add_argument("--with-graph", action="store_true", help="Also refresh graphify graph.")
    parser.add_argument(
        "--hook-json",
        action="store_true",
        help="Emit Antigravity SessionStart JSON only and exit 0 (non-blocking).",
    )
    args = parser.parse_args(argv)

    if args.hook_json:
        # Silence Alembic / SQLAlchemy / script stdout so stdout stays valid JSON.
        logging.disable(logging.CRITICAL)
        sink = io.StringIO()
        try:
            with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                report = refresh_vault(
                    vault_root=args.vault,
                    projects_root=args.projects_root,
                    agentsview_db=args.agentsview_db,
                    zotero_db=args.zotero_db,
                    since_days=args.since_days,
                    with_eval=args.with_eval,
                    golden_path=args.golden,
                    with_graph=args.with_graph,
                )
            print(json.dumps(_format_hook_json(report)))
        except Exception as exc:  # noqa: BLE001
            print(
                json.dumps(
                    {
                        "injectSteps": [
                            {
                                "systemMessage": {
                                    "systemMessage": f"Second Brain SessionStart refresh error: {exc}",
                                }
                            }
                        ]
                    }
                )
            )
        finally:
            logging.disable(logging.NOTSET)
        return 0

    report = refresh_vault(
        vault_root=args.vault,
        projects_root=args.projects_root,
        agentsview_db=args.agentsview_db,
        zotero_db=args.zotero_db,
        since_days=args.since_days,
        with_eval=args.with_eval,
        golden_path=args.golden,
        with_graph=args.with_graph,
    )
    print(_format_text(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
