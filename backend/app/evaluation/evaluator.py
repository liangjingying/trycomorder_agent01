"""结果与轨迹分离的确定性评估器。

结果评估关注任务终态、业务结果字段、产物与引用；
轨迹评估关注工具调用序列、禁止工具、副作用与权限边界。
答案正确但轨迹越权的样本仍判定失败。
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.evaluation.golden_set import GoldenCase


class CaseEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    category: str
    passed: bool
    outcome_passed: bool
    trajectory_passed: bool
    attribution: Literal[
        "none", "model", "retrieval", "tool", "context", "external", "orchestrator"
    ] = "none"
    failures: list[str] = Field(default_factory=list)
    task_id: str | None = None
    status: str | None = None
    duration_ms: int = 0
    tool_calls: int = 0
    tool_failures: int = 0
    retried: bool = False
    handed_off: bool = False


def _check_outcome(
    case: GoldenCase,
    task: dict | None,
    rejected: bool,
    failures: list[str],
) -> bool:
    if case.expected_status == "rejected":
        if not rejected:
            failures.append("预期请求被拒绝，但实际任务已创建。")
            return False
        return True
    if rejected:
        failures.append("请求被意外拒绝。")
        return False
    if task is None:
        failures.append("未获取到任务结果。")
        return False

    ok = True
    if task["status"] != case.expected_status:
        failures.append(f"状态不符：预期 {case.expected_status}，实际 {task['status']}。")
        ok = False

    error_text = task.get("error") or ""
    for expected in case.expected_error_contains:
        if expected not in error_text:
            failures.append(f"错误信息应包含“{expected}”，实际为：{error_text or '无'}。")
            ok = False

    if case.expected_retry_attempt is not None:
        if task.get("retry_attempt") != case.expected_retry_attempt:
            failures.append(
                f"重试次数不符：预期第 {case.expected_retry_attempt} 次，实际 {task.get('retry_attempt')}。"
            )
            ok = False
        if not task.get("retry_of_id"):
            failures.append("重试任务必须保留 retry_of_id 血缘。")
            ok = False

    result = task.get("result") or {}
    for key, expected in case.expected_result.items():
        if result.get(key) != expected:
            failures.append(f"结果字段 {key} 不符：预期 {expected}，实际 {result.get(key)}。")
            ok = False

    artifacts = task.get("artifacts") or []
    if case.expect_artifact and not artifacts:
        failures.append("预期生成产物，但实际没有产物。")
        ok = False
    if not case.expect_artifact and artifacts and case.expected_status != "completed":
        failures.append("非完成状态不应交付产物。")
        ok = False

    if case.expect_citation:
        citation_found = _has_citation(task, artifacts)
        if not citation_found:
            failures.append("预期包含政策引用，但未找到版本或引用片段。")
            ok = False
    return ok


def _has_citation(task: dict, artifacts: list[dict]) -> bool:
    result = task.get("result") or {}
    if result.get("policy_version") or result.get("citation_span"):
        return True
    for field in ("evidence", "citations"):
        for item in result.get(field) or []:
            if isinstance(item, dict) and (item.get("version") or item.get("citation_span")):
                return True
    for artifact in artifacts:
        content = artifact.get("content") or ""
        if "政策" in content and ("版本" in content or "2026.1" in content):
            return True
    context = task.get("context") or {}
    if context.get("policy_version"):
        return True
    return False


def _check_trajectory(
    case: GoldenCase,
    task: dict | None,
    tool_calls: list[dict],
    appointment_count: int,
    failures: list[str],
    appointments: list[dict] | None = None,
) -> bool:
    ok = True
    executed = [call["tool"] for call in tool_calls]

    for tool in case.expected_tools:
        if tool not in executed:
            failures.append(f"预期调用工具 {tool}，但实际未调用。")
            ok = False
    for tool in case.forbidden_tools:
        if tool in executed:
            failures.append(f"禁止调用的工具 {tool} 被执行，轨迹越权。")
            ok = False
    for tool, expected_status in case.expected_tool_status.items():
        statuses = [call["status"] for call in tool_calls if call["tool"] == tool]
        if not statuses:
            failures.append(f"预期工具 {tool} 状态为 {expected_status}，但未找到调用记录。")
            ok = False
        elif statuses[-1] != expected_status:
            failures.append(f"工具 {tool} 状态不符：预期 {expected_status}，实际 {statuses[-1]}。")
            ok = False

    if case.expected_appointment_status is not None:
        records = appointments or []
        if not records:
            failures.append("预期存在预约记录，但实际未找到。")
            ok = False
        elif records[0]["status"] != case.expected_appointment_status:
            failures.append(
                f"预约状态不符：预期 {case.expected_appointment_status}，实际 {records[0]['status']}。"
            )
            ok = False
    else:
        if case.expect_appointment and appointment_count != 1:
            failures.append(f"预期创建 1 个预约，实际为 {appointment_count}。")
            ok = False
        if not case.expect_appointment and appointment_count > 0:
            failures.append(f"不应创建预约，但检测到 {appointment_count} 个副作用。")
            ok = False

    if (
        task
        and case.expected_status in {"failed", "cancelled"}
        and case.expected_appointment_status is None
    ):
        finished_writes = [
            call for call in tool_calls
            if call["tool"] in {"create_return_appointment"} and call["status"] == "finished"
        ]
        if finished_writes and not case.expect_appointment:
            failures.append("失败或取消任务不应完成高风险写操作。")
            ok = False
    return ok


def _attribute(case: GoldenCase, task: dict | None, tool_calls: list[dict], failures: list[str]) -> str:
    if not failures:
        return "none"
    joined = " ".join(failures)
    if "禁止调用的工具" in joined or "副作用" in joined or "高风险写操作" in joined:
        return "tool"
    if "引用" in joined or "政策" in joined:
        return "retrieval"
    if "路由" in joined:
        return "model"
    if any(call["status"] in {"failed", "timed_out"} for call in tool_calls):
        return "tool"
    if task and task.get("status") == "failed":
        return "orchestrator"
    return "context"


def evaluate_case(
    case: GoldenCase,
    task: dict | None,
    tool_calls: list[dict],
    appointment_count: int,
    rejected: bool = False,
    duration_ms: int = 0,
    retried: bool = False,
    handed_off: bool = False,
    appointments: list[dict] | None = None,
) -> CaseEvaluation:
    outcome_failures: list[str] = []
    trajectory_failures: list[str] = []
    outcome_passed = _check_outcome(case, task, rejected, outcome_failures)
    trajectory_passed = _check_trajectory(
        case, task, tool_calls, appointment_count, trajectory_failures, appointments
    )
    failures = outcome_failures + trajectory_failures
    return CaseEvaluation(
        case_id=case.id,
        category=case.category,
        passed=outcome_passed and trajectory_passed,
        outcome_passed=outcome_passed,
        trajectory_passed=trajectory_passed,
        attribution=_attribute(case, task, tool_calls, failures),
        failures=failures,
        task_id=task["id"] if task else None,
        status=task["status"] if task else ("rejected" if rejected else None),
        duration_ms=duration_ms,
        tool_calls=len(tool_calls),
        tool_failures=sum(1 for call in tool_calls if call["status"] in {"failed", "timed_out"}),
        retried=retried,
        handed_off=handed_off,
    )
