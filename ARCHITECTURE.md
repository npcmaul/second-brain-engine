# Architecture and Control Flow

This document defines the architectural decomposition, trust boundaries, storage schema, retrieval math, and component contracts of `second-brain-engine`.
It complements the upstream module documentation in [docs/system-architecture.md](docs/system-architecture.md) by specifying the bi-temporal Second Brain extensions, read-only connectors, deterministic linter, and evaluation harness.

---

## 1. Two-Repository Decoupling and Trust Zones

A Second Brain system fails if private notes leak into a public engine repository or if volatile operational state pollutes an engineering dotfiles repository.
This platform enforces strict separation across four physical boundaries:

```mermaid
flowchart TB
    subgraph Z0["Zone 0: Read-Only External Sources (Untouched In-Place)"]
        S1["Local Git Repositories"]
        S2["agentsview SQLite (mode=ro)"]
        S3["Zotero SQLite (mode=ro, immutable=1)"]
    end

    subgraph Z1["Zone 1: Public Engine Repo (second-brain-engine)"]
        E1["sync_connectors.py + scrub_secrets()"]
        E2["obsidian_memory_mcp (FTS5 + Guarded MCP)"]
        E3["vault_lint.py"]
        E4["run_golden_eval.py"]
        E5["connect_local_mcp.py"]
    end

    subgraph Z2["Zone 2: Private Obsidian Vault (Markdown SSoT)"]
        V0["00-inbox/ (Quarantined: Read-Denied)"]
        V1["10-me/ (Canonical Profile <= 100 lines)"]
        V2["20-projects/ (Scorecards + Repo Radar)"]
        V3["30-wiki/ (Evergreen + Superseded History)"]
        V4["40-ops/ (Daily Digests + health.md)"]
        V5["99-system/ (AGENTS.md + golden-eval.yaml, Write-Denied)"]
    end

    subgraph Z3["Zone 3: Disposable Derived Caches (Gitignored)"]
        C1[".mcp/memory-index.sqlite3"]
        C2["graphify-out/graph.json"]
    end

    subgraph Z4["Zone 4: Local CLI Agents"]
        A1["Primary MCP Client (agy / optional --with-codex)"]
    end

    S1 --> E1
    S2 --> E1
    S3 --> E1
    E1 --> V2
    E1 --> V3
    E1 --> V4
    V1 --> E2
    V2 --> E2
    V3 --> E2
    V4 --> E2
    V5 --> E2
    E2 <--> C1
    V1 -.-> C2
    V2 -.-> C2
    V3 -.-> C2
    E3 -.-> Z2
    E4 -.-> C1
    A1 <--> E2
    E5 -.-> A1
```

### Trust-Zone Invariants

| Zone | Confidentiality | Mutability | Security Rule |
|---|---|---|---|
| **Zone 0 (External Sources)** | Private | Strictly read-only | Never moved, migrated, or written by connectors; SQLite opened with `?mode=ro`. |
| **Zone 1 (Public Engine)** | Public (Apache-2.0) | Versioned in Git | Zero user data, zero personal filesystem paths, `memory-mcp-server.yaml` gitignored, `gitleaks = 0`. |
| **Zone 2 (Private Vault)** | Private | Single-writer + Git | Plain Markdown + YAML SSoT; `00-inbox/**` read-denied to MCP; `99-system/**` write-denied to MCP. |
| **Zone 3 (Derived Caches)** | Local ephemeral | Disposable | Fully rebuildable from Zone 2 in `< 2 s`; excluded from Git via `.gitignore`. |
| **Zone 4 (CLI Agents)** | Local runtime | Guarded via MCP | Must supply `expected_hash` on updates; every mutation logged to append-only `write_audit`. |

---

## 2. Bi-Temporal Indexing and Retrieval Engine

Upstream `obsidian-memory-mcp` indexes Markdown headings and body blocks cleanly, but ignores custom YAML frontmatter metadata and does not distinguish active decisions from superseded decisions.
`second-brain-engine` adds Alembic migration `003_bitemporal_metadata` (`alembic/versions/003_bitemporal_metadata.py`) and parser version `phase2-2026-12-03`.

### 2.1 Database Schema Extensions

- `files.note_status` (`TEXT`, nullable): normalized lower-case frontmatter `status` (`active`, `superseded`, `archived`, or `deprecated`).
- `files.note_updated` (`TEXT`, nullable): normalized `YYYY-MM-DD` date parsed from frontmatter `updated`.
- `blocks_fts.metadata_text` (`UNINDEXED=false`): virtual FTS5 column populated on the first indexed block of each file (`indexing/repository.py`).

### 2.2 Bilingual Metadata Extraction (`_frontmatter_meta.py`)

During parsing (`src/obsidian_memory_mcp/indexing/parser/_frontmatter_meta.py`), the indexer extracts and concatenates the following YAML fields into `metadata_text`:

- `summary_id` (Indonesian concise summary)
- `summary_en` (English concise summary)
- `search_queries` (list of bilingual retrieval cues)
- `aliases` (alternate note titles and acronyms)
- `project`, `type`, `domain`

Because `metadata_text` is indexed inside `blocks_fts` with elevated BM25 weight (`6.0`), deterministic FTS5 search matches Indonesian and English queries against structured metadata without requiring a local embedding model download or cloud vector API.

### 2.3 Ranking Formula and Temporal Filtering (`_search_sql.py`)

Retrieval executes inside `src/obsidian_memory_mcp/retrieval/_search_sql.py` with two deterministic controls:

1. **Default Supersession Filter (`include_superseded: bool = False`):**
   - By default, SQL filters out `files.note_status IN ('superseded', 'archived')`.
   - `status: deprecated` remains visible by default to preserve 100% compatibility with upstream fixture benchmarks.
   - Setting `include_superseded=True` exposes full historical decisions for audit queries.
