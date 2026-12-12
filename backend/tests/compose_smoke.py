import hashlib
import json
import os
import subprocess
import tempfile
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


BASE_URL = os.environ.get("AGENT_SMOKE_BASE_URL", "http://127.0.0.1:8080")
JAEGER_URL = os.environ.get("AGENT_JAEGER_BASE_URL", "http://127.0.0.1:16686")
REQUIRED_SPANS = {
    "api.tasks.create",
    "worker.execute",
    "orchestrator.run",
    "orchestrator.node.query_order",
    "tool.get_order",
}


def request(path, *, payload=None, form=None, token=None):
    headers = {}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if form is not None:
        data = urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urlopen(Request(BASE_URL + path, data=data, headers=headers), timeout=30) as response:
        return json.load(response)


def login():
    response = request(
        "/v1/auth/token",
        form={"username": "operator", "password": "Demo123!"},
    )
    return response["access_token"]


def run_goal(token, goal, expected_status):
    task = request("/v1/tasks", payload={"goal": goal}, token=token)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        task = request(f"/v1/tasks/{task['id']}", token=token)
        if task["status"] not in {"queued", "running"}:
            break
        time.sleep(0.25)
    assert task["status"] == expected_status, task
    return task


def verify_s3_artifact(token, task):
    artifact = task["artifacts"][0]
    with urlopen(
        Request(
            BASE_URL + f"/v1/artifacts/{artifact['id']}/download",
            headers={"Authorization": f"Bearer {token}"},
        ),
        timeout=30,
    ) as response:
        payload = response.read()
    assert payload.decode("utf-8") == artifact["content"]
    digest = hashlib.sha256(payload).hexdigest()
    script = """
import hashlib
import sys
from app.db import SessionLocal
from app.models import Artifact
from app.services.artifacts import read_artifact_object
with SessionLocal() as db:
    artifact = db.get(Artifact, sys.argv[1])
    assert artifact.storage_provider == "s3"
    assert artifact.content is None
    payload = read_artifact_object(artifact)
    assert hashlib.sha256(payload).hexdigest() == sys.argv[2]
"""
    subprocess.run(
        ["docker", "compose", "exec", "-T", "api", "python", "-", artifact["id"], digest],
        input=script,
        text=True,
        check=True,
    )
    return {"artifact_id": artifact["id"], "bytes": len(payload), "sha256": digest}


def attribute_values(attributes):
    values = {}
    for attribute in attributes or []:
        value = attribute["value"]
        values[attribute["key"]] = next(iter(value.values()), None)
    return values


