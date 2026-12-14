import random
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import wraps
from urllib.parse import unquote

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import TraceIdRatioBased
from opentelemetry.trace import SpanContext, TraceFlags

from app.config import settings


_provider: TracerProvider | None = None
_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def _parse_otlp_headers(raw: str | None) -> dict[str, str]:
    headers: dict[str, str] = {}
    if not raw:
        return headers
    for item in raw.split(","):
        name, separator, encoded_value = item.partition("=")
        name = name.strip()
        if not separator or not _HEADER_NAME.fullmatch(name) or name.lower() in headers:
            raise ValueError("OTLP 请求头格式无效，应使用逗号分隔的唯一 key=value 项。")
        value = unquote(encoded_value.strip())
        if not value or "\r" in value or "\n" in value:
            raise ValueError("OTLP 请求头值不能为空或包含换行。")
        headers[name.lower()] = value
    return headers


def configure_telemetry(processor: SpanProcessor | None = None) -> TracerProvider | None:
    global _provider
    if not settings.otel_enabled:
        return None
    if _provider is not None:
        return _provider

    resource = Resource.create(
        {
            "service.name": settings.otel_service_name,
            "service.version": "0.1.0",
        }
    )
    provider = TracerProvider(
        resource=resource,
        sampler=TraceIdRatioBased(settings.otel_sampling_ratio),
    )
    if processor is None:
        exporter = OTLPSpanExporter(
            endpoint=settings.otel_exporter_otlp_endpoint,
            headers=_parse_otlp_headers(settings.otel_exporter_otlp_headers),
            timeout=settings.otel_export_timeout_seconds,
        )
        processor = BatchSpanProcessor(exporter)
    provider.add_span_processor(processor)
    _provider = provider
    return provider


def shutdown_telemetry() -> None:
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None


def get_tracer() -> trace.Tracer:
    if _provider is not None:
        return _provider.get_tracer("proposal-one-agent")
    return trace.get_tracer("proposal-one-agent")


def _task_context(trace_id: str, parent_span_id: str | None, new_root: bool):
    try:
        otel_trace_id = uuid.UUID(trace_id).int
    except ValueError as exc:
        raise ValueError("任务 Trace ID 必须是 UUID。") from exc
    current = trace.get_current_span().get_span_context()
    if current.is_valid and current.trace_id == otel_trace_id:
        return None
    if new_root:
        return None
    try:
        span_id = int(parent_span_id, 16) if parent_span_id else random.getrandbits(64)
    except ValueError as exc:
        raise ValueError("父 Span ID 必须是 16 位十六进制字符串。") from exc
    if not 1 <= span_id <= 0xFFFFFFFFFFFFFFFF:
        raise ValueError("父 Span ID 必须是有效的 64 位标识。")
    parent = trace.NonRecordingSpan(
        SpanContext(
            trace_id=otel_trace_id,
            span_id=span_id,
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
    )
    return trace.set_span_in_context(parent)


@contextmanager
def observed_span(
    name: str,
    *,
    trace_id: str | None = None,
    parent_span_id: str | None = None,
    new_root: bool = False,
    attributes: dict | None = None,
) -> Iterator[trace.Span]:
    context = _task_context(trace_id, parent_span_id, new_root) if trace_id else None
    with get_tracer().start_as_current_span(
        name,
        context=context,
        attributes={"app.trace_id": trace_id, **(attributes or {})},
    ) as span:
        yield span


def trace_node(function, node_name: str | None = None):
    @wraps(function)
    def traced(state):
        trace_id = state.get("trace_id")
        if trace_id is None:
            from app.db import SessionLocal
            from app.models import Task

            with SessionLocal() as db:
                task = db.get(Task, state["task_id"])
                trace_id = task.trace_id if task else None
        with observed_span(
            f"orchestrator.node.{node_name or function.__name__}",
            trace_id=trace_id,
            attributes={"app.task_id": state["task_id"], "app.component": "orchestrator"},
        ):
            return function(state)

    return traced


def mark_task_failed(span: trace.Span, message: str) -> None:
    span.set_status(trace.Status(trace.StatusCode.ERROR, message))


def telemetry_status() -> dict:
    status = {
        "enabled": settings.otel_enabled,
        "exporter": "otlp_http" if settings.otel_enabled else "disabled",
        "service_name": settings.otel_service_name,
    }
    if settings.otel_enabled:
        status.update({"sampler": "trace_id_ratio", "sampling_ratio": settings.otel_sampling_ratio})
    return status
