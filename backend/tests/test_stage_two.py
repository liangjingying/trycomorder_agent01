import sqlite3
import threading

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from sqlalchemy import func, select

from app.config import settings
from app.db import SessionLocal
from app.models import Artifact, ReturnAppointment, Task, ToolCall
from app.services.business import LocalBusinessAdapter
from app.services.graph_workflow import after_sales_graph, build_after_sales_graph, run_graph_task
import app.services.graph_workflow as graph_workflow
from app.services.planner import default_after_sales_plan
from tests.conftest import wait_for_task
from tests.test_after_sales import create_task


class FakeAdapter:
    def __init__(self, plan=None):
        self.plan = plan or default_after_sales_plan()
        self.calls = 0

    def generate_structured(self, schema, system_prompt, user_prompt):
        self.calls += 1
        return self.plan


def use_model(monkeypatch, adapter):
    monkeypatch.setattr(settings, "model_provider", "openai")
    monkeypatch.setattr("app.services.planner.get_model_adapter", lambda _: adapter)


def test_langgraph_checkpoint_interrupts_and_resumes_confirmation(client):
    created = create_task(client, "SO-1001")
    config = {"configurable": {"thread_id": created["id"]}}
    interrupted = after_sales_graph.get_state(config)
    assert "approval" in interrupted.next
    assert interrupted.tasks[0].interrupts

    response = client.post(
        f"/v1/tasks/{created['id']}/confirm",
        json={"confirmed": True, "idempotency_key": "graph-confirm-0001"},
    )
    assert response.status_code == 200
    task = wait_for_task(client, created["id"])
    assert task["status"] == "completed"
    assert after_sales_graph.get_state(config).next == ()

    run_graph_task(created["id"])
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Artifact.id))) == 1
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 1


def test_model_planner_mode_completes_same_after_sales_scenario(client, monkeypatch):
    adapter = FakeAdapter()
    use_model(monkeypatch, adapter)
    created = create_task(client, "SO-1002")
    task = client.get(f"/v1/tasks/{created['id']}").json()
    assert task["status"] == "completed"
    assert task["context"]["plan"]["route"] == "after_sales"
    assert adapter.calls == 1


def test_invalid_model_plan_stops_before_any_tool_call(client, monkeypatch):
    plan = default_after_sales_plan().model_copy(deep=True)
    plan.steps[3].tool = "delete_order"
    use_model(monkeypatch, FakeAdapter(plan))
    created = create_task(client, "SO-1001")
    task = client.get(f"/v1/tasks/{created['id']}").json()
    assert task["status"] == "failed"
    assert "白名单" in task["error"]
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ToolCall.id))) == 0
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0


def test_legacy_orchestrator_remains_available(client, monkeypatch):
    monkeypatch.setattr(settings, "orchestrator", "legacy")
    created = create_task(client, "SO-1002")
    task = client.get(f"/v1/tasks/{created['id']}").json()
    assert task["status"] == "completed"
    assert task["result"]["eligible"] is False


def test_disk_checkpoint_reopens_and_completes_after_confirmation(tmp_path):
    with SessionLocal() as db:
        task = Task(goal="查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报")
        db.add(task)
        db.commit()
        task_id = task.id

    config = {"configurable": {"thread_id": task_id}}
    checkpoint_path = tmp_path / "reopen-checkpoints.db"
    first_connection = sqlite3.connect(checkpoint_path, check_same_thread=False)
    first_saver = SqliteSaver(first_connection)
    first_saver.setup()
    first_graph = build_after_sales_graph(first_saver)
    first_graph.invoke({"task_id": task_id, "goal": task.goal}, config=config)
    with SessionLocal() as db:
        assert db.get(Task, task_id).status == "waiting_confirmation"
    first_connection.close()

    with SessionLocal() as db:
        resumed = db.get(Task, task_id)
        resumed.status = "running"
        resumed.confirmation_key = "restart-confirm-0001"
        db.commit()

    second_connection = sqlite3.connect(checkpoint_path, check_same_thread=False)
    second_saver = SqliteSaver(second_connection)
    second_saver.setup()
    second_graph = build_after_sales_graph(second_saver)
    second_graph.invoke(Command(resume={"confirmed": True}), config=config)

    with SessionLocal() as db:
        completed = db.get(Task, task_id)
        assert completed.status == "completed"
        assert db.scalar(select(func.count(Artifact.id)).where(Artifact.task_id == task_id)) == 1
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 1
    second_connection.close()


def test_order_and_policy_reads_execute_in_parallel_before_eligibility(client, monkeypatch):
    order_started = threading.Event()
    policy_started = threading.Event()
    local = LocalBusinessAdapter()
    original_search = graph_workflow.search_current_policy

    class CoordinatedAdapter:
        def get_order(self, tenant_id, order_id):
            order_started.set()
            assert policy_started.wait(2), "政策读取未与订单读取并行进入"
            return local.get_order(tenant_id, order_id)

        def evaluate_return_eligibility(self, tenant_id, order_id, policy):
            return local.evaluate_return_eligibility(tenant_id, order_id, policy)

    def coordinated_search(db, query, tenant_id, roles):
        policy_started.set()
        assert order_started.wait(2), "订单读取未与政策读取并行进入"
        return original_search(db, query, tenant_id=tenant_id, roles=roles)

    monkeypatch.setattr(graph_workflow, "get_business_adapter", lambda: CoordinatedAdapter())
    monkeypatch.setattr(graph_workflow, "search_current_policy", coordinated_search)
    created = create_task(client, "SO-1002")

    assert created["status"] == "completed"
    assert order_started.is_set() and policy_started.is_set()
    assert created["steps"][0]["status"] == "completed"
    assert created["steps"][1]["status"] == "completed"
    assert created["steps"][2]["status"] == "completed"
    assert created["result"]["eligible"] is False
