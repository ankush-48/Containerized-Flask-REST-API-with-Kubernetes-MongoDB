"""Builds the application: request ids, limits, errors, logs and metrics around the routes."""

import re
from time import perf_counter
from uuid import uuid4

from flask import Flask, Response, g, jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from prometheus_client import CollectorRegistry, Counter, Histogram
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException

from .config import Settings
from .errors import ApiError
from .logs import log, request_id
from .repository import TaskRepository, connect
from .routes import task_routes

REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
PROBES = ("/health", "/ready")
MAX_BODY_BYTES = 16 * 1024


def failure(status: int, code: str, message: str, details: object = None) -> Response:
    error: dict[str, object] = {"code": code, "message": message, "requestId": request_id.get()}
    if details is not None:
        error["details"] = details
    response = jsonify({"error": error})
    response.status_code = status
    if status in (429, 503):
        response.headers["Retry-After"] = "5"
    return response


def create_app(
    settings: Settings,
    repository: TaskRepository | None = None,
    registry: CollectorRegistry | None = None,
) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES
    app.json.sort_keys = False  # type: ignore[attr-defined]
    repository = repository or TaskRepository(connect(settings), settings.mongo_database)

    registry = registry or CollectorRegistry()
    app.extensions["metrics"] = registry
    requests = Counter(
        "http_requests", "Requests", ["method", "route", "status"], registry=registry
    )
    latency = Histogram(
        "http_request_duration_seconds", "Request latency", ["route"], registry=registry
    )

    # Registered before the limiter, so refused requests get a request id and a log line too.
    @app.before_request
    def begin() -> None:
        g.started = perf_counter()
        sent = request.headers.get("X-Request-Id", "")
        request_id.set(sent if REQUEST_ID.fullmatch(sent) else uuid4().hex)

    @app.after_request
    def finish(response: Response) -> Response:
        seconds = perf_counter() - g.started
        route = request.url_rule.rule if request.url_rule else "unmatched"
        requests.labels(request.method, route, str(response.status_code)).inc()
        latency.labels(route).observe(seconds)
        fields = {
            "method": request.method,
            "route": route,
            "status": response.status_code,
            "ms": round(seconds * 1000, 1),
        }
        log.log(10 if route in PROBES else 20, "request", extra={"fields": fields})
        response.headers["X-Request-Id"] = request_id.get() or ""
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    limiter = Limiter(
        get_remote_address,
        app=app,
        storage_uri="memory://",
        default_limits=[settings.rate_limit],
        default_limits_exempt_when=lambda: request.path in PROBES,
    )
    app.extensions["task_api_limiter"] = limiter
    app.register_blueprint(task_routes(repository, settings.api_token))

    @app.get("/")
    def index() -> Response:
        return jsonify({"service": "task-api", "tasks": "/api/v1/tasks", "ready": "/ready"})

    @app.get("/health")
    def health() -> Response:
        """Liveness. It ignores the database, because restarting this pod would not fix one."""
        return jsonify({"status": "ok"})

    @app.get("/ready")
    def ready() -> Response:
        """Readiness. Without a database this pod should get no traffic."""
        repository.check()
        return jsonify({"status": "ready"})

    @app.errorhandler(ApiError)
    def known(error: ApiError) -> Response:
        if error.status >= 500:
            log.warning(error.code, extra={"fields": {"cause": repr(error.__cause__)}})
        return failure(error.status, error.code, str(error))

    @app.errorhandler(ValidationError)
    def invalid(error: ValidationError) -> Response:
        details = [
            {"field": ".".join(map(str, item["loc"])), "message": item["msg"]}
            for item in error.errors(include_url=False, include_input=False, include_context=False)
        ]
        return failure(422, "invalid_input", "Some fields are missing or wrong.", details)

    @app.errorhandler(HTTPException)
    def refused(error: HTTPException) -> Response:
        code = re.sub(r"\W+", "_", error.name.lower())
        response = failure(error.code or 500, code, error.description or error.name)
        if error.code == 405:
            response.headers.extend(error.get_headers())
            response.content_type = "application/json"
        return response

    @app.errorhandler(Exception)
    def unexpected(error: Exception) -> Response:
        log.error("unexpected failure", exc_info=error)
        return failure(500, "internal_error", "Something went wrong. Quote the request id.")

    return app
