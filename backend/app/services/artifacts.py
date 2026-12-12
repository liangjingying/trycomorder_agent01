import hashlib
import os
import re
import tempfile
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import TypeVar

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Artifact


T = TypeVar("T")


class ArtifactStorageError(RuntimeError):
    pass


class ArtifactObjectNotFound(ArtifactStorageError):
    pass


def artifact_key(artifact: Artifact, tenant_id: str) -> str:
    tenant = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:16]
    task = hashlib.sha256(artifact.task_id.encode("utf-8")).hexdigest()
    kind = re.sub(r"[^a-z0-9_-]", "-", artifact.kind.lower())
    return f"{settings.artifact_s3_key_prefix.strip('/')}/{tenant}/{task}/{kind}.md"


def set_metadata(artifact: Artifact, provider: str, key: str | None, payload: bytes) -> None:
    artifact.storage_provider = provider
    artifact.storage_key = key
    artifact.content_type = "text/markdown; charset=utf-8"
    artifact.size_bytes = len(payload)
    artifact.checksum_sha256 = hashlib.sha256(payload).hexdigest()


def verify_payload(artifact: Artifact, payload: bytes) -> str:
    if len(payload) != artifact.size_bytes:
        raise ArtifactStorageError("产物大小与元数据不一致，已停止交付。")
    if hashlib.sha256(payload).hexdigest() != artifact.checksum_sha256:
        raise ArtifactStorageError("产物校验和不一致，已停止交付。")
    return payload.decode("utf-8")


class DatabaseArtifactStorage:
    def prepare(self) -> None:
        return None

    def write(self, artifact: Artifact, tenant_id: str) -> None:
        if artifact.content is None:
            raise ArtifactStorageError("数据库产物缺少正文。")
        payload = artifact.content.encode("utf-8")
        set_metadata(artifact, "database", None, payload)

    def read(self, artifact: Artifact) -> str:
        if artifact.content is None:
            raise ArtifactStorageError("数据库产物正文缺失。")
        return verify_payload(artifact, artifact.content.encode("utf-8"))


