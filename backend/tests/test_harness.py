import pytest

from app.services.harness import AgentCall, runAgent


def call(cost=1, tool="get_order", args_hash="same") -> AgentCall:
    return AgentCall(tool=tool, argsHash=args_hash, cost=cost)


def test_completes_and_preserves_exact_budget():
    result = runAgent([call(), call(args_hash="other")], budget=2, K=4, M=2)
    assert result == {"status": "completed", "executed": [0, 1], "remaining": 0}


def test_stops_on_mth_repeat_without_charging_current_call():
    result = runAgent([call(), call(), call()], budget=10, K=4, M=3)
    assert result == {"status": "loop_detected", "executed": [0, 1], "remaining": 8}


def test_repeat_leaving_window_does_not_trigger_loop_guard():
    calls = [call(), call(args_hash="other"), call()]
    result = runAgent(calls, budget=10, K=2, M=2)
    assert result["status"] == "completed"
    assert result["executed"] == [0, 1, 2]


def test_stops_before_call_that_exceeds_remaining_budget():
    result = runAgent([call(cost=2), call(cost=2)], budget=3, K=4, M=3)
    assert result == {"status": "budget_exceeded", "executed": [0], "remaining": 1}


def test_zero_cost_calls_and_different_args_are_independent():
    result = runAgent([call(cost=0), call(cost=0, args_hash="different")], budget=0, K=4, M=2)
    assert result["status"] == "completed"
    assert result["remaining"] == 0


@pytest.mark.parametrize("budget,K,M", [(-1, 2, 2), (1, 0, 2), (1, 2, 0)])
def test_rejects_invalid_guard_configuration(budget, K, M):
    with pytest.raises(ValueError):
        runAgent([], budget=budget, K=K, M=M)


def test_rejects_negative_cost():
    with pytest.raises(ValueError):
        runAgent([call(cost=-1)], budget=1, K=2, M=2)
