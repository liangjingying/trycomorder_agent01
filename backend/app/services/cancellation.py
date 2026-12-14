import socket
import threading
from collections.abc import Callable
from contextvars import ContextVar

import httpx


class TaskCancelledError(Exception):
    pass


class CancellableHTTPTransport(httpx.HTTPTransport):
    def __init__(self):
        super().__init__()
        self._closed = False

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self._closed:
            raise httpx.TransportError("任务已取消，HTTP 传输已关闭。")
        return super().handle_request(request)

    @staticmethod
    def _close_connection(connection) -> None:
        protocol = getattr(connection, "_connection", None)
        stream = getattr(protocol, "_network_stream", None)
        if stream is not None:
            network_socket = stream.get_extra_info("socket")
            if network_socket is not None:
                try:
                    network_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        connection.close()

    def close(self) -> None:
        self._closed = True
        for connection in self._pool.connections:
            self._close_connection(connection)
        super().close()


current_task_cancellation: ContextVar[threading.Event | None] = ContextVar(
    "current_task_cancellation", default=None
)


def send_http_request(
    request: Callable[[httpx.Client], httpx.Response],
    *,
    timeout: float,
    client: httpx.Client | None = None,
) -> httpx.Response:
    cancellation = current_task_cancellation.get()
    if cancellation is None:
        if client is not None:
            return request(client)
        with httpx.Client(timeout=timeout) as owned_client:
            return request(owned_client)

    if cancellation.is_set():
        raise TaskCancelledError("任务已取消，停止后续执行。")

    owned = client is None
    http_client = client or httpx.Client(timeout=timeout, transport=CancellableHTTPTransport())
    request_finished = threading.Event()

    def close_when_cancelled() -> None:
        while not request_finished.is_set():
            if cancellation.wait(0.02):
                while not request_finished.is_set():
                    http_client.close()
                    request_finished.wait(0.02)
                http_client.close()
                return

    watcher = threading.Thread(target=close_when_cancelled, name="http-cancellation", daemon=True)
    watcher.start()
    try:
        return request(http_client)
    except Exception as exc:
        if cancellation.is_set():
            raise TaskCancelledError("任务已取消，已中止进行中的 HTTP 调用。") from exc
        raise
    finally:
        request_finished.set()
        watcher.join(timeout=0.1)
        if owned:
            http_client.close()
