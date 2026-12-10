"""Evaluate a Future AGI simulation run against the Voice Demo-Booking acceptance bar.

Acceptance criteria:
- At least 20 simulated calls completed
- Task success rate >= 85%
- p95 turn latency reported and checked against the latency budget (default 1500 ms)

Usage:
    python evals/report_simulation.py path/to/runs.json --budget-ms 1500
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from voice_demo_agent.telemetry import percentile

DEFAULT_MIN_CALLS = 20
DEFAULT_MIN_SUCCESS_RATE = 0.85
DEFAULT_LATENCY_BUDGET_MS = 1500.0


def evaluate_run_records(
    records: list[dict[str, Any]],
    *,
    min_calls: int = DEFAULT_MIN_CALLS,
    min_success_rate: float = DEFAULT_MIN_SUCCESS_RATE,
    budget_ms: float = DEFAULT_LATENCY_BUDGET_MS,
) -> dict[str, Any]:
    """Compute task success rate and p50/p95 turn latency across simulated calls."""
    total_calls = len(records)
    passed_calls = sum(1 for r in records if _is_pass(r))
    success_rate = round(passed_calls / total_calls, 4) if total_calls else 0.0

    turn_latencies: list[float] = []
    for record in records:
        for latency in record.get("turn_latencies_ms") or []:
            turn_latencies.append(float(latency))
        metrics = record.get("latency_metrics") or {}
        if not record.get("turn_latencies_ms") and metrics.get("p95_ms") is not None:
            turn_latencies.append(float(metrics["p95_ms"]))

    p50_ms = percentile(turn_latencies, 50)
    p95_ms = percentile(turn_latencies, 95)
    latency_within_budget = (p95_ms <= budget_ms) if p95_ms is not None else False

    criteria_passed = (
        total_calls >= min_calls
        and success_rate >= min_success_rate
        and (p95_ms is not None)
    )
    return {
        "total_calls": total_calls,
        "passed_calls": passed_calls,
        "task_success_rate": success_rate,
        "min_success_rate": min_success_rate,
        "turn_samples": len(turn_latencies),
        "p50_turn_latency_ms": p50_ms,
        "p95_turn_latency_ms": p95_ms,
        "latency_budget_ms": budget_ms,
        "p95_within_budget": latency_within_budget,
        "acceptance_passed": criteria_passed,
    }


def _is_pass(record: dict[str, Any]) -> bool:
    if isinstance(record.get("passed"), bool):
        return record["passed"]
    verdict = str(record.get("verdict") or record.get("status") or "").strip().lower()
    return verdict in {"pass", "passed", "success", "succeeded"}


def load_records(path: Path) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("runs", "scenarios", "episodes", "results", "calls"):
            if isinstance(raw.get(key), list):
                return raw[key]
    raise ValueError(f"Unrecognized simulation run JSON structure in {path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score Voice Demo-Booking simulation results.")
    parser.add_argument("runs_json", type=Path, help="Path to simulation runs JSON file")
    parser.add_argument("--min-calls", type=int, default=DEFAULT_MIN_CALLS)
    parser.add_argument("--min-success-rate", type=float, default=DEFAULT_MIN_SUCCESS_RATE)
    parser.add_argument("--budget-ms", type=float, default=DEFAULT_LATENCY_BUDGET_MS)
    args = parser.parse_args(argv)

    records = load_records(args.runs_json)
    report = evaluate_run_records(
        records,
        min_calls=args.min_calls,
        min_success_rate=args.min_success_rate,
        budget_ms=args.budget_ms,
    )
    print(json.dumps(report, indent=2))
    return 0 if report["acceptance_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
