"""Failures the API can explain. `code` is stable, so clients can rely on it."""

from http import HTTPStatus


class ApiError(Exception):
    status = HTTPStatus.INTERNAL_SERVER_ERROR
    code = "internal_error"


class Unauthorized(ApiError):
    status = HTTPStatus.UNAUTHORIZED
    code = "unauthorized"


class TaskNotFound(ApiError):
    status = HTTPStatus.NOT_FOUND
    code = "task_not_found"


class IdempotencyConflict(ApiError):
    status = HTTPStatus.CONFLICT
    code = "idempotency_key_reused"


class VersionConflict(ApiError):
    status = HTTPStatus.PRECONDITION_FAILED
    code = "version_conflict"


class VersionRequired(ApiError):
    status = HTTPStatus.PRECONDITION_REQUIRED
    code = "version_required"


class DatabaseUnavailable(ApiError):
    status = HTTPStatus.SERVICE_UNAVAILABLE
    code = "database_unavailable"