def read_exported_spans():
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(
            ["docker", "compose", "cp", "otel-collector:/data/agent-traces.jsonl", directory],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        path = Path(directory) / "agent-traces.jsonl"
        documents = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    spans = []
    for document in documents:
        for resource_span in document.get("resourceSpans", []):
            resource = attribute_values(resource_span.get("resource", {}).get("attributes"))
            for scope_span in resource_span.get("scopeSpans", []):
                for span in scope_span.get("spans", []):
                    spans.append({**span, "attributes": attribute_values(span.get("attributes")), "resource": resource})
    return spans


def read_jaeger_spans(task):
    trace_id = task["trace_id"].replace("-", "")
    with urlopen(f"{JAEGER_URL}/api/traces/{trace_id}", timeout=10) as response:
        payload = json.load(response)
    if not payload.get("data"):
        return []
    trace = payload["data"][0]
    spans = []
    for span in trace["spans"]:
        attributes = {tag["key"]: tag["value"] for tag in span.get("tags", [])}
        parent = next((ref["spanID"] for ref in span.get("references", []) if ref["refType"] == "CHILD_OF"), "")
        process = trace["processes"][span["processID"]]
        spans.append(
            {
                "name": span["operationName"],
                "traceId": span["traceID"],
                "spanId": span["spanID"],
                "parentSpanId": parent,
                "attributes": attributes,
                "resource": {"service.name": process["serviceName"]},
                "status": {"code": 2 if attributes.get("error") is True else 0},
            }
        )
    return spans


def wait_for_jaeger(tasks):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            spans = [span for task in tasks for span in read_jaeger_spans(task)]
            if all(REQUIRED_SPANS.issubset({span["name"] for span in task_spans(spans, task)}) for task in tasks):
                return spans
        except (HTTPError, URLError, HTTPException, ConnectionError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(1)
    raise AssertionError("Jaeger did not return the required persisted spans before the deadline.")


def task_spans(spans, task):
    return [span for span in spans if span["attributes"].get("app.task_id") == task["id"]]


def wait_for_spans(tasks):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            spans = read_exported_spans()
            if all(REQUIRED_SPANS.issubset({span["name"] for span in task_spans(spans, task)}) for task in tasks):
                return spans
        except (FileNotFoundError, subprocess.CalledProcessError, json.JSONDecodeError):
            pass
        time.sleep(1)
    raise AssertionError("Collector did not receive the required spans before the deadline.")


def verify_trace_graph(spans, task):
    selected = task_spans(spans, task)
    by_name = {span["name"]: span for span in selected}
    expected_trace_id = task["trace_id"].replace("-", "")
    assert all(span["traceId"] == expected_trace_id for span in selected)
    assert not by_name["api.tasks.create"].get("parentSpanId")
    assert by_name["worker.execute"]["parentSpanId"] == by_name["api.tasks.create"]["spanId"]
    assert by_name["orchestrator.run"]["parentSpanId"] == by_name["worker.execute"]["spanId"]
    assert by_name["tool.get_order"]["parentSpanId"] == by_name["orchestrator.node.query_order"]["spanId"]
    services = {span["resource"].get("service.name") for span in selected}
    assert {"proposal-one-agent-api", "proposal-one-agent-worker"}.issubset(services), services


def verify_failed_trace(spans, task):
    selected = task_spans(spans, task)
    by_name = {span["name"]: span for span in selected}
    for name in ("tool.get_order", "orchestrator.run", "worker.execute"):
        assert by_name[name].get("status", {}).get("code") == 2, by_name[name]


def main():
    health = request("/health")
    assert health["database"] == "mysql", health
    assert health["auth_state"] == "redis", health
    assert health["worker"]["coordination"] == "redis", health
    assert health["artifact_storage"] == "s3", health
    assert health["telemetry"]["enabled"] is True, health
    token = login()

    completed = run_goal(token, "查询订单 SO-1002，执行售后并生成周报", "completed")
    artifact = verify_s3_artifact(token, completed)
    failed = run_goal(token, "查询订单 SO-9999 并预约退货", "failed")
    initial_spans = wait_for_spans([completed, failed])
    for task in (completed, failed):
        verify_trace_graph(initial_spans, task)
    verify_failed_trace(initial_spans, failed)
    jaeger_initial = wait_for_jaeger([completed, failed])
    for task in (completed, failed):
        verify_trace_graph(jaeger_initial, task)
    verify_failed_trace(jaeger_initial, failed)

    subprocess.run(["docker", "compose", "restart", "jaeger"], check=True)
    persisted_spans = wait_for_jaeger([completed, failed])
    for task in (completed, failed):
        verify_trace_graph(persisted_spans, task)
    verify_failed_trace(persisted_spans, failed)

    subprocess.run(["docker", "compose", "stop", "otel-collector"], check=True)
    try:
        isolated = run_goal(token, "SO-1002", "completed")
    finally:
        subprocess.run(["docker", "compose", "start", "otel-collector"], check=True)
    recovered = run_goal(token, "SO-1002", "completed")

    spans = wait_for_spans([recovered])
    verify_trace_graph(spans, recovered)
    recovered_jaeger = wait_for_jaeger([recovered])
    verify_trace_graph(recovered_jaeger, recovered)
    print(
        json.dumps(
            {
                "completed_task": completed["id"],
                "failed_task": failed["id"],
                "collector_outage_task": isolated["id"],
                "collector_recovery_task": recovered["id"],
                "artifact": artifact,
                "telemetry_spans": len(spans),
                "jaeger_persistence": "passed",
                "jaeger_spans": len(persisted_spans),
                "status": "passed",
            }
        )
    )


if __name__ == "__main__":
    main()
