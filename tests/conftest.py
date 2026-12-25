"""Tests run against a real MongoDB. Point TEST_MONGO_HOST at one, or use the default port."""

from collections.abc import Iterator
import os
from uuid import uuid4

from flask import Flask
from flask.testing import FlaskClient
from pydantic import SecretStr
from pymongo import MongoClient
from pymongo.errors import ServerSelectionTimeoutError
import pytest

from task_api.app import create_app
from task_api.config import Settings
from task_api.repository import TaskRepository

HOST = os.environ.get("TEST_MONGO_HOST", "localhost:27017")
TOKEN = "test-token-that-is-long-enough"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(scope="session")
def mongo() -> Iterator[MongoClient[dict[str, object]]]:
    client: MongoClient[dict[str, object]] = MongoClient(
        f"mongodb://{HOST}", serverSelectionTimeoutMS=3000
    )
    try:
        client.admin.command("ping")
    except ServerSelectionTimeoutError:
        pytest.exit(f"No MongoDB at {HOST}. Try: docker run -d -p 27017:27017 mongo:8.0", 2)
    yield client
    client.close()


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, mongo_host=HOST, api_token=SecretStr(TOKEN))


@pytest.fixture
def repository(mongo: MongoClient[dict[str, object]]) -> Iterator[TaskRepository]:
    database = f"test_{uuid4().hex[:12]}"
    repository = TaskRepository(mongo, database)
    repository.check()
    yield repository
    mongo.drop_database(database)


@pytest.fixture
def app(settings: Settings, repository: TaskRepository) -> Flask:
    return create_app(settings, repository)


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()
