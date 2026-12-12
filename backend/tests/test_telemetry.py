from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from app.config import settings
from app.services.telemetry import configure_telemetry, shutdown_telemetry
from tests.test_auth import create_goal


def test_telemetry_is_disabled_without_losing_internal_trace(client):
    assert configure_telemetry() is None
    health = client.get("/health").json()
    assert health["telemetry"] == {
        "enabled": False,
        "exporter": "disabled",
        "service_name": "proposal-one-agent",
    }
    task = create_goal(client, "SO-1001")
    trace = client.get(f"/v1/tasks/{task['id']}/trace").json()
    assert trace["trace_id"] == task["trace_id"]
    assert trace["status"] == "completed"


def test_otel_exports_correlated_api_worker_graph_and_tool_spans(client, monkeypatch):
    monkeypatch.setattr(settings, "otel_enabled", True)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(SimpleSpanProcessor(exporter))
    try:
        task = create_goal(client, "SO-1001")
        failed = create_goal(client, "查询订单 SO-9999 并预约退货")
        provider.force_flush()
        spans = exporter.get_finished_spans()
        task_spans = [span for span in spans if span.attributes.get("app.task_id") == task["id"]]
        names = {span.name for span in task_spans}
        assert {
            "api.tasks.create",
            "worker.execute",
            "orchestrator.run",
            "orchestrator.node.query_order",
            "orchestrator.node.verifier",
            "tool.get_order",
        }.issubset(names)
        expected_trace_id = task["trace_id"].replace("-", "")
        assert all(format(span.context.trace_id, "032x") == expected_trace_id for span in task_spans)
        assert all(span.attributes.get("app.trace_id") == task["trace_id"] for span in task_spans)
        by_name = {span.name: span for span in task_spans}
        assert by_name["api.tasks.create"].parent is None
        assert by_name["worker.execute"].parent.span_id == by_name["api.tasks.create"].context.span_id
        assert by_name["orchestrator.run"].parent.span_id == by_name["worker.execute"].context.span_id
        assert by_name["tool.get_order"].parent.span_id == by_name["orchestrator.node.query_order"].context.span_id

        failed_spans = [span for span in spans if span.attributes.get("app.task_id") == failed["id"]]
        failed_tool = next(span for span in failed_spans if span.name == "tool.get_order")
        failed_run = next(span for span in failed_spans if span.name == "orchestrator.run")
        assert failed_tool.status.status_code == StatusCode.ERROR
        assert failed_run.status.status_code == StatusCode.ERROR
        assert client.get("/health").json()["telemetry"]["exporter"] == "otlp_http"
    finally:
        shutdown_telemetry()


def test_exporter_failure_does_not_change_business_result(client, monkeypatch):
    class FailingExporter:
        def export(self, spans):
            return SpanExportResult.FAILURE

        def shutdown(self):
            return None

    monkeypatch.setattr(settings, "otel_enabled", True)
    provider = configure_telemetry(SimpleSpanProcessor(FailingExporter()))
    try:
        task = create_goal(client, "SO-1001")
        assert task["status"] == "completed"
        assert task["result"]["order_id"] == "SO-1001"
        provider.force_flush()
    finally:
        shutdown_telemetry()