class FilesystemArtifactStorage:
    def __init__(self):
        self.root = Path(settings.artifact_filesystem_root).resolve()

    def prepare(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.root, prefix=".write-check-", delete=True):
                pass
        except OSError as exc:
            raise ArtifactStorageError("本地产物目录不可写。") from exc

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        try:
            path.relative_to(self.root)
        except ValueError as exc:
            raise ArtifactStorageError("产物对象键超出存储目录。") from exc
        return path

    def write_bytes(self, key: str, payload: bytes) -> None:
        path = self._path(key)
        temporary_path = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".upload-", delete=False) as temporary:
                temporary.write(payload)
                temporary_path = Path(temporary.name)
            os.replace(temporary_path, path)
        except OSError as exc:
            raise ArtifactStorageError("产物写入本地对象存储失败。") from exc
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def read_bytes(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as exc:
            raise ArtifactObjectNotFound("文件产物不存在。") from exc
        except OSError as exc:
            raise ArtifactStorageError("文件产物读取失败。") from exc

    def delete_bytes(self, key: str) -> None:
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError as exc:
            raise ArtifactStorageError("文件产物删除失败。") from exc

    def write(self, artifact: Artifact, tenant_id: str) -> None:
        if artifact.content is None:
            raise ArtifactStorageError("文件产物缺少正文。")
        payload = artifact.content.encode("utf-8")
        key = artifact_key(artifact, tenant_id)
        self.write_bytes(key, payload)
        set_metadata(artifact, "filesystem", key, payload)
        artifact.content = None

    def read(self, artifact: Artifact) -> str:
        if not artifact.storage_key:
            raise ArtifactStorageError("文件产物缺少对象键。")
        return verify_payload(artifact, self.read_bytes(artifact.storage_key))


class S3ArtifactStorage:
    def __init__(self, client=None):
        if not settings.artifact_s3_bucket:
            raise ArtifactStorageError("S3 模式必须配置 AGENT_ARTIFACT_S3_BUCKET。")
        self.bucket = settings.artifact_s3_bucket
        self.client = client or boto3.client(
            "s3",
            region_name=settings.artifact_s3_region,
            endpoint_url=settings.artifact_s3_endpoint_url,
            config=Config(
                connect_timeout=settings.artifact_storage_timeout_seconds,
                read_timeout=settings.artifact_storage_timeout_seconds,
                retries={"max_attempts": 2},
            ),
        )

    def _execute(self, operation: Callable[[], T]) -> T:
        try:
            return operation()
        except (BotoCoreError, ClientError) as exc:
            raise ArtifactStorageError("S3 产物存储不可用。") from exc

    def prepare(self) -> None:
        self._execute(lambda: self.client.head_bucket(Bucket=self.bucket))

    def write_bytes(self, key: str, payload: bytes) -> None:
        checksum = hashlib.sha256(payload).hexdigest()
        self._execute(
            lambda: self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=payload,
                ContentType="text/markdown; charset=utf-8",
                Metadata={"sha256": checksum},
            )
        )

    def read_bytes(self, key: str) -> bytes:
        def read_object() -> bytes:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            body = response["Body"]
            try:
                return body.read()
            finally:
                body.close()

        try:
            return self._execute(read_object)
        except ArtifactStorageError as exc:
            error = exc.__cause__
            if isinstance(error, ClientError) and error.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                raise ArtifactObjectNotFound("S3 产物不存在。") from exc
            raise

    def delete_bytes(self, key: str) -> None:
        self._execute(lambda: self.client.delete_object(Bucket=self.bucket, Key=key))

    def write(self, artifact: Artifact, tenant_id: str) -> None:
        if artifact.content is None:
            raise ArtifactStorageError("S3 产物缺少正文。")
        payload = artifact.content.encode("utf-8")
        key = artifact_key(artifact, tenant_id)
        self.write_bytes(key, payload)
        set_metadata(artifact, "s3", key, payload)
        artifact.content = None

    def read(self, artifact: Artifact) -> str:
        if not artifact.storage_key:
            raise ArtifactStorageError("S3 产物缺少对象键。")
        return verify_payload(artifact, self.read_bytes(artifact.storage_key))


@lru_cache
def get_artifact_storage(provider: str | None = None):
    selected = provider or settings.artifact_storage_provider
    if selected == "filesystem":
        return FilesystemArtifactStorage()
    if selected == "s3":
        return S3ArtifactStorage()
    if selected == "database":
        return DatabaseArtifactStorage()
    raise ArtifactStorageError(f"未知产物存储类型：{selected}")


def prepare_artifact_storage() -> None:
    get_artifact_storage().prepare()


def save_artifact(db: Session, artifact: Artifact, tenant_id: str) -> Artifact:
    get_artifact_storage().write(artifact, tenant_id)
    db.add(artifact)
    return artifact


def read_artifact(artifact: Artifact) -> str:
    return get_artifact_storage(artifact.storage_provider).read(artifact)


def _external_storage(artifact: Artifact):
    if artifact.storage_provider == "database":
        raise ArtifactStorageError("数据库产物没有外部对象。")
    return get_artifact_storage(artifact.storage_provider)


def read_artifact_object(artifact: Artifact) -> bytes:
    if not artifact.storage_key:
        raise ArtifactStorageError("外部产物缺少对象键。")
    return _external_storage(artifact).read_bytes(artifact.storage_key)


def write_artifact_object(artifact: Artifact, payload: bytes) -> None:
    if not artifact.storage_key:
        raise ArtifactStorageError("外部产物缺少对象键。")
    _external_storage(artifact).write_bytes(artifact.storage_key, payload)


def delete_artifact_object(artifact: Artifact) -> None:
    if not artifact.storage_key:
        raise ArtifactStorageError("外部产物缺少对象键。")
    _external_storage(artifact).delete_bytes(artifact.storage_key)
