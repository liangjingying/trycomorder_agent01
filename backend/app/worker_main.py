import asyncio
import logging
import signal
import time

from app.config import settings
from app.migration import assert_database_current
from app.services.artifacts import prepare_artifact_storage
from app.services.runner import run_task
from app.services.telemetry import configure_telemetry, shutdown_telemetry
from app.services.worker import PersistentWorker
from app.services.worker_coordination import prepare_worker_coordination, shutdown_worker_coordination


async def wait_for_database() -> None:
    deadline = time.monotonic() + settings.database_ready_timeout_seconds
    while True:
        try:
            assert_database_current()
            return
        except Exception:
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(0.2)


async def run_worker() -> None:
    configure_telemetry()
    await wait_for_database()
    prepare_artifact_storage()
    prepare_worker_coordination()
    worker = PersistentWorker(run_task, settings.worker_id)
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_stop(*_: object) -> None:
        loop.call_soon_threadsafe(stopped.set)

    for signal_name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signal_name, request_stop)

    await worker.start()
    print(f"Persistent worker {worker.id} ready", flush=True)
    try:
        await stopped.wait()
    finally:
        await worker.stop()
        shutdown_worker_coordination()
        print(f"Persistent worker {worker.id} stopped", flush=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        pass
    finally:
        shutdown_telemetry()


if __name__ == "__main__":
    main()
