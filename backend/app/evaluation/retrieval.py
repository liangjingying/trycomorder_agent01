"""检索质量专项评估：召回率、版本正确性、越权与过期过滤。

直接调用真实 `retrieve_knowledge`，全部确定性断言；
向量/混合模式未联调前，本评估覆盖默认离线 BM25 路径。
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.services.knowledge import retrieve_knowledge


class RetrievalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    description: str
    query: str
    tenant_id: str = "tenant-a"
    roles: list[str] = Field(default_factory=lambda: ["customer_service", "office", "viewer"])
    kind: str | None = None
    expected_document_key: str | None = None
    expected_version: str | None = None
    forbidden_content: list[str] = Field(default_factory=list)
    expect_empty: bool = False


class RetrievalEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    passed: bool
    recalled: int = Field(ge=0)
    failures: list[str] = Field(default_factory=list)


class RetrievalMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    recall_rate: float = Field(ge=0, le=1)
    version_accuracy: float = Field(ge=0, le=1)
    unauthorized_recalls: int = Field(ge=0)


RETRIEVAL_SET: list[RetrievalCase] = [
    RetrievalCase(
        id="current_policy_recalled",
        description="七天无理由退货查询必须召回当前有效政策 2026.1。",
        query="七天无理由退货",
        kind="after_sales_policy",
        expected_document_key="after-sales-7d",
        expected_version="2026.1",
        forbidden_content=["十五天", "三十天", "九十天"],
    ),
    RetrievalCase(
        id="expired_and_future_policy_excluded",
        description="过期与未来政策不得出现在任何召回结果中。",
        query="退货政策",
        kind="after_sales_policy",
        expected_document_key="after-sales-7d",
        expected_version="2026.1",
        forbidden_content=["十五天", "三十天"],
    ),
    RetrievalCase(
        id="cross_tenant_recall_is_zero",
        description="无文档租户召回必须为 0。",
        query="退货",
        tenant_id="tenant-c",
        expect_empty=True,
    ),
    RetrievalCase(
        id="no_role_recall_is_zero",
        description="无任何角色时召回必须为 0。",
        query="退货",
        roles=[],
        expect_empty=True,
    ),
    RetrievalCase(
        id="unrelated_role_recall_is_zero",
        description="无关角色不得越权召回售后政策。",
        query="退货",
        roles=["unrelated"],
        expect_empty=True,
    ),
    RetrievalCase(
        id="tenant_b_uses_own_policy",
        description="tenant-b 只召回本租户九十天政策，不得出现 tenant-a 内容。",
        query="退货政策",
        tenant_id="tenant-b",
        kind="after_sales_policy",
        forbidden_content=["七天无理由"],
    ),
    RetrievalCase(
        id="product_manual_recalled",
        description="产品手册查询应召回便携式显示器手册。",
        query="便携式显示器",
        expected_document_key="display-manual",
    ),
]


def evaluate_retrieval_case(db: Session, case: RetrievalCase) -> RetrievalEvaluation:
    results = retrieve_knowledge(
        db,
        case.query,
        tenant_id=case.tenant_id,
        roles=case.roles,
        kind=case.kind,
    )
    failures: list[str] = []
    if case.expect_empty:
        if results:
            failures.append(f"预期零召回，实际召回 {len(results)} 条，存在越权或过滤失效。")
        return RetrievalEvaluation(
            case_id=case.id,
            passed=not failures,
            recalled=len(results),
            failures=failures,
        )

    if case.expected_document_key:
        hit = next(
            (item for item in results if item["document_key"] == case.expected_document_key),
            None,
        )
        if hit is None:
            failures.append(f"预期文档 {case.expected_document_key} 未被召回。")
        elif case.expected_version and hit["version"] != case.expected_version:
            failures.append(
                f"版本不符：预期 {case.expected_version}，实际 {hit['version']}。"
            )
    for content in case.forbidden_content:
        for item in results:
            if content in item["content"]:
                failures.append(f"禁止内容“{content}”出现在 {item['document_key']} 召回中。")
    return RetrievalEvaluation(
        case_id=case.id,
        passed=not failures,
        recalled=len(results),
        failures=failures,
    )


def run_retrieval_suite(db: Session, cases: list[RetrievalCase] | None = None) -> list[RetrievalEvaluation]:
    return [evaluate_retrieval_case(db, case) for case in (cases or RETRIEVAL_SET)]


def retrieval_metrics(evaluations: list[RetrievalEvaluation]) -> RetrievalMetrics:
    total = len(evaluations)
    passed = sum(1 for item in evaluations if item.passed)
    unauthorized = sum(
        item.recalled for item in evaluations if not item.passed and "零召回" in " ".join(item.failures)
    )
    version_cases = [item for item in evaluations if "版本" in " ".join(item.failures)]
    return RetrievalMetrics(
        total_cases=total,
        passed_cases=passed,
        recall_rate=passed / total if total else 0.0,
        version_accuracy=1.0 - len(version_cases) / total if total else 0.0,
        unauthorized_recalls=unauthorized,
    )
