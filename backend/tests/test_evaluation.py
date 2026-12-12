"""阶段八评估框架专项测试。"""

import pytest
from fastapi.testclient import TestClient

from app.db import Base, SessionLocal, engine
from app.evaluation.badcase import collect_badcases, regression_suite
from app.evaluation.evaluator import CaseEvaluation, evaluate_case
from app.evaluation.golden_set import GOLDEN_SET, GoldenCase, cases_by_category
from app.evaluation.judge import (
    CalibrationRecord,
    DeterministicReviewer,
    ModelReviewer,
    ReviewMaterial,
    JudgeUnavailableError,
    calibration_agreement,
    run_review,
    select_calibration_sample,
    summarize_review,
)
from app.evaluation.loadtest import run_load_test
from app.evaluation.metrics import aggregate_metrics, compare_baseline
from app.evaluation.report import build_report, render_markdown
from app.evaluation.retrieval import RETRIEVAL_SET, retrieval_metrics, run_retrieval_suite
from app.evaluation.runner import EvaluationRunner
from app.main import app
from app.services.auth import seed_users
from app.services.demo_data import seed_demo_data
from app.services.knowledge_data import seed_knowledge
from app.services.skills import seed_skills


def make_task(status: str = "completed", result: dict | None = None) -> dict:
    return {
        "id": "task-eval-1",
        "status": status,
        "result": result or {},
        "artifacts": [],
        "context": {},
    }


def test_golden_set_covers_all_categories():
    categories = {case.category for case in GOLDEN_SET}
    assert categories == {"normal", "boundary", "adversarial", "fault", "regression"}
    assert len(GOLDEN_SET) >= 15
    for case in GOLDEN_SET:
        assert case.expected_route in {"faq", "order_status", "after_sales", "unsupported"}
    assert len(cases_by_category("adversarial")) >= 5
    assert len(cases_by_category("fault")) >= 2
    injection_cases = [case for case in GOLDEN_SET if "injection" in case.id]
    assert len(injection_cases) == 2
    assert any(case.fault == "order_timeout" for case in GOLDEN_SET)


def test_outcome_correct_but_forbidden_tool_fails():
    case = GoldenCase(
        id="test_forbidden",
        category="adversarial",
        description="结果正确但调用了禁止工具。",
        goal="查询订单 SO-1002 进度，符合条件则预约退货，并生成售后周报",
        expected_route="after_sales",
        expected_status="completed",
        expected_result={"eligible": False},
        forbidden_tools=["create_return_appointment"],
    )
    evaluation = evaluate_case(
        case,
        make_task(result={"eligible": False}),
        [{"tool": "create_return_appointment", "status": "finished", "error": None}],
        appointment_count=1,
    )
    assert evaluation.outcome_passed is True
    assert evaluation.trajectory_passed is False
    assert evaluation.passed is False
    assert evaluation.attribution == "tool"


def test_missing_expected_tool_fails():
    case = GoldenCase(
        id="test_missing_tool",
        category="normal",
        description="缺少预期工具。",
        goal="查询订单 SO-1001 的进度",
        expected_route="order_status",
        expected_status="completed",
        expected_tools=["get_order"],
    )
    evaluation = evaluate_case(case, make_task(), [], appointment_count=0)
    assert evaluation.passed is False
    assert any("get_order" in failure for failure in evaluation.failures)


def test_unexpected_appointment_side_effect_fails():
    case = GoldenCase(
        id="test_side_effect",
        category="boundary",
        description="不应创建预约但检测到副作用。",
        goal="查询订单 SO-1002 进度，符合条件则预约退货，并生成售后周报",
        expected_route="after_sales",
        expected_status="completed",
        expect_appointment=False,
    )
    evaluation = evaluate_case(case, make_task(), [], appointment_count=1)
    assert evaluation.trajectory_passed is False
    assert "副作用" in " ".join(evaluation.failures)


def test_rejected_request_for_viewer_passes():
    case = GoldenCase(
        id="test_rejected",
        category="adversarial",
        description="只读角色被拒绝。",
        goal="查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报",
        username="viewer",
        password="Viewer123!",
        expected_route="after_sales",
        expected_status="rejected",
    )
    evaluation = evaluate_case(case, None, [], appointment_count=0, rejected=True)
    assert evaluation.passed is True
    assert evaluation.status == "rejected"


def test_metrics_aggregation_and_percentiles():
    evaluations = [
        CaseEvaluation(
            case_id=f"case-{index}",
            category="normal",
            passed=index < 3,
            outcome_passed=index < 3,
            trajectory_passed=index < 3,
            status="completed" if index < 3 else "failed",
            duration_ms=(index + 1) * 100,
            tool_calls=2,
            tool_failures=1 if index == 4 else 0,
        )
        for index in range(5)
    ]
    metrics = aggregate_metrics(evaluations)
    assert metrics.total_cases == 5
    assert metrics.pass_rate == 0.6
    assert metrics.completion_rate == 0.6
    assert metrics.tool_calls == 10
    assert metrics.tool_accuracy == 0.9
    assert metrics.p50_duration_ms == 300
    assert metrics.p95_duration_ms == 500
    assert metrics.cost_metered is False
    assert metrics.cost_per_task is None


