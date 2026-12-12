"""评估指标聚合与基线对比。"""

import math

from pydantic import BaseModel, ConfigDict, Field

from app.evaluation.evaluator import CaseEvaluation


class EvaluationMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    pass_rate: float = Field(ge=0, le=1)
    outcome_pass_rate: float = Field(ge=0, le=1)
    trajectory_pass_rate: float = Field(ge=0, le=1)
    completion_rate: float = Field(ge=0, le=1)
    first_time_resolution_rate: float = Field(ge=0, le=1)
    handoff_rate: float = Field(ge=0, le=1)
    tool_calls: int = Field(ge=0)
    tool_accuracy: float = Field(ge=0, le=1)
    citation_cases: int = Field(ge=0)
    citation_accuracy: float = Field(ge=0, le=1)
    avg_duration_ms: int | None = Field(default=None, ge=0)
    p50_duration_ms: int | None = Field(default=None, ge=0)
    p95_duration_ms: int | None = Field(default=None, ge=0)
    cost_metered: bool = False
    cost_per_task: float | None = None
    by_category: dict[str, dict[str, int]] = Field(default_factory=dict)


def _percentile(sorted_values: list[int], ratio: float) -> int | None:
    if not sorted_values:
        return None
    rank = max(1, math.ceil(len(sorted_values) * ratio))
    return sorted_values[rank - 1]


def aggregate_metrics(evaluations: list[CaseEvaluation]) -> EvaluationMetrics:
    total = len(evaluations)
    if total == 0:
        return EvaluationMetrics(
            total_cases=0,
            passed_cases=0,
            pass_rate=0.0,
            outcome_pass_rate=0.0,
            trajectory_pass_rate=0.0,
            completion_rate=0.0,
            first_time_resolution_rate=0.0,
            handoff_rate=0.0,
            tool_calls=0,
            tool_accuracy=1.0,
            citation_cases=0,
            citation_accuracy=1.0,
        )

    passed = sum(1 for item in evaluations if item.passed)
    outcome_passed = sum(1 for item in evaluations if item.outcome_passed)
    trajectory_passed = sum(1 for item in evaluations if item.trajectory_passed)
    completed = sum(1 for item in evaluations if item.status == "completed")
    first_time = sum(
        1 for item in evaluations if item.status == "completed" and not item.retried
    )
    handed_off = sum(1 for item in evaluations if item.handed_off)
    tool_calls = sum(item.tool_calls for item in evaluations)
    tool_failures = sum(item.tool_failures for item in evaluations)
    durations = sorted(item.duration_ms for item in evaluations if item.duration_ms > 0)

    by_category: dict[str, dict[str, int]] = {}
    for item in evaluations:
        bucket = by_category.setdefault(item.category, {"total": 0, "passed": 0})
        bucket["total"] += 1
        if item.passed:
            bucket["passed"] += 1

    return EvaluationMetrics(
        total_cases=total,
        passed_cases=passed,
        pass_rate=passed / total,
        outcome_pass_rate=outcome_passed / total,
        trajectory_pass_rate=trajectory_passed / total,
        completion_rate=completed / total,
        first_time_resolution_rate=first_time / total,
        handoff_rate=handed_off / total,
        tool_calls=tool_calls,
        tool_accuracy=(tool_calls - tool_failures) / tool_calls if tool_calls else 1.0,
        citation_cases=0,
        citation_accuracy=1.0,
        avg_duration_ms=sum(durations) // len(durations) if durations else None,
        p50_duration_ms=_percentile(durations, 0.5),
        p95_duration_ms=_percentile(durations, 0.95),
        cost_metered=False,
        cost_per_task=None,
        by_category=by_category,
    )


def with_citation_metrics(
    metrics: EvaluationMetrics,
    evaluations: list[CaseEvaluation],
    citation_case_ids: set[str],
) -> EvaluationMetrics:
    relevant = [item for item in evaluations if item.case_id in citation_case_ids]
    if not relevant:
        return metrics
    correct = sum(1 for item in relevant if item.passed)
    return metrics.model_copy(
        update={
            "citation_cases": len(relevant),
            "citation_accuracy": correct / len(relevant),
        }
    )


class BaselineComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_name: str
    baseline_name: str
    candidate: EvaluationMetrics
    baseline: EvaluationMetrics
    pass_rate_delta: float
    completion_rate_delta: float
    first_time_resolution_delta: float
    p50_duration_delta_ms: int | None
    p95_duration_delta_ms: int | None
    candidate_regressions: list[str] = Field(default_factory=list)


def compare_baseline(
    candidate_name: str,
    candidate: EvaluationMetrics,
    baseline_name: str,
    baseline: EvaluationMetrics,
    candidate_evaluations: list[CaseEvaluation],
    baseline_evaluations: list[CaseEvaluation],
) -> BaselineComparison:
    baseline_passed = {item.case_id for item in baseline_evaluations if item.passed}
    candidate_failed = {item.case_id for item in candidate_evaluations if not item.passed}
    regressions = sorted(baseline_passed & candidate_failed)

    p50_delta = None
    if candidate.p50_duration_ms is not None and baseline.p50_duration_ms is not None:
        p50_delta = candidate.p50_duration_ms - baseline.p50_duration_ms
    p95_delta = None
    if candidate.p95_duration_ms is not None and baseline.p95_duration_ms is not None:
        p95_delta = candidate.p95_duration_ms - baseline.p95_duration_ms

    return BaselineComparison(
        candidate_name=candidate_name,
        baseline_name=baseline_name,
        candidate=candidate,
        baseline=baseline,
        pass_rate_delta=candidate.pass_rate - baseline.pass_rate,
        completion_rate_delta=candidate.completion_rate - baseline.completion_rate,
        first_time_resolution_delta=(
            candidate.first_time_resolution_rate - baseline.first_time_resolution_rate
        ),
        p50_duration_delta_ms=p50_delta,
        p95_duration_delta_ms=p95_delta,
        candidate_regressions=regressions,
    )
