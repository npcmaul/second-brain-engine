#!/usr/bin/env python3
"""Run a 5-class golden retrieval evaluation against an indexed Obsidian vault."""

from __future__ import annotations

import argparse
import json
import resource
import statistics
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from obsidian_memory_mcp.config import load_project_config
from obsidian_memory_mcp.retrieval.search import SearchService

VALID_CLASSES: Final[tuple[str, ...]] = (
    "exact-id",
    "paraphrase",
    "multi-hop",
    "superseded",
    "abstention",
)

DEFAULT_THRESHOLDS: Final[dict[str, float]] = {
    "exact-id": 0.90,
    "paraphrase": 0.70,
    "multi-hop": 0.70,
    "superseded": 0.85,
    "abstention": 0.85,
}

_EXCLUDED_TOKEN_DIRS: Final[frozenset[str]] = frozenset(
    {".git", ".mcp", ".obsidian", ".trash", "graphify-out", "00-inbox"}
)


@dataclass(frozen=True)
class QueryCaseResult:
    case_id: str
    query_class: str
    query: str
    passed: bool
    latency_ms: float
    returned_paths: tuple[str, ...]
    detail: str
    result_tokens: int


@dataclass(frozen=True)
class ClassMetric:
    total: int
    passed: int
    rate: float
    threshold: float
    meets_threshold: bool


@dataclass(frozen=True)
class EvalReport:
    vault_path: str
    golden_path: str
    total_queries: int
    total_passed: int
    overall_pass: bool
    median_ms: float
    p95_ms: float
    max_ms: float
    peak_rss_mb: float
    vault_raw_tokens: int
    avg_result_tokens: float
    token_reduction_ratio: float
    class_metrics: dict[str, ClassMetric]
    cases: tuple[QueryCaseResult, ...]


def _approx_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _vault_curated_tokens(vault_root: Path) -> int:
    total = 0
    for md_path in sorted(vault_root.rglob("*.md")):
        rel_parts = md_path.relative_to(vault_root).parts
        if any(part in _EXCLUDED_TOKEN_DIRS for part in rel_parts):
            continue
        total += _approx_tokens(md_path.read_text(encoding="utf-8", errors="ignore"))
    return total


