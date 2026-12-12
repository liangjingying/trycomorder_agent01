"""评估 CLI：python -m app.evaluation [--baseline] [--output DIR]"""

import argparse
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
EVAL_DIR = BASE_DIR / ".evaluation"
EVAL_DIR.mkdir(exist_ok=True)
os.environ["AGENT_DATABASE_URL"] = f"sqlite:///{(EVAL_DIR / 'evaluation.db').as_posix()}"
os.environ["AGENT_CHECKPOINT_DATABASE_URL"] = "sqlite://"
os.environ["AGENT_WORKER_MODE"] = "embedded"

from fastapi.testclient import TestClient

from app.config import settings
from app.db import Base, SessionLocal, engine
from app.evaluation.golden_set import GOLDEN_SET
from app.evaluation.judge import DeterministicReviewer, JudgeUnavailableError, ModelReviewer, run_review, summarize_review
from app.evaluation.loadtest import run_load_test
from app.evaluation.metrics import compare_baseline
from app.evaluation.report import build_report, save_report
from app.evaluation.retrieval import run_retrieval_suite
from app.evaluation.runner import EvaluationRunner
from app.main import app
from app.services.auth import seed_users
from app.services.demo_data import seed_demo_data
from app.services.knowledge_data import seed_knowledge
from app.services.skills import seed_skills


def reset_database() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_users(db)
        seed_demo_data(db)
        seed_knowledge(db)
        seed_skills(db)


def client_factory() -> TestClient:
    return TestClient(app)


def run_suite(mode: str) -> tuple[list, list]:
    runner = EvaluationRunner(client_factory, reset_database, SessionLocal)
    print(f"[评估] 开始运行 {mode} 模式，共 {len(GOLDEN_SET)} 个样本...")
    evaluations, materials = runner.run_all_full(GOLDEN_SET)
    passed = sum(1 for item in evaluations if item.passed)
    print(f"[评估] {mode} 完成：{passed}/{len(evaluations)} 通过")
    return evaluations, materials


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 Golden Set 评估并生成报告")
    parser.add_argument("--baseline", action="store_true", help="同时运行 legacy 基线并对比")
    parser.add_argument("--retrieval", action="store_true", help="运行检索质量专项评估")
    parser.add_argument("--loadtest", action="store_true", help="运行本地混合负载与幂等压测")
    parser.add_argument("--loadtest-tasks", type=int, default=16, help="压测混合任务数")
    parser.add_argument("--loadtest-concurrency", type=int, default=4, help="压测提交并发度")
    parser.add_argument("--review", action="store_true", help="运行可评审维度的确定性质量评审")
    parser.add_argument("--review-model", action="store_true", help="使用真实模型评审（未配置时标记未评审）")
    parser.add_argument("--output", type=Path, default=EVAL_DIR, help="报告输出目录")
    args = parser.parse_args()

    settings.orchestrator = "langgraph"
    candidate_evaluations, review_materials = run_suite("langgraph-rules")

    comparison = None
    if args.baseline:
        settings.orchestrator = "legacy"
        baseline_evaluations, _ = run_suite("legacy")
        comparison = compare_baseline(
            "langgraph-rules",
            build_report(candidate_evaluations).metrics,
            "legacy",
            build_report(baseline_evaluations).metrics,
            candidate_evaluations,
            baseline_evaluations,
        )
        settings.orchestrator = "langgraph"

    retrieval_evaluations = None
    if args.retrieval:
        print("[评估] 运行检索质量专项评估...")
        reset_database()
        with SessionLocal() as db:
            retrieval_evaluations = run_retrieval_suite(db)
        passed = sum(1 for item in retrieval_evaluations if item.passed)
        print(f"[评估] 检索评估完成：{passed}/{len(retrieval_evaluations)} 通过")

    loadtest_result = None
    if args.loadtest:
        print(f"[评估] 运行本地压测：{args.loadtest_tasks} 个混合任务，并发 {args.loadtest_concurrency}...")
        loadtest_result = run_load_test(
            client_factory,
            reset_database,
            SessionLocal,
            total_tasks=args.loadtest_tasks,
            concurrency=args.loadtest_concurrency,
        )
        print(f"[评估] 压测{'通过' if loadtest_result.passed else '未通过'}："
              f"吞吐 {loadtest_result.throughput_per_second} 任务/秒，"
              f"幂等确认 {loadtest_result.idempotency_confirmations} 次预约 {loadtest_result.idempotency_appointments} 个")

    review_report = None
    if args.review or args.review_model:
        reviewer = None
        if args.review_model:
            try:
                reviewer = ModelReviewer()
                print("[评估] 使用真实模型进行质量评审...")
            except JudgeUnavailableError as exc:
                print(f"[评估] {exc}")
        else:
            reviewer = DeterministicReviewer()
            print("[评估] 使用确定性规则进行质量评审...")
        verdicts = run_review(review_materials, reviewer)
        review_report = summarize_review(verdicts)
        print(f"[评估] 质量评审：{review_report.reviewed} 已评审、{review_report.unreviewed} 未评审、"
              f"{review_report.failed} 未通过")

    report = build_report(
        candidate_evaluations,
        baseline_comparison=comparison,
        retrieval_evaluations=retrieval_evaluations,
        loadtest=loadtest_result,
        review=review_report,
    )
    json_path, markdown_path = save_report(report, args.output)
    print(f"[评估] JSON 报告：{json_path}")
    print(f"[评估] Markdown 报告：{markdown_path}")

    if report.badcases:
        print(f"[评估] 发现 {len(report.badcases)} 个 Badcase：")
        for badcase in report.badcases:
            print(f"  - {badcase.case_id} [{badcase.attribution}]")
    ok = report.metrics.pass_rate == 1.0
    if report.retrieval_metrics:
        ok = ok and report.retrieval_metrics.unauthorized_recalls == 0
        ok = ok and report.retrieval_metrics.passed_cases == report.retrieval_metrics.total_cases
    if report.loadtest:
        ok = ok and report.loadtest.passed
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
