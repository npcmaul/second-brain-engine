# Second Brain End-to-End Workflow Guide

This guide specifies the complete operational lifecycle (`S0` through `S5`) for running a private Obsidian Second Brain vault backed by `second-brain-engine`.
All paths in this guide use portable placeholders (`~/Projects/my-second-brain`) so the workflow works on any Linux or macOS workstation.

---

## 1. Vault Directory Contract

Every vault managed by `second-brain-engine` follows a strict six-folder layout:

| Folder | Role | Agent Read | Agent Write | Line Budget |
|---|---|---|---|---|
| `00-inbox/` | Untrusted capture and staging | **DENY** | Allow | Unbounded (manual triage) |
| `10-me/` | Canonical identity, operating doctrine, constraints | Allow | Allow (guarded) | `<= 100` lines/file |
| `20-projects/` | One Health Scorecard + Wang Memo per project, `00-index.md`, and `radar-*.md` | Allow | Allow (guarded) | `<= 400` lines/file |
| `30-wiki/` | Atomic evergreen concepts, source notes (`sources/`), and superseded decisions | Allow | Allow (guarded) | `<= 400` lines/file |
| `40-ops/` | Daily `agentsview` digests (`daily/`), templates (`templates/`), and `health.md` | Allow | Allow (guarded) | `<= 400` lines/file |
| `99-system/` | `AGENTS.md`, `changelog.md`, and `golden-eval.yaml` | Allow | **DENY** | System-managed |

Disposables (`.mcp/`, `graphify-out/`, `.obsidian/workspace*.json`, `.trash/`) are always gitignored inside the vault.

---

## 2. Bi-Temporal Frontmatter Contract

Every curated note outside `00-inbox/` and `40-ops/templates/` must declare YAML frontmatter validated by [scripts/vault_lint.py](../scripts/vault_lint.py):

```yaml
---
type: decision # profile | project | decision | concept | source | sop | daily | system
status: active # active | superseded | archived
superseded_by: "" # required wikilink such as "[[new-decision]]" when status is superseded
updated: 2026-12-03
project: "my-project"
aliases:
  - "Short Alias"
summary_id: "Ringkasan padat bahasa Indonesia untuk pencarian FTS5 lintas bahasa."
summary_en: "Concise English summary for deterministic cross-language FTS5 retrieval."
search_queries:
  - "kueri indonesia alami"
  - "natural english query"
source_ref: "Evidence path, commit hash, or reference title"
---
```

### Supersession Rule

Never delete an outdated architectural decision silently, and never leave two conflicting decisions marked `status: active`.
When a newer decision replaces an older one:

1. Create or update the replacement note with `status: active`.
2. Update the old note to `status: superseded` and set `superseded_by: "[[replacement-note]]"`.
3. Remove any `[[old-note]]` wikilinks from active notes so `vault_lint.py` confirms zero stale references.
4. Re-index the vault so default search automatically suppresses the old note while keeping it queryable with `include_superseded=True`.

---

## 3. Six-Stage Operational Lifecycle (`S0-S5`)

```mermaid
sequenceDiagram
    participant U as Engineer / Obsidian
    participant C as sync_connectors.py
    participant V as Private Vault (Markdown)
    participant I as mcp-memory + graphify
    participant A as CLI Agent (MCP)
    participant G as vault_lint + golden_eval

    U->>V: S0-S1. Qualify project (Wang Memo + Health Scorecard)
    C->>V: S2. Read-only ingest + scrub_secrets() -> radar/daily/health.md
    V->>I: S3. Rebuild FTS5 index (003_bitemporal_metadata) + graph.json
    A->>I: S4. get_context_pack() / search_notes(include_superseded=False)
    I-->>A: Ranked active snippets (sub-ms, low token payload)
    A->>V: Guarded write_memory / update_memory (expected_hash + write_audit)
    V->>G: S5. Run vault_lint.py + run_golden_eval.py + gitleaks
    G-->>U: PASS/FAIL evidence -> local Git commit
```

### Stage `S0`: Initialize Vault and Wire Local MCP

```bash
cd ~/Projects/second-brain-engine
uv sync --group dev

# Validate vault configuration and build initial SQLite FTS5 index
uv run mcp-memory config validate ~/Projects/my-second-brain
uv run mcp-memory index --full --yes ~/Projects/my-second-brain

# Register the vault in memory-mcp-server.yaml, wire Antigravity (agy) MCP,
# and install the non-blocking SessionStart refresh plugin hook
# (writes ~/.gemini/config/plugins/second-brain-refresh/ without touching Nix-managed hooks.json)
# Add --with-openbot if you also want OpenBot sandbox agy connected
uv run python scripts/connect_local_mcp.py \
  --install-session-hook \
  --vault ~/Projects/my-second-brain
```

Manual single-command refresh (runs `S2` + `S3` + `S5` in one command):

```bash
uv run python scripts/refresh_vault.py \
  --vault ~/Projects/my-second-brain \
  --with-eval \
  --with-graph
```

### Stage `S1`: Mandatory Project Qualification Before Coding

Before starting any new project or major feature across `swe`, `agent`, or `ds`, create a project note in `20-projects/<project>.md` combining:

