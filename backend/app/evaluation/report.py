"""评估报告生成：JSON 与 Markdown 双格式。"""

import json
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.evaluation.badcase import BadcaseRecord, collect_badcases
from app.evaluation.evaluator import CaseEvaluation
from app.evaluation.golden_set import GOLDEN_SET
from app.evaluation.judge import ReviewReport
from app.evaluation.loadtest import LoadTestResult
from app.evaluation.metrics import BaselineComparison, EvaluationMetrics, aggregate_metrics, with_citation_metrics
from app.evaluation.retrieval import RetrievalEvaluation, RetrievalMetrics, retrieval_metrics


class EvaluationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generated_at: str
    mode: str
    metrics: EvaluationMetrics
    evaluations: list[CaseEvaluation]
    badcases: list[BadcaseRecord] = Field(default_factory=list)
    baseline_comparison: BaselineComparison | None = None
    retrieval_metrics: RetrievalMetrics | None = None
    retrieval_evaluations: list[RetrievalEvaluation] = Field(default_factory=list)
    loadtest: LoadTestResult | None = None
    review: ReviewReport | None = None


def build_report(
    evaluations: list[CaseEvaluation],
    mode: str = "langgraph-rules",
    baseline_comparison: BaselineComparison | None = None,
    retrieval_evaluations: list[RetrievalEvaluation] | None = None,
    loadtest: LoadTestResult | None = None,
    review: ReviewReport | None = None,
) -> EvaluationReport:
    citation_case_ids = {case.id for case in GOLDEN_SET if case.expect_citation}
    metrics = with_citation_metrics(aggregate_metrics(evaluations), evaluations, citation_case_ids)
    return EvaluationReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        mode=mode,
        metrics=metrics,
        evaluations=evaluations,
        badcases=collect_badcases(evaluations),
        baseline_comparison=baseline_comparison,
        retrieval_metrics=retrieval_metrics(retrieval_evaluations) if retrieval_evaluations else None,
        retrieval_evaluations=retrieval_evaluations or [],
        loadtest=loadtest,
        review=review,
    )


