import hashlib
import threading

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import Artifact, ReturnAppointment
from app.services.artifacts import (
    ArtifactStorageError,
    FilesystemArtifactStorage,
    get_artifact_storage,
    read_artifact,
)
from tests.conftest import wait_for_task


class FakeBody:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.closed = False

    def read(self) -> bytes:
        return self.payload

    def close(self) -> None:
        self.closed = True


class FakeS3Client:
    def __init__(self):
        self.objects = {}
        self.fail_writes = False
        self.block_writes = False
        self.write_started = threading.Event()
        self.write_release = threading.Event()
        self.write_finished = threading.Event()
        self.delete_finished = threading.Event()

    def head_bucket(self, Bucket: str):
        return {"Bucket": Bucket}

    def put_object(self, Bucket: str, Key: str, Body: bytes, **kwargs):
        if self.fail_writes:
            raise ClientError({"Error": {"Code": "503", "Message": "unavailable"}}, "PutObject")
        if self.block_writes:
            self.write_started.set()
            self.write_release.wait(timeout=5)
        self.objects[(Bucket, Key)] = Body
        self.write_finished.set()
        return {"ETag": "fake"}

    def get_object(self, Bucket: str, Key: str):
        try:
            payload = self.objects[(Bucket, Key)]
        except KeyError:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject") from None
        return {"Body": FakeBody(payload)}

    def delete_object(self, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)
        self.delete_finished.set()
        return {}


def login(client: TestClient) -> None:
    response = client.post("/v1/auth/token", data={"username": "operator", "password": "Demo123!"})
    assert response.status_code == 200
    client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"


def create_report_task(client: TestClient, order_id: str = "SO-1002") -> dict:
    response = client.post(
        "/v1/tasks",
        json={"goal": f"查询订单 {order_id} 进度，符合条件则预约退货，并生成售后周报"},
    )
    assert response.status_code == 202
    return wait_for_task(client, response.json()["id"])


@pytest.fixture
def filesystem_api(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "artifact_storage_provider", "filesystem")
    monkeypatch.setattr(settings, "artifact_filesystem_root", str(tmp_path / "objects"))
    get_artifact_storage.cache_clear()
    yield tmp_path / "objects"
    get_artifact_storage.cache_clear()


@pytest.fixture
def s3_api(monkeypatch):
    client = FakeS3Client()
    monkeypatch.setattr(settings, "artifact_storage_provider", "s3")
    monkeypatch.setattr(settings, "artifact_s3_bucket", "agent-test")
    monkeypatch.setattr(settings, "artifact_s3_key_prefix", "test-artifacts")
    monkeypatch.setattr("app.services.artifacts.boto3.client", lambda *args, **kwargs: client)
    get_artifact_storage.cache_clear()
    yield client
    get_artifact_storage.cache_clear()


def test_filesystem_report_roundtrip_and_tamper_rejection(filesystem_api):
    with TestClient(app) as client:
        login(client)
        task = create_report_task(client)
        assert task["status"] == "completed"
        content = task["artifacts"][0]["content"]
        artifact_id = task["artifacts"][0]["id"]
        assert client.get("/health").json()["artifact_storage"] == "filesystem"

        with SessionLocal() as db:
            artifact = db.get(Artifact, artifact_id)
            assert artifact.content is None
            assert artifact.storage_provider == "filesystem"
            assert artifact.size_bytes == len(content.encode("utf-8"))
            assert artifact.checksum_sha256 == hashlib.sha256(content.encode("utf-8")).hexdigest()
            object_path = filesystem_api / artifact.storage_key
        assert object_path.is_file()
        assert client.get(f"/v1/artifacts/{artifact_id}/download").text == content

        object_path.write_text("tampered", encoding="utf-8")
        assert client.get(f"/v1/artifacts/{artifact_id}/download").status_code == 503
        assert client.get(f"/v1/tasks/{task['id']}").status_code == 503


def test_s3_report_roundtrip_and_missing_object_rejection(s3_api):
    with TestClient(app) as client:
        login(client)
        task = create_report_task(client)
        assert task["status"] == "completed"
        artifact_id = task["artifacts"][0]["id"]
        content = task["artifacts"][0]["content"]
        assert len(s3_api.objects) == 1

        with SessionLocal() as db:
            artifact = db.get(Artifact, artifact_id)
            assert artifact.content is None
            assert artifact.storage_provider == "s3"
            object_key = (settings.artifact_s3_bucket, artifact.storage_key)
        assert client.get(f"/v1/artifacts/{artifact_id}/download").text == content

        del s3_api.objects[object_key]
        response = client.get(f"/v1/artifacts/{artifact_id}/download")
        assert response.status_code == 503
        assert "S3" in response.json()["detail"]


def test_s3_write_failure_stops_delivery_and_compensates_appointment(s3_api):
    s3_api.fail_writes = True
    with TestClient(app) as client:
        login(client)
        task = create_report_task(client, "SO-1001")
        assert task["status"] == "waiting_confirmation"
        response = client.post(
            f"/v1/tasks/{task['id']}/confirm",
            json={"confirmed": True, "idempotency_key": "s3-failure-0001"},
        )
        assert response.status_code == 200
        failed = wait_for_task(client, task["id"])
        assert failed["status"] == "failed"
        assert "S3" in failed["error"]

        with SessionLocal() as db:
            assert db.scalars(select(Artifact).where(Artifact.task_id == task["id"])).all() == []
            appointment = db.scalar(select(ReturnAppointment).where(ReturnAppointment.order_id == "SO-1001"))
            assert appointment.status == "cancelled"


def test_late_s3_write_cannot_commit_artifact_after_tool_timeout(s3_api, monkeypatch):
    with TestClient(app) as client:
        login(client)
        task = create_report_task(client, "SO-1001")
        assert task["status"] == "waiting_confirmation"
        s3_api.block_writes = True
        monkeypatch.setattr(settings, "tool_timeout_seconds", 0.05)
        response = client.post(
            f"/v1/tasks/{task['id']}/confirm",
            json={"confirmed": True, "idempotency_key": "s3-late-write-0001"},
        )
        assert response.status_code == 200
        assert s3_api.write_started.wait(timeout=5)
        failed = wait_for_task(client, task["id"])
        assert failed["status"] == "failed"
        s3_api.write_release.set()
        assert s3_api.write_finished.wait(timeout=5)
        assert s3_api.delete_finished.wait(timeout=5)

        with SessionLocal() as db:
            assert db.scalars(select(Artifact).where(Artifact.task_id == task["id"])).all() == []
        assert s3_api.objects == {}


def test_database_artifact_remains_readable_after_provider_switch(s3_api):
    content = "历史数据库产物"
    payload = content.encode("utf-8")
    artifact = Artifact(
        id="legacy-artifact",
        task_id="legacy-task",
        kind="report",
        title="历史周报",
        content=content,
        storage_provider="database",
        storage_key=None,
        size_bytes=len(payload),
        checksum_sha256=hashlib.sha256(payload).hexdigest(),
    )
    assert read_artifact(artifact) == content


def test_filesystem_rejects_object_key_outside_root(filesystem_api, tmp_path):
    storage = FilesystemArtifactStorage()
    storage.prepare()
    artifact = Artifact(
        id="unsafe-artifact",
        task_id="task",
        kind="report",
        title="周报",
        content=None,
        storage_provider="filesystem",
        storage_key="../outside.md",
        size_bytes=1,
        checksum_sha256=hashlib.sha256(b"x").hexdigest(),
    )
    with pytest.raises(ArtifactStorageError, match="超出存储目录"):
        storage.read(artifact)
