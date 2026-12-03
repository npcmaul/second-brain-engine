from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import yaml

from obsidian_memory_mcp.config import load_project_config
from obsidian_memory_mcp.indexing import IndexMode, run_index

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "run_golden_eval.py"


def _load_eval_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_golden_eval", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _build_fixture_vault(vault: Path) -> None:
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
    (vault / "10-me").mkdir(parents=True)
    (vault / "20-projects").mkdir(parents=True)
    (vault / "30-wiki").mkdir(parents=True)

    (vault / "10-me" / "profile.md").write_text(
        """---
type: profile
status: active
superseded_by: ""
updated: 2026-12-03
summary_id: "Batasan hardware RTX 2050 4GB VRAM dan kebijakan nol tagihan."
summary_en: "RTX 2050 4GB VRAM hardware limit and zero-billing policy."
search_queries:
  - "batas hardware vram"
  - "rtx 2050 zero billing"
---

# Profile Constraints

- GPU limit is RTX 2050 4GB VRAM with zero-billing policy.
- Always pair hardware checks with [[second-brain-decision]].
""",
        encoding="utf-8",
    )
    (vault / "20-projects" / "second-brain-decision.md").write_text(
        """---
type: decision
status: active
superseded_by: ""
updated: 2026-12-03
summary_id: "Keputusan menggunakan SQLite FTS5 lokal terpisah dari dotfiles."
summary_en: "Decision to use local SQLite FTS5 decoupled from dotfiles."
search_queries:
  - "keputusan arsitektur memori"
  - "sqlite fts5 decoupled dotfiles"
---

# Second Brain Architecture Decision

- Active storage engine is SQLite FTS5 decoupled from dotfiles and respecting RTX 2050 hardware limits.
""",
        encoding="utf-8",
    )
    (vault / "30-wiki" / "old-vector-db.md").write_text(
        """---
type: decision
status: superseded
superseded_by: "[[second-brain-decision]]"
updated: 2025-11-01
summary_id: "Usulan lama memakai vector database cloud berbayar."
summary_en: "Old proposal using paid cloud vector database."
search_queries:
  - "keputusan arsitektur memori"
  - "paid cloud vector database"
---

# Old Vector DB Proposal

- Superseded architecture decision that proposed a paid cloud vector database.
""",
        encoding="utf-8",
    )

    config = load_project_config(vault)
    run_index(config, mode=IndexMode.FULL)


def test_golden_eval_passes_all_five_classes(tmp_path: Path) -> None:
    module = _load_eval_module()
    vault = tmp_path / "vault"
    vault.mkdir()
    _build_fixture_vault(vault)

    golden_path = tmp_path / "golden.yaml"
    golden_path.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "queries": [
                    {
                        "id": "exact-rtx",
                        "class": "exact-id",
                        "query": "RTX 2050 4GB VRAM",
                        "expected_paths": ["10-me/profile.md"],
                    },
                    {
                        "id": "para-id-hardware",
                        "class": "paraphrase",
                        "query": "batas hardware vram",
                        "expected_paths": ["10-me/profile.md"],
                    },
                    {
                        "id": "multihop-hw-arch",
                        "class": "multi-hop",
                        "query": "RTX 2050 hardware",
                        "expected_all_paths": [
                            "10-me/profile.md",
                            "20-projects/second-brain-decision.md",
                        ],
                    },
                    {
                        "id": "superseded-arch",
                        "class": "superseded",
                        "query": "keputusan arsitektur memori",
                        "expected_paths": ["20-projects/second-brain-decision.md"],
                        "forbidden_paths": ["30-wiki/old-vector-db.md"],
                    },
                    {
                        "id": "abstain-k8s",
                        "class": "abstention",
                        "query": "kubernetes helm ingress certmanager",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    report = module.evaluate_vault(vault, golden_path, top_k=5)
    assert report.overall_pass is True
    assert report.total_queries == 5
    for cls_name in ("exact-id", "paraphrase", "multi-hop", "superseded", "abstention"):
        assert report.class_metrics[cls_name].passed == 1
        assert report.class_metrics[cls_name].rate == 1.0
    assert report.median_ms >= 0.0
    assert report.peak_rss_mb > 0.0
    assert report.token_reduction_ratio > 0.0


def test_golden_eval_fails_when_abstention_or_hit_fails(tmp_path: Path) -> None:
    module = _load_eval_module()
    vault = tmp_path / "vault"
    vault.mkdir()
    _build_fixture_vault(vault)

    golden_path = tmp_path / "golden-fail.yaml"
    golden_path.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "queries": [
                    {
                        "id": "bad-abstain",
                        "class": "abstention",
                        "query": "RTX 2050",
                    },
                    {
                        "id": "miss-exact",
                        "class": "exact-id",
                        "query": "nonexistent-symbol-xyz",
                        "expected_paths": ["10-me/profile.md"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    report = module.evaluate_vault(vault, golden_path, top_k=5)
    assert report.overall_pass is False
    assert report.class_metrics["abstention"].rate == 0.0
    assert report.class_metrics["exact-id"].rate == 0.0
