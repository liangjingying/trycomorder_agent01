import os
import time
from pathlib import Path

TEST_DATABASE_PATH = Path(__file__).resolve().parents[1] / ".pytest_cache" / "worker-test.db"
TEST_DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
os.environ["AGENT_DATABASE_URL"] = f"sqlite:///{TEST_DATABASE_PATH.as_posix()}"
os.environ["AGENT_CHECKPOINT_DATABASE_URL"] = "sqlite://"

import pytest
from fastapi.testclient import TestClient

from app.db import Base, SessionLocal, engine
from app.main import app
from app.services.auth import seed_users
from app.services.demo_data import seed_demo_data
from app.services.knowledge_data import seed_knowledge
from app.services.skills import seed_skills


def wait_for_task(client, task_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/v1/tasks/{task_id}")
        assert response.status_code == 200
        task = response.json()
        if task["status"] not in {"queued", "running"}:
            return task
        time.sleep(0.01)
    pytest.fail(f"任务 {task_id} 未在 {timeout} 秒内到达终态或确认点：{task}")


@pytest.fixture(scope="session", autouse=True)
def cleanup_test_database():
    yield
    engine.dispose()
    TEST_DATABASE_PATH.unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def reset_database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_users(db)
        seed_demo_data(db)
        seed_knowledge(db)
        seed_skills(db)
    yield


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        response = test_client.post(
            "/v1/auth/token",
            data={"username": "operator", "password": "Demo123!"},
        )
        assert response.status_code == 200
        test_client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
        yield test_client