- **One-Line Sanity Check:** What is being built, what workflow changes, measurable baseline-to-target metric, and explicit kill criterion.
- **Alexandr Wang Step 1 Memo:** Single real user, explicit non-goals, smallest PoC scope, and bounded feature list.
- **AI Project Health Scorecard Gates (`A-H`):** Honest `GREEN` / `YELLOW` / `RED` assessment where any `RED` gate forces overall `RED` and cannot be averaged out.

### Stage `S2`: Read-Only Incremental Connector Sync

```bash
cd ~/Projects/second-brain-engine
uv run python scripts/sync_connectors.py --vault ~/Projects/my-second-brain
```

Connector guarantees:

- **Idempotency:** Cursor state is persisted in `.mcp/connector-state.json`. Re-running with unchanged sources writes `0` files.
- **Duplicate Repository Safety:** Repositories are keyed by their full relative path under `--projects-root`; duplicate basenames are automatically disambiguated as `radar-<parent>-<repo>.md`.
- **Fail-Loud Health Reporting:** Every run overwrites `40-ops/health.md` with per-connector status (`OK`, `SKIPPED`, or `ERROR`), update count, and diagnostic detail.
- **Zero Source Mutation:** External SQLite databases (`~/.agentsview/sessions.db`, `~/Zotero/zotero.sqlite`) are opened strictly in read-only mode (`?mode=ro`).

### Stage `S3`: Incremental Index and Optional Structural Graph Refresh

```bash
cd ~/Projects/second-brain-engine
uv run mcp-memory index ~/Projects/my-second-brain

# Optional: refresh zero-token structural graph (requires graphify installed)
cd ~/Projects/my-second-brain && graphify update .
```

### Stage `S4`: Cross-Session Agent Retrieval and Guarded Mutation

At the start of a new CLI agent session:

1. Load a bounded context pack (`get_context_pack` for `me-orientation` or `active-projects`) instead of reading every vault file raw.
2. Query active decisions via `search_notes` (superseded notes are filtered out automatically).
3. Record concrete engineering atoms (verified commands, exact error strings, root causes, and architecture decisions) via `write_memory` or `update_memory` using `expected_hash`.

### Stage `S5`: Deterministic Lint, Golden Eval, and Local Commit

```bash
cd ~/Projects/second-brain-engine
uv run python scripts/vault_lint.py ~/Projects/my-second-brain
uv run python scripts/run_golden_eval.py \
  --vault ~/Projects/my-second-brain \
  --golden ~/Projects/my-second-brain/99-system/golden-eval.yaml
gitleaks detect --source ~/Projects/my-second-brain --no-git --no-banner
```

Commit curated vault changes locally inside `~/Projects/my-second-brain` only after all three checks pass.
Never push a private vault to a public Git remote.

---

## 4. Five-Class Golden Evaluation Methodology

[scripts/run_golden_eval.py](../scripts/run_golden_eval.py) evaluates real vault retrieval quality across five mandatory query classes:

| Query Class | Pass Condition | Default Threshold | What It Prevents |
|---|---|---|---|
| `exact-id` | At least one expected path appears in top-K | `>= 90%` | Broken symbol, repo, or error-code lookup. |
| `paraphrase` | At least one expected path appears in top-K on bilingual ID/EN queries | `>= 70%` | Language mismatch between query and note body. |
| `multi-hop` | **All** listed related paths appear in top-K | `>= 70%` | Fragmented recall across connected notes. |
| `superseded` | Forbidden superseded path is absent by default, active replacement is present, AND superseded path is still found when `include_superseded=True` | `>= 85%` | Agents citing outdated decisions or silently losing history. |
| `abstention` | Exactly `0` results returned for out-of-vault topics | `>= 85%` | Noisy false positives polluting agent context. |

In addition to accuracy, the runner reports `median_ms`, `p95_ms`, `max_ms`, process `peak_rss_mb`, and `token_reduction_ratio` (`curated_vault_tokens / avg_search_payload_tokens`).

---

## 5. Troubleshooting and Known Failure Modes

| Symptom | Root Cause | Deterministic Fix |
|---|---|---|
| Bilingual query returns `0` hits | SQLite FTS5 applies strict lexical `AND`; query word is absent from both body and YAML metadata. | Add natural bilingual phrasing to `summary_id`, `summary_en`, and `search_queries` in the target note, then re-index. |
| `vault_lint.py` reports `STALE_SUPERSEDED_REF` | An active note still contains a `[[wikilink]]` pointing to a note with `status: superseded`. | Point the active note to the replacement note listed in `superseded_by`. |
| `update_memory` fails with hash conflict | File changed on disk after the agent read it (`expected_hash` mismatch). | Re-read the note to get the fresh hash, merge changes cleanly, and retry. |
| Connector skips `agentsview` or `zotero` | Database file missing or locked by another process. | Check `40-ops/health.md` for exact error text; verify database path flags (`--agentsview-db`, `--zotero-db`). |
| `gitleaks` flags a test or note | Real secret or realistic token-shaped string appeared in tracked content. | Rotate real credentials immediately; in synthetic unit tests construct token strings dynamically at runtime. |
