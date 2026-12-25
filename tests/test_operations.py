"""How the service behaves for the platform: probes, failures, limits, logs, metrics, settings."""

from collections.abc import Callable
import json
import logging
from typing import Any
from unittest.mock import Mock

from flask import Flask
from flask.testing import FlaskClient
from prometheus_client import generate_latest
from pydantic import SecretStr, ValidationError
from pymongo.errors import AutoReconnect, NetworkTimeout
import pytest

from task_api.app import create_app
from task_api.config import Settings
from task_api.logs import JsonFormatter, configure_logging, log, request_id
from task_api.repository import TaskRepository, connect
from tests.conftest import AUTH, TOKEN

URL = "/api/v1/tasks"


@pytest.fixture
def records() -> Any:
    class Memory(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.lines: list[dict[str, Any]] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.lines.append(json.loads(JsonFormatter().format(record)))

    handler = Memory()
    log.addHandler(handler)
    log.setLevel("DEBUG")
    yield handler.lines
    log.removeHandler(handler)


def test_a_pod_without_a_database_is_alive_but_not_ready(settings: Settings) -> None:
    unreachable = settings.model_copy(update={"mongo_host": "127.0.0.1:1", "mongo_timeout_ms": 100})
    with connect(unreachable) as mongo:
        client = create_app(unreachable, TaskRepository(mongo, "tasks")).test_client()
        assert client.get("/health").status_code == 200
        ready = client.get("/ready")
        assert (ready.status_code, ready.headers["Retry-After"]) == (503, "5")
        assert ready.get_json()["error"]["code"] == "database_unavailable"
        assert client.get(URL).status_code == 503


def test_index_and_readiness(client: FlaskClient, repository: TaskRepository) -> None:
    assert client.get("/").get_json()["service"] == "task-api"
    assert client.get("/ready").status_code == 200
    names = {index["name"] for index in repository._tasks.list_indexes()}
    assert names == {"_id_", "status_1__id_-1", "idempotency.key_1"}


def flaky(real: Callable[..., Any], *failures: tuple[bool, Exception]) -> Callable[..., Any]:
    """Fail as scripted. True means the write was stored and only its reply was lost."""
    script = list(failures)

    def call(*args: Any, **kwargs: Any) -> Any:
        if script:
            stored, error = script.pop(0)
            if stored:
                real(*args, **kwargs)
            raise error
        return real(*args, **kwargs)

    return call


@pytest.mark.parametrize("stored", [True, False])
def test_a_lost_connection_is_retried_without_duplicates(
    client: FlaskClient, repository: TaskRepository, stored: bool
) -> None:
    real = repository._tasks
    repository._tasks = Mock(
        wraps=real, insert_one=flaky(real.insert_one, (stored, AutoReconnect("gone")))
    )
    response = client.post(
        URL, json={"title": "Once"}, headers={**AUTH, "Idempotency-Key": "retry-123"}
    )
    assert response.status_code == 201
    assert real.count_documents({}) == 1


def test_without_a_key_a_failed_write_is_reported_not_repeated(
    client: FlaskClient, repository: TaskRepository
) -> None:
    real = repository._tasks
    repository._tasks = Mock(
        wraps=real, insert_one=flaky(real.insert_one, (True, NetworkTimeout("slow")))
    )
    assert client.post(URL, json={"title": "Maybe"}, headers=AUTH).status_code == 503
    assert real.count_documents({}) == 1


def test_unexpected_errors_are_logged_and_not_described(
    client: FlaskClient, repository: TaskRepository, records: list[dict[str, Any]]
) -> None:
    repository._tasks = Mock(find_one=Mock(side_effect=RuntimeError("secret detail")))
    response = client.get(f"{URL}/{'0' * 24}", headers={"X-Request-Id": "trace-me-123"})
    assert response.status_code == 500
    assert "secret detail" not in response.text
    assert response.get_json()["error"]["requestId"] == "trace-me-123"
    failure = next(line for line in records if line["message"] == "unexpected failure")
    assert failure["requestId"] == "trace-me-123"
    assert "secret detail" in failure["exception"]


def test_logs_and_metrics_use_route_templates(app: Flask, records: list[dict[str, Any]]) -> None:
    client = app.test_client()
    client.get(f"{URL}/{'0' * 24}", headers={"X-Request-Id": "bad id\n"[:-1]})
    client.get("/wp-admin")
    client.get("/health")
    line = records[0]
    assert (line["route"], line["status"]) == ("/api/v1/tasks/<task_id>", 404)
    assert len(line["requestId"]) == 32
    assert records[-1]["level"] == "debug"
    text = generate_latest(app.extensions["metrics"]).decode()
    assert (
        'http_requests_total{method="GET",route="/api/v1/tasks/<task_id>",status="404"} 1.0' in text
    )
    assert 'route="unmatched"' in text
    assert "wp-admin" not in text


def test_rate_limit_spares_probes(settings: Settings, repository: TaskRepository) -> None:
    limited = settings.model_copy(update={"rate_limit": "2 per minute"})
    client = create_app(limited, repository).test_client()
    assert [client.get(URL).status_code for _ in range(3)] == [200, 200, 429]
    refused = client.get(URL)
    assert refused.get_json()["error"]["code"] == "too_many_requests"
    assert refused.headers["X-Request-Id"]
    assert client.get("/ready").status_code == 200


def test_wrong_method_lists_the_right_ones(client: FlaskClient) -> None:
    response = client.put(URL)
    assert response.status_code == 405
    assert "POST" in response.headers["Allow"]
    assert response.get_json()["error"]["code"] == "method_not_allowed"


def test_settings_require_a_strong_token_and_hide_it() -> None:
    with pytest.raises(ValidationError, match="api_token"):
        Settings(_env_file=None, api_token=SecretStr("short"))
    settings = Settings(_env_file=None, api_token=SecretStr(TOKEN))
    assert TOKEN not in repr(settings)


def test_credentials_are_checked_against_the_application_database(settings: Settings) -> None:
    client = connect(
        settings.model_copy(update={"mongo_user": "app", "mongo_password": SecretStr("p@ss/word")})
    )
    credentials = client.options.pool_options._credentials
    assert credentials is not None
    assert (credentials.username, credentials.password) == ("app", "p@ss/word")
    assert credentials.source == "tasks"
    client.close()


def test_log_lines_are_json(capsys: pytest.CaptureFixture[str]) -> None:
    root = logging.getLogger()
    before, level = root.handlers, root.level
    token = request_id.set("abc")
    try:
        configure_logging("INFO")
        log.info("hello", extra={"fields": {"port": 8000}})
    finally:
        root.handlers = before
        root.setLevel(level)
        request_id.reset(token)
    line = json.loads(capsys.readouterr().out)
    assert (line["message"], line["requestId"], line["port"]) == ("hello", "abc", 8000)