def save_json(report: EvaluationReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")


def render_markdown(report: EvaluationReport) -> str:
    metrics = report.metrics
    lines = [
        "# 阶段八评估报告",
        "",
        f"- 生成时间：{report.generated_at}",
        f"- 运行模式：`{report.mode}`",
        f"- 样本总数：{metrics.total_cases}",
        "",
        "## 总体指标",
        "",
        "| 指标 | 数值 |",
        "|------|------|",
        f"| 通过率 | {metrics.pass_rate:.1%} ({metrics.passed_cases}/{metrics.total_cases}) |",
        f"| 结果正确率 | {metrics.outcome_pass_rate:.1%} |",
        f"| 轨迹正确率 | {metrics.trajectory_pass_rate:.1%} |",
        f"| 任务完成率 | {metrics.completion_rate:.1%} |",
        f"| 一次解决率 | {metrics.first_time_resolution_rate:.1%} |",
        f"| 人工转接率 | {metrics.handoff_rate:.1%} |",
        f"| 工具调用数 | {metrics.tool_calls} |",
        f"| 工具准确率 | {metrics.tool_accuracy:.1%} |",
        f"| 引用正确率 | {metrics.citation_accuracy:.1%} ({metrics.citation_cases} 个引用样本) |",
        f"| P50 延迟 | {metrics.p50_duration_ms} ms |",
        f"| P95 延迟 | {metrics.p95_duration_ms} ms |",
        f"| 单任务成本 | {'未计量（本地规则模式）' if not metrics.cost_metered else metrics.cost_per_task} |",
        "",
        "## 分类通过率",
        "",
        "| 类别 | 通过 | 总数 |",
        "|------|------|------|",
    ]
    for category, bucket in sorted(metrics.by_category.items()):
        lines.append(f"| {category} | {bucket['passed']} | {bucket['total']} |")

    if report.baseline_comparison:
        comparison = report.baseline_comparison
        lines.extend([
            "",
            "## 基线对比",
            "",
            f"- 候选：`{comparison.candidate_name}`，基线：`{comparison.baseline_name}`",
            f"- 通过率变化：{comparison.pass_rate_delta:+.1%}",
            f"- 完成率变化：{comparison.completion_rate_delta:+.1%}",
            f"- 一次解决率变化：{comparison.first_time_resolution_delta:+.1%}",
            f"- P50 延迟变化：{comparison.p50_duration_delta_ms} ms",
            f"- P95 延迟变化：{comparison.p95_duration_delta_ms} ms",
            f"- 候选回归样本：{comparison.candidate_regressions or '无'}",
        ])

    if report.retrieval_metrics:
        retrieval = report.retrieval_metrics
        lines.extend([
            "",
            "## 检索质量",
            "",
            "| 指标 | 数值 |",
            "|------|------|",
            f"| 检索样本通过率 | {retrieval.recall_rate:.1%} ({retrieval.passed_cases}/{retrieval.total_cases}) |",
            f"| 版本正确率 | {retrieval.version_accuracy:.1%} |",
            f"| 越权召回数 | {retrieval.unauthorized_recalls}（必须为 0） |",
        ])
        for item in report.retrieval_evaluations:
            if not item.passed:
                lines.append(f"- 失败：{item.case_id}：{'；'.join(item.failures)}")

    if report.loadtest:
        load = report.loadtest
        lines.extend([
            "",
            "## 本地压测",
            "",
            "| 指标 | 数值 |",
            "|------|------|",
            f"| 混合任务数 | {load.total_tasks}（完成/预期失败 {load.completed_tasks}） |",
            f"| 总耗时 | {load.wall_time_ms} ms |",
            f"| 吞吐 | {load.throughput_per_second} 任务/秒 |",
            f"| P50 / P95 任务延迟 | {load.p50_duration_ms} / {load.p95_duration_ms} ms |",
            f"| 事件序号错误 | {load.event_sequence_errors} |",
            f"| 并发确认次数 / 实际预约数 | {load.idempotency_confirmations} / {load.idempotency_appointments}（必须为 1） |",
            f"| 压测结论 | {'通过' if load.passed else '未通过'} |",
        ])
        for item in load.unexpected_tasks:
            lines.append(f"- 异常任务：{item}")

    if report.review:
        review = report.review
        lines.extend([
            "",
            "## 可评审维度质量（LLM-as-judge）",
            "",
            "| 指标 | 数值 |",
            "|------|------|",
            f"| 评审材料数 | {review.total} |",
            f"| 已评审 / 未评审 | {review.reviewed} / {review.unreviewed} |",
            f"| 通过 / 未通过 | {review.passed} / {review.failed} |",
            f"| 评审来源 | {review.by_judge_type} |",
            f"| 人工校准抽样数 | {review.calibration_sample_size} |",
            f"| 人工校准一致率 | {review.calibration_agreement if review.calibration_agreement is not None else '未校准'} |",
        ])
        if review.unreviewed:
            lines.append("- 未配置评审模型的维度明确标记为未评审，不伪造模型评分。")

    lines.extend(["", "## Badcase 清单", ""])
    if not report.badcases:
        lines.append("无 Badcase，全部样本通过。")
    else:
        lines.extend(["| 样本 | 归因 | 失败原因 | 建议 |", "|------|------|----------|------|"])
        for badcase in report.badcases:
            failures = "；".join(badcase.failures)
            lines.append(f"| {badcase.case_id} | {badcase.attribution} | {failures} | {badcase.suggested_action} |")
    lines.extend([
        "",
        "## 闭环约束",
        "",
        "- 所有 Badcase 修复后必须保留在回归集，防止缺陷复发。",
        "- 稳定经验只能经人工审核后沉淀为 Skill，评估流程不自动修改生产规则。",
        "- 真实模型与向量服务联调前，本报告仅覆盖本地规则模式与 Mock 边界。",
        "",
    ])
    return "\n".join(lines)


def save_markdown(report: EvaluationReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(report), encoding="utf-8")


def save_report(report: EvaluationReport, directory: Path) -> tuple[Path, Path]:
    json_path = directory / "evaluation-report.json"
    markdown_path = directory / "evaluation-report.md"
    save_json(report, json_path)
    save_markdown(report, markdown_path)
    return json_path, markdown_path
