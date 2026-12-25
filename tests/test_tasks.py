"""The task API over HTTP, with a real database."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from flask import Flask
from flask.testing import FlaskClient
import pytest

from tests.conftest import AUTH

URL = "/api/v1/tasks"


def create(client: FlaskClient, **fields: Any) -> dict[str, Any]:
    response = client.post(URL, json={"title": "Write tests", **fields}, headers=AUTH)
    assert response.status_code == 201
    task: dict[str, Any] = response.get_json()
    return task


def test_a_task_from_creation_to_deletion(client: FlaskClient) -> None:
    created = client.post(
        URL, json={"title": "  Ship it ", "priority": "high", "dueOn": "2027-01-15"}, headers=AUTH
    )
    task = created.get_json()
    assert created.status_code == 201
    assert (task["title"], task["status"], task["version"]) == ("Ship it", "todo", 1)
    assert created.headers["Location"] == f"{URL}/{task['id']}"
    assert created.headers["ETag"] == '"1"'

    path = f"{URL}/{task['id']}"
    assert client.get(path).get_json() == task

    changed = client.patch(
        path, json={"status": "done", "dueOn": None}, headers={**AUTH, "If-Match": '"1"'}
    )
    after = changed.get_json()
    assert (after["status"], after["dueOn"], after["version"]) == ("done", None, 2)
    assert (after["title"], after["priority"]) == ("Ship it", "high")
    assert after["updatedAt"] >= task["updatedAt"]

    assert client.delete(path, headers=AUTH).status_code == 204
    assert client.get(path).status_code == 404
    assert client.delete(path, headers=AUTH).status_code == 404


def test_a_stale_change_is_refused(client: FlaskClient) -> None:
    path = f"{URL}/{create(client)['id']}"
    first = client.patch(path, json={"status": "doing"}, headers={**AUTH, "If-Match": '"1"'})
    second = client.patch(path, json={"status": "done"}, headers={**AUTH, "If-Match": '"1"'})
    assert (first.status_code, second.status_code) == (200, 412)
    assert second.get_json()["error"]["code"] == "version_conflict"
    assert client.get(path).get_json()["status"] == "doing"

    unversioned = client.patch(path, json={"status": "done"}, headers=AUTH)
    assert unversioned.status_code == 428
    missing = client.patch(
        f"{URL}/{'0' * 24}", json={"status": "done"}, headers={**AUTH, "If-Match": '"1"'}
    )
    assert missing.status_code == 404


def test_only_one_of_many_simultaneous_changes_wins(app: Flask) -> None:
    path = f"{URL}/{create(app.test_client())['id']}"

    def change(index: int) -> int:
        return (
            app.test_client()
            .patch(path, json={"title": f"Edit {index}"}, headers={**AUTH, "If-Match": '"1"'})
            .status_code
        )

    with ThreadPoolExecutor(8) as pool:
        results = sorted(pool.map(change, range(8)))
    assert results == [200] + [412] * 7


def test_retries_with_a_key_create_one_task(app: Flask) -> None:
    headers = {**AUTH, "Idempotency-Key": "order-12345"}

    def send(_: int) -> tuple[int, str]:
        response = app.test_client().post(URL, json={"title": "Once"}, headers=headers)
        return response.status_code, response.get_json()["id"]

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(send, range(8)))
    assert sorted(status for status, _ in results) == [200] * 7 + [201]
    assert len({identifier for _, identifier in results}) == 1

    client = app.test_client()
    reused = client.post(URL, json={"title": "Different"}, headers=headers)
    assert (reused.status_code, reused.get_json()["error"]["code"]) == (
        409,
        "idempotency_key_reused",
    )
    bad = client.post(URL, json={"title": "x"}, headers={**AUTH, "Idempotency-Key": "a b"})
    assert bad.status_code == 400


def test_pages_cover_everything_once_while_tasks_are_added(client: FlaskClient) -> None:
    expected = [create(client, title=f"Task {index}")["id"] for index in range(5)][::-1]
    seen: list[str] = []
    cursor = ""
    while True:
        page = client.get(f"{URL}?limit=2{cursor}").get_json()
        seen += [task["id"] for task in page["items"]]
        create(client, title="Added meanwhile")
        if not page["nextCursor"]:
            break
        cursor = f"&cursor={page['nextCursor']}"
    assert seen == expected


def test_filters(client: FlaskClient) -> None:
    create(client, title="low", priority="low")
    urgent = create(client, title="high", priority="high")
    client.patch(
        f"{URL}/{urgent['id']}", json={"status": "doing"}, headers={**AUTH, "If-Match": '"1"'}
    )

    def titles(query: str) -> list[str]:
        return [task["title"] for task in client.get(f"{URL}?{query}").get_json()["items"]]

    assert titles("priority=low") == ["low"]
    assert titles("status=doing") == ["high"]
    assert titles("status=doing&priority=low") == []


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, "title"),
        ({"title": "   "}, "title"),
        ({"title": "x" * 201}, "title"),
        ({"title": {"$gt": ""}}, "title"),
        ({"title": "x", "priority": "urgent"}, "priority"),
        ({"title": "x", "dueOn": "tomorrow"}, "dueOn"),
        ({"title": "x", "_id": "mine"}, "_id"),
        ({"title": "x", "version": 9}, "version"),
        ([], ""),
        ("text", ""),
    ],
)
def test_wrong_fields_are_named(client: FlaskClient, body: object, field: str) -> None:
    response = client.post(URL, json=body, headers=AUTH)
    error = response.get_json()["error"]
    assert (response.status_code, error["code"]) == (422, "invalid_input")
    assert error["details"][0]["field"] == field
    assert client.get(URL).get_json()["items"] == []


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "cursor=x", "status=lost", "sort=up"])
def test_wrong_queries_are_refused(client: FlaskClient, query: str) -> None:
    assert client.get(f"{URL}?{query}").status_code == 422


def test_an_empty_change_is_refused(client: FlaskClient) -> None:
    path = f"{URL}/{create(client)['id']}"
    for body in ({}, {"title": None}, {"createdAt": "2020-01-01"}):
        response = client.patch(path, json=body, headers={**AUTH, "If-Match": '"1"'})
        assert response.status_code == 422


def test_unreadable_requests(client: FlaskClient) -> None:
    text = client.post(URL, data="title=x", headers=AUTH)
    assert text.status_code == 415
    broken = client.post(URL, data="{", headers=AUTH, content_type="application/json")
    assert broken.status_code == 400
    large = client.post(URL, json={"title": "x", "description": "x" * 20_000}, headers=AUTH)
    assert large.status_code == 413
    for response in (text, broken, large):
        assert response.get_json()["error"]["requestId"] == response.headers["X-Request-Id"]
    assert client.get(f"{URL}/not-an-id").status_code == 404


@pytest.mark.parametrize("header", [None, "Bearer wrong", "Bearer ", "Basic dGVzdA==", "Bearer é"])
def test_changes_need_the_token(client: FlaskClient, header: str | None) -> None:
    headers = {"Authorization": header} if header else {}
    for method, path in (("post", URL), ("patch", f"{URL}/1"), ("delete", f"{URL}/1")):
        response = client.open(path, method=method.upper(), json={"title": "x"}, headers=headers)
        assert response.status_code == 401
