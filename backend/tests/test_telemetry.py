import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from app.config import settings
from app.services.telemetry import _parse_otlp_headers, configure_telemetry, shutdown_telemetry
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


def test_zero_sampling_preserves_internal_trace_without_exporting_spans(client, monkeypatch):
    monkeypatch.setattr(settings, "otel_enabled", True)
    monkeypatch.setattr(settings, "otel_sampling_ratio", 0.0)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(SimpleSpanProcessor(exporter))
    try:
        task = create_goal(client, "SO-1001")
        assert task["status"] == "completed"
        provider.force_flush()
        assert exporter.get_finished_spans() == ()
        telemetry = client.get("/health").json()["telemetry"]
        assert telemetry["sampler"] == "trace_id_ratio"
        assert telemetry["sampling_ratio"] == 0.0
        internal = client.get(f"/v1/tasks/{task['id']}/trace").json()
        assert internal["trace_id"] == task["trace_id"]
        assert internal["status"] == "completed"
    finally:
        shutdown_telemetry()


def test_otlp_auth_headers_are_passed_only_to_exporter(client, monkeypatch):
    captured = {}

    class CapturingExporter:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def export(self, spans):
            return SpanExportResult.SUCCESS

        def shutdown(self):
            return None

        def force_flush(self, timeout_millis=30000):
            return True

    monkeypatch.setattr(settings, "otel_enabled", True)
    monkeypatch.setattr(
        settings,
        "otel_exporter_otlp_headers",
        "Authorization=Bearer%20secret%2Ctoken, X-Tenant-ID=tenant-a",
    )
    monkeypatch.setattr("app.services.telemetry.OTLPSpanExporter", CapturingExporter)
    configure_telemetry()
    try:
        assert captured["headers"] == {
            "authorization": "Bearer secret,token",
            "x-tenant-id": "tenant-a",
        }
        health = client.get("/health")
        assert health.status_code == 200
        assert "secret" not in health.text
        assert "authorization" not in health.text.lower()
    finally:
        shutdown_telemetry()


def test_invalid_otlp_headers_fail_closed():
    invalid_values = [
        "Authorization",
        "=value",
        "Authorization=one,authorization=two",
        "Authorization=bad%0D%0Avalue",
        "Bad Header=value",
    ]
    for value in invalid_values:
        with pytest.raises(ValueError, match="OTLP"):
            _parse_otlp_headers(value)
