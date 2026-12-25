"""Time the application against MongoDB with 10,000 stored tasks.

TEST_MONGO_HOST=localhost:27017 python -m scripts.bench

Requests go straight into the app, so this measures our code and the database, not a web server.
"""

from collections.abc import Callable
import os
from time import perf_counter
from typing import Any

from flask.testing import FlaskClient
from pydantic import SecretStr
from pymongo import MongoClient

from task_api.app import create_app
from task_api.config import Settings
from task_api.repository import TaskRepository, now

TOKEN = "benchmark-token-long-enough"  # noqa: S105
URL = "/api/v1/tasks"
REQUESTS = 300


def main() -> None:
    settings = Settings(
        _env_file=None,
        mongo_host=os.environ.get("TEST_MONGO_HOST", "localhost:27017"),
        mongo_database="bench",
        api_token=SecretStr(TOKEN),
        rate_limit="1000000 per minute",
    )
    mongo: MongoClient[dict[str, Any]] = MongoClient(f"mongodb://{settings.mongo_host}")
    mongo.drop_database("bench")
    repository = TaskRepository(mongo, "bench")
    repository.check()
    moment = now()
    mongo["bench"]["tasks"].insert_many(
        {
            "title": f"Task {index}",
            "description": "",
            "status": ("todo", "doing", "done")[index % 3],
            "priority": "medium",
            "due_on": None,
            "version": 1,
            "created_at": moment,
            "updated_at": moment,
        }
        for index in range(10_000)
    )
    client: FlaskClient = create_app(settings, repository).test_client()
    headers = {"Authorization": f"Bearer {TOKEN}"}
    cursor = client.get(f"{URL}?status=done&limit=100").get_json()["nextCursor"]
    target = client.post(URL, json={"title": "Target"}, headers=headers).get_json()["id"]

    def update(index: int) -> Any:
        version = {"If-Match": f'"{index + 1}"'}
        body = {"title": f"Edit {index}"}
        return client.patch(f"{URL}/{target}", json=body, headers={**headers, **version})

    def create(index: int) -> Any:
        key = {"Idempotency-Key": f"bench-{index:06}"}
        return client.post(URL, json={"title": "New"}, headers={**headers, **key})

    operations: dict[str, Callable[[int], Any]] = {
        "Read one task": lambda _: client.get(f"{URL}/{target}"),
        "List 20 by status": lambda _: client.get(f"{URL}?status=done"),
        "List 20, deep in the list": lambda _: client.get(f"{URL}?status=done&cursor={cursor}"),
        "Create, with an idempotency key": create,
        "Update, with a version check": update,
    }
    print("| Operation | p50 | p95 |\n| --- | ---: | ---: |")
    for name, operation in operations.items():
        times = []
        for index in range(REQUESTS):
            started = perf_counter()
            response = operation(index)
            times.append((perf_counter() - started) * 1000)
            if response.status_code >= 300:
                raise SystemExit(f"{name}: {response.status_code} {response.text}")
        times.sort()
        p50, p95 = times[REQUESTS // 2], times[int(REQUESTS * 0.95)]
        print(f"| {name} | {p50:.1f} ms | {p95:.1f} ms |")
    mongo.drop_database("bench")
    mongo.close()


if __name__ == "__main__":
    main()