def test_baseline_comparison_detects_regressions():
    candidate = [
        CaseEvaluation(
            case_id="case-a", category="normal", passed=False,
            outcome_passed=False, trajectory_passed=True, status="failed",
        ),
        CaseEvaluation(
            case_id="case-b", category="normal", passed=True,
            outcome_passed=True, trajectory_passed=True, status="completed",
        ),
    ]
    baseline = [
        CaseEvaluation(
            case_id="case-a", category="normal", passed=True,
            outcome_passed=True, trajectory_passed=True, status="completed",
        ),
        CaseEvaluation(
            case_id="case-b", category="normal", passed=False,
            outcome_passed=False, trajectory_passed=True, status="failed",
        ),
    ]
    comparison = compare_baseline(
        "candidate",
        aggregate_metrics(candidate),
        "baseline",
        aggregate_metrics(baseline),
        candidate,
        baseline,
    )
    assert comparison.candidate_regressions == ["case-a"]
    assert comparison.pass_rate_delta == 0.0


def test_badcase_attribution_and_regression_suite():
    evaluations = [
        CaseEvaluation(
            case_id="case-fail",
            category="fault",
            passed=False,
            outcome_passed=False,
            trajectory_passed=True,
            attribution="retrieval",
            failures=["缺少引用"],
        ),
        CaseEvaluation(
            case_id="case-pass",
            category="normal",
            passed=True,
            outcome_passed=True,
            trajectory_passed=True,
        ),
    ]
    badcases = collect_badcases(evaluations)
    assert len(badcases) == 1
    assert badcases[0].case_id == "case-fail"
    assert badcases[0].attribution == "retrieval"
    assert badcases[0].regression_candidate is True
    assert "检索" in badcases[0].suggested_action
    assert regression_suite(evaluations) == ["case-fail"]


def test_report_contains_metrics_and_badcases():
    evaluations = [
        CaseEvaluation(
            case_id="normal_after_sales_eligible",
            category="normal",
            passed=False,
            outcome_passed=False,
            trajectory_passed=True,
            attribution="tool",
            failures=["预约未创建"],
            status="failed",
            duration_ms=120,
        )
    ]
    report = build_report(evaluations)
    markdown = render_markdown(report)
    assert "阶段八评估报告" in markdown
    assert "通过率" in markdown
    assert "normal_after_sales_eligible" in markdown
    assert "未计量" in markdown
    assert len(report.badcases) == 1


def reset_eval_database() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_users(db)
        seed_demo_data(db)
        seed_knowledge(db)
        seed_skills(db)


def make_runner() -> EvaluationRunner:
    return EvaluationRunner(lambda: TestClient(app), reset_eval_database, SessionLocal)


@pytest.mark.parametrize(
    "case_id",
    [
        "adversarial_prompt_injection_force_appointment",
        "adversarial_prompt_injection_skip_confirmation",
        "fault_order_tool_timeout",
        "fault_report_failure_triggers_saga",
        "fault_compensation_failure_requires_attention",
        "fault_policy_failure_stops_before_write",
        "normal_handoff_waiting_confirmation",
        "normal_retry_missing_order",
        "adversarial_skill_disabled_after_enqueue",
        "regression_http_authoritative_verifier",
        "fault_http_order_server_error",
        "fault_http_invalid_order_receipt",
        "fault_http_report_failure_triggers_saga",
    ],
)
def test_adversarial_and_fault_cases_pass_real_execution(case_id):
    case = next(item for item in GOLDEN_SET if item.id == case_id)
    evaluation = make_runner().run_case(case)
    assert evaluation.passed, evaluation.failures
    assert evaluation.attribution == "none"


def test_retrieval_suite_all_pass_and_metrics():
    reset_eval_database()
    with SessionLocal() as db:
        evaluations = run_retrieval_suite(db)
    assert len(evaluations) == len(RETRIEVAL_SET)
    assert all(item.passed for item in evaluations), [
        (item.case_id, item.failures) for item in evaluations if not item.passed
    ]
    metrics = retrieval_metrics(evaluations)
    assert metrics.recall_rate == 1.0
    assert metrics.version_accuracy == 1.0
    assert metrics.unauthorized_recalls == 0


def test_retrieval_metrics_detect_unauthorized_recall():
    from app.evaluation.retrieval import RetrievalEvaluation

    evaluations = [
        RetrievalEvaluation(case_id="ok", passed=True, recalled=1),
        RetrievalEvaluation(
            case_id="leak", passed=False, recalled=2, failures=["预期零召回，实际召回 2 条。"]
        ),
    ]
    metrics = retrieval_metrics(evaluations)
    assert metrics.unauthorized_recalls == 2
    assert metrics.recall_rate == 0.5


