import hashlib
from collections.abc import Callable
from functools import lru_cache
from typing import TypeVar

from redis import Redis
from redis.exceptions import RedisError

from app.config import settings


T = TypeVar("T")


class WorkerCoordinationUnavailable(RuntimeError):
    pass


class DatabaseWorkerCoordinator:
    def ping(self) -> None:
        return None

    def close(self) -> None:
        return None

    def acquire(self, task_id: str, owner: str, lease_seconds: float) -> bool:
        return True

    def renew(self, task_id: str, owner: str, lease_seconds: float) -> bool:
        return True

    def release(self, task_id: str, owner: str) -> None:
        return None

    def assert_owner(self, task_id: str, owner: str) -> None:
        return None

    def request_cancellation(self, task_id: str) -> None:
        return None

    def cancellation_requested(self, task_id: str) -> bool:
        return False


class RedisWorkerCoordinator:
    def __init__(self, client: Redis | None = None):
        self.client = client or Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=settings.redis_timeout_seconds,
            socket_connect_timeout=settings.redis_timeout_seconds,
        )
        self.renew_script = self.client.register_script(
            """
            if redis.call('GET', KEYS[1]) ~= ARGV[1] then
                return 0
            end
            return redis.call('PEXPIRE', KEYS[1], ARGV[2])
            """
        )
        self.release_script = self.client.register_script(
            """
            if redis.call('GET', KEYS[1]) == ARGV[1] then
                return redis.call('DEL', KEYS[1])
            end
            return 0
            """
        )

    def _execute(self, operation: Callable[[], T]) -> T:
        try:
            return operation()
        except RedisError as exc:
            raise WorkerCoordinationUnavailable("Redis Worker 协调服务不可用，请稍后重试。") from exc

    def _key(self, kind: str, task_id: str) -> str:
        digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
        return f"{settings.redis_key_prefix}:worker:{kind}:{digest}"

    def ping(self) -> None:
        self._execute(self.client.ping)

    def close(self) -> None:
        self.client.close()

    def acquire(self, task_id: str, owner: str, lease_seconds: float) -> bool:
        return bool(
            self._execute(
                lambda: self.client.set(
                    self._key("lease", task_id),
                    owner,
                    nx=True,
                    px=max(1, int(lease_seconds * 1000)),
                )
            )
        )

    def renew(self, task_id: str, owner: str, lease_seconds: float) -> bool:
        return bool(
            self._execute(
                lambda: self.renew_script(
                    keys=[self._key("lease", task_id)],
                    args=[owner, max(1, int(lease_seconds * 1000))],
                )
            )
        )

    def release(self, task_id: str, owner: str) -> None:
        self._execute(lambda: self.release_script(keys=[self._key("lease", task_id)], args=[owner]))

    def assert_owner(self, task_id: str, owner: str) -> None:
        current = self._execute(lambda: self.client.get(self._key("lease", task_id)))
        if current != owner:
            from app.services.worker import WorkerLeaseLostError

            raise WorkerLeaseLostError("Redis Worker 租约已失效或由其他 Worker 接管。")

    def request_cancellation(self, task_id: str) -> None:
        ttl_seconds = max(60.0, settings.tool_timeout_seconds + settings.worker_lease_seconds * 2)
        self._execute(
            lambda: self.client.set(
                self._key("cancel", task_id),
                "1",
                px=max(1, int(ttl_seconds * 1000)),
            )
        )

    def cancellation_requested(self, task_id: str) -> bool:
        return bool(self._execute(lambda: self.client.exists(self._key("cancel", task_id))))


@lru_cache
def get_worker_coordinator() -> DatabaseWorkerCoordinator | RedisWorkerCoordinator:
    if settings.worker_coordination_provider == "redis":
        return RedisWorkerCoordinator()
    return DatabaseWorkerCoordinator()


def prepare_worker_coordination() -> None:
    get_worker_coordinator().ping()


def notify_task_cancellation(task_id: str) -> None:
    get_worker_coordinator().request_cancellation(task_id)


def shutdown_worker_coordination() -> None:
    get_worker_coordinator().close()
    get_worker_coordinator.cache_clear()