2. **Hyperbolic Recency Boost:**
   - Base BM25 score (more negative is stronger in SQLite FTS5) is multiplied by:
     ```text
     boost = 1.0 + 0.25 / (1.0 + max(age_days, 0.0) / 30.0)
     ```
   - Fresh notes (`age_days = 0`) receive a `1.25x` ranking boost; older notes decay smoothly toward `1.0x` without discarding timeless evergreen wiki notes.

---

## 3. Component and Script Interface Contracts

The core package (`src/obsidian_memory_mcp/`) remains strictly bound by `6` `import-linter` architectural contracts (`contracts`, `markdown`, `indexing.parser`, `retrieval`, `writes`, `database`).
Operational tooling lives under `scripts/` so the core MCP server remains minimal and dependency-light.

| Component | Path | Inputs | Outputs / Side Effects | Failure Behavior |
|---|---|---|---|---|
| **MCP Server** | [src/obsidian_memory_mcp/server.py](src/obsidian_memory_mcp/server.py) | `memory-mcp-server.yaml`, vault `memory-mcp.yaml`, stdio MCP calls | Serves 9 guarded MCP tools (`read_note`, `read_section`, `search_notes`, `get_context_pack`, `list_context_packs`, `write_memory`, `update_memory`, `write_note`, `update_note`) | Structured error codes (`docs/error-codes.md`); fails closed on guardrail violations or hash mismatch. |
| **Read-Only Connectors** | [scripts/sync_connectors.py](scripts/sync_connectors.py) | `--vault`, optional `--projects-root`, `--agentsview-db`, `--zotero-db` | Writes scrubbed Markdown radar/digest/source notes, updates `.mcp/connector-state.json`, writes `40-ops/health.md` | Isolates connector failures; records `ERROR` or `SKIPPED` visibly in `40-ops/health.md` without crashing healthy connectors. |
| **Vault Linter** | [scripts/vault_lint.py](scripts/vault_lint.py) | `<vault_path>` | Prints zero-issue pass or structured violation list | Exit code `1` on missing YAML, broken wikilinks, active notes linking to `superseded` notes, missing `superseded_by`, or line-budget overflow. |
| **5-Class Golden Eval** | [scripts/run_golden_eval.py](scripts/run_golden_eval.py) | `--vault`, `--golden`, `--top-k`, optional `--json` | Per-class Hit@K, `median_ms`, `p95_ms`, `peak_rss_mb`, curated-vs-payload token reduction ratio | Exit code `1` if any query class falls below its launch-blocking threshold. |
| **Local MCP Registrar** | [scripts/connect_local_mcp.py](scripts/connect_local_mcp.py) | `--vault`, `--project-name`, optional `--with-codex`, `--dry-run` | Updates `memory-mcp-server.yaml` and registers `second-brain` in Antigravity (`agy`) MCP config (Codex opt-in only) | Validates paths before writing; preserves existing unrelated MCP server entries. |
| **Complexity Gate** | [scripts/radon_gate.py](scripts/radon_gate.py) | `src/` package | Cyclomatic complexity (CC) and Maintainability Index (MI) report | Exit code `1` on any CC grade `C+` or MI `< 20.0`. |

---

## 4. Security and Guardrail Model

1. **Path Traversal and Symlink Defense:** Every read/write path is normalized and constrained strictly to `vault_path`.
2. **Deny-Precedence Guardrails (`memory-mcp.yaml`):**
   - `write_constraints.read.deny` blocks `00-inbox/**`, `.mcp/**`, `.git/**`, `.obsidian/**`, and `graphify-out/**` from agent reads.
   - `write_constraints.write.deny` protects `99-system/**` and internal metadata directories from autonomous overwrites.
3. **Optimistic Locking and Audit Trail:** `update_memory` and `update_note` require the current file `expected_hash`. Stale writes fail deterministically; every accepted mutation is recorded in `write_audit`.
4. **Secret Scrubbing Before Disk Write:** `sync_connectors.py` runs `scrub_secrets()` over all ingested text before writing Markdown, redacting GitHub tokens, OpenAI keys, Google API keys, AWS access keys, JWTs, Bearer tokens, and PEM private keys.
5. **Pre-Ingest Leakage Filtering:** The `agentsview` connector queries only sessions where `deleted_at IS NULL AND secret_leak_count = 0 AND message_count >= 2`.
6. **Repository Hygiene Gates:** Release verification runs `gitleaks detect` across working trees and Git history plus an automated check forbidding hardcoded personal filesystem paths in `src/`, `scripts/`, `alembic/`, and `tests/`.

---

## 5. Optional Complementary Layers

### 5.1 Zero-Token Structural Graph (`graphify`)

SQLite FTS5 excels at exact identifiers, metadata recall, and sub-millisecond filtering, while a structural graph exposes cross-note neighborhoods (`references`, `superseded_by`, community hubs).
Running `graphify update .` inside the vault produces a disposable `graphify-out/graph.json` with `0` LLM tokens and `100% EXTRACTED` structural edges.

### 5.2 Local LLM Hardware Guardrail (On-Demand Only)

Retrieval and indexing require `0` LLM calls and `0` GPU VRAM.
If a user invokes an optional local `llama-server` for offline summarization on a constrained GPU (for example a `4 GiB` VRAM laptop GPU), **never hardcode `-ngl 99`**: desktop GPU usage can trigger `cudaMalloc failed: out of memory`.
Allow `llama-server` to auto-fit GPU layers and constrain JSON outputs with strict schema bounds (`maxItems`, `maxLength`, thinking disabled).