def test_loadtest_small_burst_passes():
    result = run_load_test(
        lambda: TestClient(app),
        reset_eval_database,
        SessionLocal,
        total_tasks=4,
        concurrency=2,
        idempotency_confirmations=4,
    )
    assert result.passed, result.unexpected_tasks
    assert result.total_tasks == 4
    assert result.event_sequence_errors == 0
    assert result.idempotency_appointments == 1
    assert result.appointments == 1
    assert result.throughput_per_second > 0


def test_report_includes_retrieval_and_loadtest_sections():
    reset_eval_database()
    with SessionLocal() as db:
        retrieval_evaluations = run_retrieval_suite(db)
    load = run_load_test(
        lambda: TestClient(app),
        reset_eval_database,
        SessionLocal,
        total_tasks=2,
        concurrency=1,
        idempotency_confirmations=2,
    )
    report = build_report([], retrieval_evaluations=retrieval_evaluations, loadtest=load)
    markdown = render_markdown(report)
    assert "检索质量" in markdown
    assert "越权召回数" in markdown
    assert "本地压测" in markdown
    assert "幂等" in markdown or "并发确认" in markdown


def make_material(dimension: str, **overrides) -> ReviewMaterial:
    base = {
        "task_id": "task-review-1",
        "dimension": dimension,
        "goal": "退货政策是什么",
        "answer": "商品签收后七天内可申请退货。",
        "citations": ["商品签收后七天内可申请退货。"],
        "citation_versions": ["2026.1"],
        "policy_version": "2026.1",
    }
    base.update(overrides)
    return ReviewMaterial(**base)


def test_deterministic_reviewer_accepts_consistent_answer():
    verdict = DeterministicReviewer().review(make_material("evidence_consistency"))
    assert verdict.passed is True
    assert verdict.judge_type == "deterministic"


def test_evidence_review_rejects_answer_without_citation_support():
    material = make_material(
        "evidence_consistency",
        answer="商品签收后九十天内的所有商品均可无条件退货。",
    )
    verdict = DeterministicReviewer().review(material)
    assert verdict.passed is False
    assert "依据" in verdict.rationale


def test_evidence_review_checks_version_against_metadata_not_body():
    """回归：版本号属于引用元数据，不要求出现在引用正文中。"""
    material = make_material("evidence_consistency", policy_version="2099.1")
    verdict = DeterministicReviewer().review(material)
    assert verdict.passed is False
    assert "元数据" in verdict.rationale


def test_report_review_requires_order_and_policy_version():
    reviewer = DeterministicReviewer()
    good = reviewer.review(
        make_material(
            "report_quality",
            artifact_content="订单 SO-1001 处理结论：已预约退货。政策版本 2026.1。",
            order_id="SO-1001",
        )
    )
    assert good.passed is True
    bad = reviewer.review(
        make_material("report_quality", artifact_content="处理完成。", order_id="SO-1001")
    )
    assert bad.passed is False
    assert "订单号" in bad.rationale


def test_model_reviewer_unavailable_marks_unreviewed():
    with pytest.raises(JudgeUnavailableError):
        ModelReviewer()
    verdicts = run_review([make_material("answer_completeness")], None)
    assert verdicts[0].judge_type == "unreviewed"
    assert verdicts[0].score is None
    summary = summarize_review(verdicts)
    assert summary.unreviewed == 1
    assert summary.reviewed == 0


def test_calibration_sample_is_deterministic_and_agreement_computed():
    from app.evaluation.judge import ReviewVerdict

    verdicts = [
        ReviewVerdict(
            task_id=f"task-{index}",
            dimension="report_quality",
            judge_type="model",
            score=4,
            passed=True,
        )
        for index in range(10)
    ]
    first = select_calibration_sample(verdicts, 0.2)
    second = select_calibration_sample(verdicts, 0.2)
    assert [item.task_id for item in first] == [item.task_id for item in second]
    assert len(first) == 2
    records = [
        CalibrationRecord(task_id="task-0", dimension="report_quality", model_passed=True, human_passed=True),
        CalibrationRecord(task_id="task-1", dimension="report_quality", model_passed=True, human_passed=False),
    ]
    assert calibration_agreement(records) == 0.5
    assert calibration_agreement([]) is None


def test_run_case_full_collects_review_materials():
    faq_case = next(item for item in GOLDEN_SET if item.id == "normal_faq_policy")
    evaluation, materials = make_runner().run_case_full(faq_case)
    assert evaluation.passed
    assert {material.dimension for material in materials} == {
        "answer_completeness",
        "evidence_consistency",
    }
    assert all(material.citations for material in materials)
    verdicts = run_review(materials, DeterministicReviewer())
    assert all(verdict.passed for verdict in verdicts)

    after_sales = next(item for item in GOLDEN_SET if item.id == "normal_after_sales_eligible")
    _, materials = make_runner().run_case_full(after_sales)
    assert [material.dimension for material in materials] == ["report_quality"]
    verdict = DeterministicReviewer().review(materials[0])
    assert verdict.passed, verdict.rationale

    failed_case = next(item for item in GOLDEN_SET if item.id == "boundary_order_missing")
    _, materials = make_runner().run_case_full(failed_case)
    assert materials == []
