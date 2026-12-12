import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select

from app.config import settings
from app.db import SessionLocal
from app.models import Artifact, ReturnAppointment, ToolCall
from app.services import graph_workflow, workflow
from app.services.business import BusinessError, HttpBusinessAdapter, get_business_adapter
from tests.conftest import wait_for_task
from tests.test_after_sales import create_task


POLICY = {
    "id": "return-policy",
    "version": "2026.1",
    "citation_span": "签收后七天内可申请退货。",
}


class MockBusinessService:
    def __init__(self):
        self.requests = []
        self.appointments = {}
        self.orders = {
            "SO-1001": {
                "id": "SO-1001",
                "customer_name": "远程客户",
                "product": "便携式显示器",
                "amount": 1299.0,
                "status": "delivered",
                "delivered_at": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat(),
            }
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("Authorization") != "Bearer test-business-key":
            return httpx.Response(401, json={"detail": "unauthorized"})
        if request.headers.get("X-Tenant-ID") != "tenant-a":
            return httpx.Response(404, json={"detail": "not found"})
        if request.method == "GET" and request.url.path.startswith("/orders/"):
            order_id = request.url.path.rsplit("/", 1)[-1]
            order = self.orders.get(order_id)
            return httpx.Response(200, json=order) if order else httpx.Response(404, json={"detail": "not found"})
        if request.method == "GET" and request.url.path.startswith("/return-appointments/"):
            order_id = request.url.path.rsplit("/", 1)[-1]
            appointment = self.appointments.get(order_id)
            return (
                httpx.Response(200, json=appointment)
                if appointment
                else httpx.Response(404, json={"detail": "not found"})
            )
        if request.method == "POST" and request.url.path == "/return-appointments":
            if request.headers.get("Idempotency-Key") != "return:SO-1001":
                return httpx.Response(400, json={"detail": "missing idempotency key"})
            payload = json.loads(request.content)
            order_id = payload["order_id"]
            existing = self.appointments.get(order_id)
            if existing:
                return httpx.Response(200, json={**existing, "duplicate_prevented": True})
            appointment = {
                "appointment_id": "remote-appointment-1",
                "order_id": order_id,
                "status": "scheduled",
                "duplicate_prevented": False,
            }
            self.appointments[order_id] = appointment
            return httpx.Response(201, json=appointment)
        if request.method == "POST" and request.url.path == "/return-appointments/SO-1001/cancel":
            if request.headers.get("Idempotency-Key") != "saga:return:SO-1001":
                return httpx.Response(400, json={"detail": "missing idempotency key"})
            appointment = self.appointments["SO-1001"]
            duplicate = appointment["status"] == "cancelled"
            appointment = {**appointment, "status": "cancelled", "duplicate_prevented": duplicate}
            self.appointments["SO-1001"] = appointment
            return httpx.Response(200, json=appointment)
        return httpx.Response(404, json={"detail": "not found"})


@pytest.fixture
def http_business(monkeypatch):
    monkeypatch.setattr(settings, "business_adapter", "http")
    monkeypatch.setattr(settings, "business_http_base_url", "https://business.example.test")
    monkeypatch.setattr(settings, "business_http_api_key", "test-business-key")
    service = MockBusinessService()
    client = httpx.Client(transport=httpx.MockTransport(service.handle))
    adapter = HttpBusinessAdapter(client)
    monkeypatch.setattr(graph_workflow, "get_business_adapter", lambda: adapter)
    monkeypatch.setattr(workflow, "get_business_adapter", lambda: adapter)
    yield service, adapter
    client.close()


def test_http_adapter_enforces_contract_tenant_auth_and_idempotency(http_business):
    service, adapter = http_business
    order = adapter.get_order("tenant-a", "SO-1001")
    eligibility = adapter.evaluate_return_eligibility("tenant-a", "SO-1001", POLICY)
    created = adapter.create_return_appointment("tenant-a", "SO-1001", "七天无理由退货")
    duplicate = adapter.create_return_appointment("tenant-a", "SO-1001", "七天无理由退货")
    found = adapter.find_return_appointment("tenant-a", "SO-1001")
    cancelled = adapter.cancel_return_appointment("tenant-a", "SO-1001", "售后后续步骤失败，执行 Saga 补偿。")
    repeated_cancel = adapter.cancel_return_appointment("tenant-a", "SO-1001", "售后后续步骤失败，执行 Saga 补偿。")

    assert order["customer_name"] == "远程客户"
    assert eligibility["eligible"] is True
    assert created["status"] == "scheduled"
    assert duplicate["duplicate_prevented"] is True
    assert found["appointment_id"] == "remote-appointment-1"
    assert cancelled["status"] == "cancelled"
    assert repeated_cancel["duplicate_prevented"] is True
    assert all(request.headers["X-Tenant-ID"] == "tenant-a" for request in service.requests)
    with pytest.raises(BusinessError, match="不存在"):
        adapter.get_order("tenant-b", "SO-1001")


def test_http_after_sales_completes_without_local_appointment(client, http_business):
    service, _ = http_business
    created = create_task(client, "SO-1001")
    assert created["status"] == "waiting_confirmation"

    confirmed = client.post(
        f"/v1/tasks/{created['id']}/confirm",
        json={"confirmed": True, "idempotency_key": "http-confirm-0001"},
    )
    assert confirmed.status_code == 200
    task = wait_for_task(client, created["id"])

    assert task["status"] == "completed"
    assert task["result"]["appointment_id"] == "remote-appointment-1"
    assert service.appointments["SO-1001"]["status"] == "scheduled"
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0
        assert db.scalar(select(func.count(Artifact.id)).where(Artifact.task_id == created["id"])) == 1


def test_http_report_failure_executes_remote_saga_compensation(client, http_business, monkeypatch):
    service, _ = http_business
    created = create_task(client, "SO-1001")

    def fail_report(*args):
        raise RuntimeError("报告服务不可用。")

    monkeypatch.setattr(graph_workflow, "create_report", fail_report)
    confirmed = client.post(
        f"/v1/tasks/{created['id']}/confirm",
        json={"confirmed": True, "idempotency_key": "http-saga-confirm-0001"},
    )
    assert confirmed.status_code == 200
    task = wait_for_task(client, created["id"])

    assert task["status"] == "failed"
    assert "已完成 1 项 Saga 补偿" in task["error"]
    assert service.appointments["SO-1001"]["status"] == "cancelled"
    with SessionLocal() as db:
        compensation = db.scalar(
            select(ToolCall).where(
                ToolCall.task_id == created["id"],
                ToolCall.tool == "cancel_return_appointment",
            )
        )
        assert compensation.status == "finished"
        assert compensation.receipt["status"] == "cancelled"
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0
        assert db.scalar(select(func.count(Artifact.id)).where(Artifact.task_id == created["id"])) == 0


@pytest.mark.parametrize("failure", ["http_500", "invalid_schema", "order_mismatch", "timeout"])
def test_http_adapter_rejects_failures_and_invalid_receipts(failure, monkeypatch):
    monkeypatch.setattr(settings, "business_http_base_url", "https://business.example.test")

    def handle(request: httpx.Request) -> httpx.Response:
        if failure == "http_500":
            return httpx.Response(500, json={"detail": "unavailable"})
        if failure == "timeout":
            raise httpx.ConnectTimeout("timed out", request=request)
        order = {
            "id": "SO-9999" if failure == "order_mismatch" else "SO-1001",
            "customer_name": "远程客户",
            "product": "便携式显示器",
            "amount": 1299.0,
            "status": "delivered",
            "delivered_at": None,
        }
        if failure == "invalid_schema":
            order["internal_note"] = "must not be accepted"
        return httpx.Response(200, json=order)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    adapter = HttpBusinessAdapter(client)
    expected = "HTTP 500" if failure == "http_500" else "连接失败" if failure == "timeout" else "Schema"
    with pytest.raises(BusinessError, match=expected):
        adapter.get_order("tenant-a", "SO-1001")
    client.close()


def test_http_adapter_requires_explicit_and_valid_configuration(monkeypatch):
    monkeypatch.setattr(settings, "business_adapter", "http")
    monkeypatch.setattr(settings, "business_http_base_url", None)
    with pytest.raises(BusinessError, match="BASE_URL"):
        get_business_adapter()

    monkeypatch.setattr(settings, "business_http_base_url", "file:///tmp/orders")
    with pytest.raises(BusinessError, match="http 或 https"):
        get_business_adapter()
