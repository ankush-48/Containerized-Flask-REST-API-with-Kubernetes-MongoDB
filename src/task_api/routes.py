"""HTTP only: read the request, call the repository, shape the reply."""

from collections.abc import Callable
from functools import wraps
from hmac import compare_digest
import re
from typing import ParamSpec

from flask import Blueprint, Response, jsonify, request, url_for
from pydantic import SecretStr
from werkzeug.exceptions import BadRequest

from .errors import Unauthorized, VersionRequired
from .repository import TaskRepository
from .schemas import NewTask, Schema, Task, TaskChanges, TaskQuery

IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_-]{8,64}")
VERSION = re.compile(r'"([1-9][0-9]{0,8})"')
P = ParamSpec("P")


def reply(value: Schema, status: int = 200) -> Response:
    response = jsonify(value.model_dump(mode="json", by_alias=True))
    response.status_code = status
    if isinstance(value, Task):
        response.set_etag(str(value.version))
    return response


def task_routes(repository: TaskRepository, token: SecretStr) -> Blueprint:
    routes = Blueprint("tasks", __name__, url_prefix="/api/v1/tasks")

    def writer(view: Callable[P, Response]) -> Callable[P, Response]:
        @wraps(view)
        def guarded(*args: P.args, **kwargs: P.kwargs) -> Response:
            sent = request.headers.get("Authorization", "").encode()
            if not compare_digest(sent, f"Bearer {token.get_secret_value()}".encode()):
                raise Unauthorized("Send the API token as 'Authorization: Bearer <token>'.")
            return view(*args, **kwargs)

        return guarded

    @routes.get("")
    def list_tasks() -> Response:
        return reply(repository.list(TaskQuery.model_validate(request.args.to_dict())))

    @routes.post("")
    @writer
    def create_task() -> Response:
        key = request.headers.get("Idempotency-Key")
        if key is not None and not IDEMPOTENCY_KEY.fullmatch(key):
            raise BadRequest("Idempotency-Key must be 8 to 64 letters, digits, '-' or '_'.")
        task, created = repository.create(NewTask.model_validate(request.get_json()), key)
        response = reply(task, 201 if created else 200)
        response.headers["Location"] = url_for("tasks.get_task", task_id=task.id)
        return response

    @routes.get("/<task_id>")
    def get_task(task_id: str) -> Response:
        return reply(repository.get(task_id))

    @routes.patch("/<task_id>")
    @writer
    def update_task(task_id: str) -> Response:
        expected = VERSION.fullmatch(request.headers.get("If-Match", ""))
        if not expected:
            raise VersionRequired('Send the version you last read, for example If-Match: "3".')
        changes = TaskChanges.model_validate(request.get_json())
        return reply(repository.update(task_id, changes, int(expected[1])))

    @routes.delete("/<task_id>")
    @writer
    def delete_task(task_id: str) -> Response:
        repository.delete(task_id)
        return Response(status=204)

    return routes
