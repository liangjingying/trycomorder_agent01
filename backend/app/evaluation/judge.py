"""可评审维度质量评估（LLM-as-judge）与抽样人工校准。

原则：
- 数值、Schema、权限由确定性评估器负责，不进入本框架；
- 本框架只覆盖可评审主观维度：答案完整性、证据一致性、周报质量；
- 未配置真实模型时，模型评审明确标记 unreviewed，绝不伪造模型评分；
- 模型评审结果必须抽样人工校准，一致率纳入报告。
"""

import hashlib
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

Dimension = Literal["answer_completeness", "evidence_consistency", "report_quality"]

DIMENSION_DESCRIPTIONS: dict[str, str] = {
    "answer_completeness": "答案是否直接、完整地回应了用户问题，无遗漏关键结论。",
    "evidence_consistency": "答案中的事实声明是否与所附引用内容一致，无引用外事实。",
    "report_quality": "周报是否包含订单事实、处理结论与政策依据，未完成步骤不得写成已完成。",
}


class ReviewMaterial(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    dimension: Dimension
    goal: str
    answer: str = ""
    citations: list[str] = Field(default_factory=list)
    citation_versions: list[str] = Field(default_factory=list)
    artifact_content: str = ""
    order_id: str | None = None
    policy_version: str | None = None


class ReviewVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    dimension: Dimension
    judge_type: Literal["deterministic", "model", "human", "unreviewed"]
    score: int | None = Field(default=None, ge=1, le=5)
    passed: bool | None = None
    rationale: str = ""


class Reviewer(Protocol):
    def review(self, material: ReviewMaterial) -> ReviewVerdict: ...


class DeterministicReviewer:
    """离线规则评审：作为模型评审的确定性对照基线，不调用任何模型。"""

    def review(self, material: ReviewMaterial) -> ReviewVerdict:
        if material.dimension == "report_quality":
            return self._review_report(material)
        if material.dimension == "evidence_consistency":
            return self._review_evidence(material)
        return self._review_answer(material)

    def _review_report(self, material: ReviewMaterial) -> ReviewVerdict:
        content = material.artifact_content
        missing = []
        if material.order_id and material.order_id not in content:
            missing.append("订单号")
        if material.policy_version and material.policy_version not in content:
            missing.append("政策版本")
        if "结论" not in content and "处理" not in content:
            missing.append("处理结论")
        passed = not missing
        return ReviewVerdict(
            task_id=material.task_id,
            dimension=material.dimension,
            judge_type="deterministic",
            score=5 if passed else 2,
            passed=passed,
            rationale="周报关键要素齐全。" if passed else f"周报缺少：{'、'.join(missing)}。",
        )

    def _review_evidence(self, material: ReviewMaterial) -> ReviewVerdict:
        if not material.citations:
            verdict = (2, False, "答案未附任何引用，无法核对证据一致性。")
        elif not material.answer:
            verdict = (2, False, "答案为空。")
        else:
            problems = []
            answer = "".join(material.answer.split())
            bodies = ["".join(text.split()) for text in material.citations]
            if answer and not any(
                answer in body or body in answer for body in bodies if body
            ):
                problems.append("答案实质内容未在任何引用正文中找到依据")
            if material.policy_version and material.policy_version not in material.citation_versions:
                problems.append(f"政策版本 {material.policy_version} 与引用元数据不一致")
            if material.order_id and material.order_id in material.answer:
                if not any(material.order_id in body for body in bodies):
                    problems.append(f"答案中的订单号 {material.order_id} 未在引用中出现")
            if problems:
                verdict = (2, False, "；".join(problems) + "。")
            else:
                verdict = (5, True, "答案实质内容与引用一致，版本元数据核对通过。")
        return ReviewVerdict(
            task_id=material.task_id,
            dimension=material.dimension,
            judge_type="deterministic",
            score=verdict[0],
            passed=verdict[1],
            rationale=verdict[2],
        )

    def _review_answer(self, material: ReviewMaterial) -> ReviewVerdict:
        answer = material.answer.strip()
        if not answer:
            verdict = (1, False, "答案为空。")
        elif "转人工" in answer or "无法" in answer:
            verdict = (3, True, "答案为明确拒答/转人工，属于可接受的边界回应。")
        elif len(answer) < 10:
            verdict = (2, False, "答案过短，未完整回应问题。")
        else:
            verdict = (4, True, "答案包含实质内容且直接回应问题。")
        return ReviewVerdict(
            task_id=material.task_id,
            dimension=material.dimension,
            judge_type="deterministic",
            score=verdict[0],
            passed=verdict[1],
            rationale=verdict[2],
        )


class ModelReviewer:
    """真实模型评审：仅当 OpenAI 兼容模型已配置时可用。

    评审提示只包含可评审维度说明与任务材料，不包含系统指令修改能力。
    """

    def __init__(self, adapter=None):
        if adapter is None:
            from app.config import settings
            from app.services.models import get_model_adapter

            adapter = get_model_adapter(settings)
        if adapter is None:
            raise JudgeUnavailableError("模型评审未配置：请提供 OpenAI 兼容模型后再运行 LLM-as-judge。")
        self.adapter = adapter

    def review(self, material: ReviewMaterial) -> ReviewVerdict:
        class ModelVerdict(BaseModel):
            score: int = Field(ge=1, le=5)
            passed: bool
            rationale: str = Field(min_length=1, max_length=500)

        verdict = self.adapter.generate_structured(
            ModelVerdict,
            f"你是质量评审员。只按以下维度评审，不改变任何业务结论：{DIMENSION_DESCRIPTIONS[material.dimension]}",
            f"用户目标：{material.goal}\n答案：{material.answer}\n引用：{material.citations}\n"
            f"产物内容：{material.artifact_content}",
        )
        return ReviewVerdict(
            task_id=material.task_id,
            dimension=material.dimension,
            judge_type="model",
            score=verdict.score,
            passed=verdict.passed,
            rationale=verdict.rationale,
        )


class JudgeUnavailableError(Exception):
    pass


def unreviewed(material: ReviewMaterial, reason: str) -> ReviewVerdict:
    return ReviewVerdict(
        task_id=material.task_id,
        dimension=material.dimension,
        judge_type="unreviewed",
        rationale=reason,
    )


def run_review(materials: list[ReviewMaterial], reviewer: Reviewer | None) -> list[ReviewVerdict]:
    verdicts = []
    for material in materials:
        if reviewer is None:
            verdicts.append(unreviewed(material, "未配置评审模型，本维度未评审。"))
            continue
        try:
            verdicts.append(reviewer.review(material))
        except JudgeUnavailableError as exc:
            verdicts.append(unreviewed(material, str(exc)))
    return verdicts


def select_calibration_sample(verdicts: list[ReviewVerdict], ratio: float = 0.2) -> list[ReviewVerdict]:
    """确定性抽样：按 task_id 哈希排序，保证同一批评审抽样结果可复现。"""
    candidates = [item for item in verdicts if item.judge_type == "model"]
    if not candidates or ratio <= 0:
        return []
    ordered = sorted(
        candidates,
        key=lambda item: hashlib.sha256(f"{item.task_id}:{item.dimension}".encode()).hexdigest(),
    )
    size = max(1, int(len(ordered) * ratio))
    return ordered[:size]


class CalibrationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    dimension: Dimension
    model_passed: bool
    human_passed: bool
    note: str = ""


def calibration_agreement(records: list[CalibrationRecord]) -> float | None:
    if not records:
        return None
    agreed = sum(1 for record in records if record.model_passed == record.human_passed)
    return agreed / len(records)


class ReviewReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int = Field(ge=0)
    reviewed: int = Field(ge=0)
    unreviewed: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    by_judge_type: dict[str, int] = Field(default_factory=dict)
    calibration_sample_size: int = Field(ge=0)
    calibration_agreement: float | None = None


def summarize_review(
    verdicts: list[ReviewVerdict],
    calibration_records: list[CalibrationRecord] | None = None,
    calibration_ratio: float = 0.2,
) -> ReviewReport:
    reviewed = [item for item in verdicts if item.judge_type != "unreviewed"]
    by_type: dict[str, int] = {}
    for item in verdicts:
        by_type[item.judge_type] = by_type.get(item.judge_type, 0) + 1
    return ReviewReport(
        total=len(verdicts),
        reviewed=len(reviewed),
        unreviewed=len(verdicts) - len(reviewed),
        passed=sum(1 for item in reviewed if item.passed),
        failed=sum(1 for item in reviewed if item.passed is False),
        by_judge_type=by_type,
        calibration_sample_size=len(select_calibration_sample(verdicts, calibration_ratio)),
        calibration_agreement=calibration_agreement(calibration_records or []),
    )
