import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import BaseModel
from sqlalchemy import func, select

from app.config import settings
from app.db import SessionLocal
from app.models import Artifact, ReturnAppointment, Task, ToolCall
from app.services import business, graph_workflow, workflow
from app.services.business import HttpBusinessAdapter
from app.services.cancellation import CancellableHTTPTransport, TaskCancelledError, current_task_cancellation
from app.services.embeddings import OpenAICompatibleEmbeddingAdapter
from app.services.models import OpenAICompatibleAdapter


@pytest.fixture
def blocking_http_service():
    request_started = threading.Event()
    release_response = threading.Event()

    class BlockingHandler(BaseHTTPRequestHandler):
        def handle_request(self):
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length:
                self.rfile.read(content_length)
            request_started.set()
            release_response.wait(5)
            try:
                body = b'{"id":"SO-1001","customer_name":"remote","product":"display","amount":1.0,"status":"delivered","delivered_at":null}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = handle_request
        do_POST = handle_request

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), BlockingHandler)
    server.daemon_threads = True
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    yield f"http://127.0.0.1:{server.server_port}", request_started, release_response
    release_response.set()
    server.shutdown()
    server.server_close()
    server_thread.join(timeout=2)


@pytest.mark.parametrize("adapter_kind", ["business", "model", "embedding"])
def test_http_adapters_abort_in_flight_requests_on_cancellation(
    adapter_kind, monkeypatch, blocking_http_service
):
    base_url, request_started, _ = blocking_http_service
    monkeypatch.setattr(settings, "business_http_base_url", base_url)
    monkeypatch.setattr(settings, "model_base_url", base_url)
    monkeypatch.setattr(settings, "model_name", "planner-test")
    monkeypatch.setattr(settings, "embedding_model_name", "embedding-test")

    class Payload(BaseModel):
        value: str

    if adapter_kind == "business":
        adapter = HttpBusinessAdapter()
        invoke = lambda: adapter.get_order("tenant-a", "SO-1001")
    elif adapter_kind == "model":
        adapter = OpenAICompatibleAdapter(settings)
        invoke = lambda: adapter.generate_structured(Payload, "system", "user")
    else:
        adapter = OpenAICompatibleEmbeddingAdapter(settings)
        invoke = lambda: adapter.embed(["text"])

    cancellation = threading.Event()
    errors = []

    def run_request():
        token = current_task_cancellation.set(cancellation)
        try:
            invoke()
        except Exception as exc:
            errors.append(exc)
        finally:
            current_task_cancellation.reset(token)

    request_thread = threading.Thread(target=run_request, daemon=True)
    request_thread.start()
    assert request_started.wait(2)
    cancellation.set()
    request_thread.join(timeout=2)

    assert not request_thread.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], TaskCancelledError)
    assert "已中止" in str(errors[0])


def test_worker_cancellation_aborts_real_business_http_request(
    client, monkeypatch, blocking_http_service
):
    base_url, request_started, release_response = blocking_http_service
    monkeypatch.setattr(settings, "business_adapter", "http")
    monkeypatch.setattr(settings, "business_http_base_url", base_url)
    monkeypatch.setattr(settings, "worker_lease_seconds", 0.3)
    monkeypatch.setattr(graph_workflow, "get_business_adapter", HttpBusinessAdapter)
    monkeypatch.setattr(workflow, "get_business_adapter", HttpBusinessAdapter)

    created = client.post(
        "/v1/tasks",
        json={"goal": "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报"},
    )
    assert created.status_code == 202
    task_id = created.json()["id"]
    assert request_started.wait(2)

    cancelled = client.post(f"/v1/tasks/{task_id}/cancel")
    assert cancelled.status_code == 200
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with SessionLocal() as db:
            current = db.get(Task, task_id)
            call = db.scalar(
                select(ToolCall).where(ToolCall.task_id == task_id, ToolCall.tool == "get_order")
            )
            if current.worker_id is None and call is not None and call.status == "cancelled":
                break
        time.sleep(0.01)

    with SessionLocal() as db:
        current = db.get(Task, task_id)
        call = db.scalar(select(ToolCall).where(ToolCall.task_id == task_id, ToolCall.tool == "get_order"))
        assert current.status == "cancelled"
        assert current.worker_id is None
        assert call.status == "cancelled"
        assert "已中止" in call.error
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0
        assert db.scalar(select(func.count(Artifact.id)).where(Artifact.task_id == task_id)) == 0
    assert not release_response.is_set()


def test_lease_loss_aborts_http_without_cancelling_recoverable_task(
    client, monkeypatch, blocking_http_service
):
    base_url, request_started, _ = blocking_http_service
    request_aborted = threading.Event()
    original_send = business.send_http_request

    def observed_send(*args, **kwargs):
        try:
            return original_send(*args, **kwargs)
        except TaskCancelledError:
            request_aborted.set()
            raise

    monkeypatch.setattr(settings, "business_adapter", "http")
    monkeypatch.setattr(settings, "business_http_base_url", base_url)
    monkeypatch.setattr(settings, "worker_lease_seconds", 0.3)
    monkeypatch.setattr(business, "send_http_request", observed_send)
    monkeypatch.setattr(graph_workflow, "get_business_adapter", HttpBusinessAdapter)
    monkeypatch.setattr(workflow, "get_business_adapter", HttpBusinessAdapter)

    created = client.post(
        "/v1/tasks",
        json={"goal": "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报"},
    )
    assert created.status_code == 202
    task_id = created.json()["id"]
    assert request_started.wait(2)

    with SessionLocal() as db:
        task = db.get(Task, task_id)
        task.worker_id = "replacement-worker"
        db.commit()

    assert request_aborted.wait(2)
    time.sleep(0.1)
    with SessionLocal() as db:
        current = db.get(Task, task_id)
        call = db.scalar(select(ToolCall).where(ToolCall.task_id == task_id, ToolCall.tool == "get_order"))
        assert current.status == "running"
        assert current.worker_id == "replacement-worker"
        assert current.error is None
        assert call.status == "called"
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0
        assert db.scalar(select(func.count(Artifact.id)).where(Artifact.task_id == task_id)) == 0


def test_cancellable_transport_completes_normal_request(monkeypatch, blocking_http_service):
    base_url, request_started, release_response = blocking_http_service
    release_response.set()
    monkeypatch.setattr(settings, "business_http_base_url", base_url)
    cancellation = threading.Event()
    token = current_task_cancellation.set(cancellation)
    try:
        order = HttpBusinessAdapter().get_order("tenant-a", "SO-1001")
    finally:
        current_task_cancellation.reset(token)

    assert request_started.is_set()
    assert order["id"] == "SO-1001"
    assert not cancellation.is_set()


def test_transport_shutdowns_socket_before_closing_active_connection():
    shutdowns = []
    closes = []

    class FakeSocket:
        def shutdown(self, how):
            shutdowns.append(how)

    class FakeStream:
        def get_extra_info(self, info):
            assert info == "socket"
            return FakeSocket()

    class FakeProtocol:
        _network_stream = FakeStream()

    class FakeConnection:
        _connection = FakeProtocol()

        def close(self):
            closes.append(True)

    CancellableHTTPTransport._close_connection(FakeConnection())

    assert shutdowns == [socket.SHUT_RDWR]
    assert closes == [True]