def _result_payload_tokens(response: dict[str, Any]) -> int:
    serialized = json.dumps(response.get("results", []), ensure_ascii=False)
    return _approx_tokens(serialized)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int((len(ordered) * pct + 99) // 100) - 1))
    return ordered[index]


def _evaluate_case(
    service: SearchService,
    entry: dict[str, Any],
    *,
    top_k: int,
) -> QueryCaseResult:
    case_id = str(entry["id"])
    query_class = str(entry["class"])
    query = str(entry["query"])
    if query_class not in VALID_CLASSES:
        raise ValueError(f"Unsupported query class '{query_class}' for case '{case_id}'")

    started = time.perf_counter()
    response = service.search(query, limit=top_k)
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    returned_paths = tuple(item["file_path"] for item in response["results"])
    result_tokens = _result_payload_tokens(response)

    if query_class in {"exact-id", "paraphrase"}:
        expected = [str(p) for p in entry.get("expected_paths", [])]
        matched = any(path in returned_paths for path in expected)
        detail = "hit" if matched else f"expected one of {expected}, got {list(returned_paths)}"
        return QueryCaseResult(
            case_id, query_class, query, matched, elapsed_ms, returned_paths, detail, result_tokens
        )

    if query_class == "multi-hop":
        expected_all = [str(p) for p in entry.get("expected_all_paths", [])]
        missing = [p for p in expected_all if p not in returned_paths]
        matched = bool(expected_all) and not missing
        detail = "hit-all" if matched else f"missing {missing} from {list(returned_paths)}"
        return QueryCaseResult(
            case_id, query_class, query, matched, elapsed_ms, returned_paths, detail, result_tokens
        )

    if query_class == "superseded":
        expected = [str(p) for p in entry.get("expected_paths", [])]
        forbidden = [str(p) for p in entry.get("forbidden_paths", [])]
        has_expected = (not expected) or any(p in returned_paths for p in expected)
        leaked = [p for p in forbidden if p in returned_paths]

        history_resp = service.search(query, limit=max(top_k, 10), include_superseded=True)
        history_paths = [item["file_path"] for item in history_resp["results"]]
        history_preserved = all(p in history_paths for p in forbidden)

        matched = has_expected and not leaked and history_preserved
        reasons: list[str] = []
        if not has_expected:
            reasons.append(f"missing active {expected}")
        if leaked:
            reasons.append(f"leaked superseded {leaked}")
        if not history_preserved:
            reasons.append(f"history missing {forbidden} with include_superseded=True")
        detail = "suppressed+preserved" if matched else "; ".join(reasons)
        return QueryCaseResult(
            case_id, query_class, query, matched, elapsed_ms, returned_paths, detail, result_tokens
        )

    # abstention
    matched = len(returned_paths) == 0
    detail = "abstained" if matched else f"unexpected hits {list(returned_paths)}"
    return QueryCaseResult(
        case_id, query_class, query, matched, elapsed_ms, returned_paths, detail, result_tokens
    )


def evaluate_vault(
    vault_path: Path,
    golden_path: Path,
    *,
    top_k: int = 5,
    thresholds: dict[str, float] | None = None,
) -> EvalReport:
    active_thresholds = dict(DEFAULT_THRESHOLDS)
    if thresholds:
        active_thresholds.update(thresholds)

    raw_yaml = yaml.safe_load(golden_path.read_text(encoding="utf-8"))
    queries = raw_yaml.get("queries", []) if isinstance(raw_yaml, dict) else []
    if not queries:
        raise ValueError(f"No queries found in {golden_path}")

    config = load_project_config(vault_path)
    service = SearchService(config)

    case_results = tuple(
        _evaluate_case(service, entry, top_k=top_k) for entry in queries
    )

    class_metrics: dict[str, ClassMetric] = {}
    for cls_name in VALID_CLASSES:
        cls_cases = [c for c in case_results if c.query_class == cls_name]
        if not cls_cases:
            continue
        passed = sum(1 for c in cls_cases if c.passed)
        total = len(cls_cases)
        rate = passed / total
        threshold = active_thresholds[cls_name]
        class_metrics[cls_name] = ClassMetric(
            total=total,
            passed=passed,
            rate=round(rate, 4),
            threshold=threshold,
            meets_threshold=rate >= threshold,
        )

    latencies = [c.latency_ms for c in case_results]
    positive_tokens = [
        c.result_tokens for c in case_results if c.query_class != "abstention"
    ]
    avg_result_tokens = (
        statistics.mean(positive_tokens) if positive_tokens else 0.0
    )
    vault_raw_tokens = _vault_curated_tokens(vault_path)
    ratio = (
        round(vault_raw_tokens / avg_result_tokens, 2)
        if avg_result_tokens > 0
        else 0.0
    )
    peak_rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)

    overall_pass = bool(class_metrics) and all(
        metric.meets_threshold for metric in class_metrics.values()
    )

    return EvalReport(
        vault_path=str(vault_path),
        golden_path=str(golden_path),
        total_queries=len(case_results),
        total_passed=sum(1 for c in case_results if c.passed),
        overall_pass=overall_pass,
        median_ms=round(statistics.median(latencies), 3),
        p95_ms=round(_percentile(latencies, 95), 3),
        max_ms=round(max(latencies), 3),
        peak_rss_mb=peak_rss_mb,
        vault_raw_tokens=vault_raw_tokens,
        avg_result_tokens=round(avg_result_tokens, 1),
        token_reduction_ratio=ratio,
        class_metrics=class_metrics,
        cases=case_results,
    )


def _format_text(report: EvalReport) -> str:
    lines = [
        f"Golden Eval: {'PASS' if report.overall_pass else 'FAIL'} "
        f"({report.total_passed}/{report.total_queries} queries)",
        f"Latency: median={report.median_ms:.3f}ms p95={report.p95_ms:.3f}ms max={report.max_ms:.3f}ms",
        f"Memory: peak_rss={report.peak_rss_mb:.2f} MB",
        f"Tokens: curated_vault={report.vault_raw_tokens} avg_search_payload={report.avg_result_tokens} "
        f"reduction={report.token_reduction_ratio}x",
        "",
        "Per-Class Summary:",
    ]
    for cls_name, metric in report.class_metrics.items():
        status = "PASS" if metric.meets_threshold else "FAIL"
        lines.append(
            f"  - {cls_name:11s}: {metric.passed}/{metric.total} "
            f"({metric.rate * 100:5.1f}% >= {metric.threshold * 100:4.0f}%) [{status}]"
        )
    failures = [c for c in report.cases if not c.passed]
    if failures:
        lines.append("")
        lines.append("Failures:")
        for case in failures:
            lines.append(
                f"  - [{case.query_class}] {case.case_id}: {case.detail}"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run 5-class golden retrieval benchmark against a Second Brain vault."
    )
    parser.add_argument("--vault", type=Path, required=True, help="Vault root directory.")
    parser.add_argument("--golden", type=Path, required=True, help="Golden queries YAML file.")
    parser.add_argument("--top-k", type=int, default=5, help="Top-K retrieval depth.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(argv)

    report = evaluate_vault(args.vault.resolve(), args.golden.resolve(), top_k=args.top_k)
    if args.as_json:
        print(json.dumps(asdict(report), indent=2, ensure_ascii=False))
    else:
        print(_format_text(report))
    return 0 if report.overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
