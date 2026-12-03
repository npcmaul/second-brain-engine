from __future__ import annotations

from pathlib import Path

from obsidian_memory_mcp.config import ConfigLoader
from obsidian_memory_mcp.indexing import IndexMode, run_index
from obsidian_memory_mcp.retrieval import SearchService


def _build_service(vault: Path) -> SearchService:
    config = ConfigLoader(vault).load()
    run_index(config, mode=IndexMode.FULL)
    return SearchService(config)


def test_search_matches_bilingual_yaml_search_queries_and_aliases(
    vault_root: Path,
) -> None:
    (vault_root / "wiki" / "index-proyek.md").write_text(
        "---\n"
        "type: project\n"
        "status: active\n"
        "updated: 2026-12-03\n"
        "aliases:\n"
        "  - Peta Proyek Utama\n"
        "summary_id: Daftar lengkap seluruh proyek rekayasa aktif.\n"
        "summary_en: Complete roster of active engineering workstreams.\n"
        "search_queries:\n"
        "  - daftar proyek aktif\n"
        "  - active roadmap roster\n"
        "---\n"
        "# Portfolio\n"
        "Body text without those Indonesian phrases.\n",
        encoding="utf-8",
    )

    service = _build_service(vault_root)

    id_result = service.search("daftar proyek aktif", limit=5)
    assert id_result["returned_count"] == 1
    assert id_result["results"][0]["file_path"] == "wiki/index-proyek.md"

    alias_result = service.search("Peta Proyek Utama", limit=5)
    assert alias_result["returned_count"] == 1
    assert alias_result["results"][0]["file_path"] == "wiki/index-proyek.md"

    en_summary_result = service.search("engineering workstreams", limit=5)
    assert en_summary_result["returned_count"] == 1
    assert en_summary_result["results"][0]["file_path"] == "wiki/index-proyek.md"


def test_search_hides_superseded_and_archived_notes_by_default(
    vault_root: Path,
) -> None:
    (vault_root / "wiki" / "decision-old.md").write_text(
        "---\n"
        "type: decision\n"
        "status: superseded\n"
        "superseded_by: '[[decision-new]]'\n"
        "updated: 2026-01-10\n"
        "---\n"
        "# Storage Decision\n"
        "Use Hindsight pg0 embedded postgres for local memory.\n",
        encoding="utf-8",
    )
    (vault_root / "wiki" / "decision-archived.md").write_text(
        "---\n"
        "type: decision\n"
        "status: archived\n"
        "updated: 2025-05-01\n"
        "---\n"
        "# Storage Decision Archive\n"
        "Archived Hindsight pg0 prototype notes.\n",
        encoding="utf-8",
    )
    (vault_root / "wiki" / "decision-new.md").write_text(
        "---\n"
        "type: decision\n"
        "status: active\n"
        "updated: 2026-12-03\n"
        "---\n"
        "# Storage Decision\n"
        "Replaced Hindsight pg0 with SQLite FTS5 obsidian-memory-mcp.\n",
        encoding="utf-8",
    )

    service = _build_service(vault_root)

    default_res = service.search("Hindsight pg0", limit=10)
    default_paths = [row["file_path"] for row in default_res["results"]]
    assert default_paths == ["wiki/decision-new.md"]

    history_res = service.search("Hindsight pg0", limit=10, include_superseded=True)
    history_paths = {row["file_path"] for row in history_res["results"]}
    assert history_paths == {
        "wiki/decision-new.md",
        "wiki/decision-old.md",
        "wiki/decision-archived.md",
    }


def test_search_ranks_newer_note_above_older_equal_match(vault_root: Path) -> None:
    (vault_root / "wiki" / "a-older.md").write_text(
        "---\n"
        "type: decision\n"
        "status: active\n"
        "updated: 2024-01-15\n"
        "---\n"
        "# Inference Policy\n"
        "Use local llama-server with bounded context window.\n",
        encoding="utf-8",
    )
    (vault_root / "wiki" / "z-newer.md").write_text(
        "---\n"
        "type: decision\n"
        "status: active\n"
        "updated: 2026-12-03\n"
        "---\n"
        "# Inference Policy\n"
        "Use local llama-server with bounded context window.\n",
        encoding="utf-8",
    )

    service = _build_service(vault_root)
    result = service.search("llama-server bounded context", limit=5)

    assert result["returned_count"] == 2
    assert result["results"][0]["file_path"] == "wiki/z-newer.md"
    assert result["results"][1]["file_path"] == "wiki/a-older.md"
