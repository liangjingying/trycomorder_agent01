"""Badcase 归因清单与回归集闭环。

Badcase 修复后必须加入回归集；稳定经验只能经人工审核后沉淀为 Skill，
本模块只提供清单与建议，不自动修改生产规则或 Skill。
"""

from pydantic import BaseModel, ConfigDict, Field

from app.evaluation.evaluator import CaseEvaluation


class BadcaseRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    category: str
    attribution: str
    task_id: str | None
    failures: list[str]
    suggested_action: str
    regression_candidate: bool = True


SUGGESTED_ACTIONS = {
    "model": "检查路由与计划生成约束，将失败样本加入规划器回归测试。",
    "retrieval": "检查文档版本、ACL、有效期过滤与引用压缩，补充检索 Golden Set。",
    "tool": "检查工具 Schema、权限校验、幂等与副作用边界，补充工具失败关闭测试。",
    "context": "检查任务上下文传递与状态恢复，补充检查点兼容性测试。",
    "external": "检查外部依赖超时与权威状态核查，补充故障注入测试。",
    "orchestrator": "检查编排节点错误处理与验收逻辑，补充端到端失败测试。",
}


def collect_badcases(evaluations: list[CaseEvaluation]) -> list[BadcaseRecord]:
    records = []
    for item in evaluations:
        if item.passed:
            continue
        records.append(
            BadcaseRecord(
                case_id=item.case_id,
                category=item.category,
                attribution=item.attribution,
                task_id=item.task_id,
                failures=item.failures,
                suggested_action=SUGGESTED_ACTIONS.get(
                    item.attribution, "人工复核失败原因后再决定修复路径。"
                ),
                regression_candidate=True,
            )
        )
    return records


def regression_suite(evaluations: list[CaseEvaluation]) -> list[str]:
    """修复后的 Badcase 应保留在回归集中，防止缺陷复发。"""
    return sorted({item.case_id for item in evaluations if not item.passed})
