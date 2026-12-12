import json

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from app.config import settings
from app.services.models import OpenAICompatibleAdapter
from app.services.planner import (
    PlanningError,
    create_after_sales_plan,
    default_after_sales_plan,
    route_goal,
    validate_after_sales_plan,
)


GOAL = "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报"


def test_router_distinguishes_simple_and_complex_tasks():
    assert route_goal("七天无理由退货政策是什么？") == "faq"
    assert route_goal("查询订单 SO-1001 当前状态") == "order_status"
    assert route_goal(GOAL) == "after_sales"
    assert route_goal("帮我写一首诗") == "unsupported"


def test_default_plan_has_parallelizable_reads_and_protected_write():
    plan = default_after_sales_plan()
    assert plan.steps[0].depends_on == []
    assert plan.steps[1].depends_on == []
    assert plan.steps[2].depends_on == ["query_order", "search_policy"]
    assert plan.steps[3].retry_policy == "never"
    assert plan.steps[3].compensation == "cancel_return_appointment"
    assert sum(step.budget for step in plan.steps) == plan.total_budget


def test_rejects_tool_outside_whitelist_and_insufficient_budget():
    invalid_tool = default_after_sales_plan().model_copy(deep=True)
    invalid_tool.steps[0].tool = "delete_order"
    with pytest.raises(PlanningError, match="白名单"):
        validate_after_sales_plan(invalid_tool)

    insufficient = default_after_sales_plan().model_copy(deep=True)
    insufficient.total_budget = 1
    with pytest.raises(PlanningError, match="预算"):
        validate_after_sales_plan(insufficient)

    missing_compensation = default_after_sales_plan().model_copy(deep=True)
    missing_compensation.steps[3].compensation = None
    with pytest.raises(PlanningError, match="补偿"):
        validate_after_sales_plan(missing_compensation)


def test_openai_compatible_adapter_requests_strict_structured_output():
    class Answer(BaseModel):
        model_config = ConfigDict(extra="forbid")

        text: str
        confidence: float = 1.0

    expected = Answer(text="已完成")
    captured = {}

    def respond(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers.get("Authorization")
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": expected.model_dump_json()}}]},
        )

    configured = settings.model_copy(
        update={"model_name": "demo-model", "model_api_key": "test-key", "model_base_url": "https://model.test/v1"}
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = OpenAICompatibleAdapter(configured, client=client)
        actual = adapter.generate_structured(Answer, "system", "user")

    assert actual == expected
    assert captured["authorization"] == "Bearer test-key"
    schema = captured["payload"]["response_format"]["json_schema"]["schema"]
    assert captured["payload"]["response_format"]["json_schema"]["strict"] is True
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["text", "confidence"]
    assert captured["payload"]["messages"][1]["content"] == "user"


def test_rule_mode_does_not_need_a_model():
    assert create_after_sales_plan(GOAL) == default_after_sales_plan()
