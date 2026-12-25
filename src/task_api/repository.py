"""Everything that knows about MongoDB."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

from bson import ObjectId
from bson.codec_options import CodecOptions
from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from tenacity import Retrying, retry_if_exception_type, stop_after_attempt, wait_random_exponential

from .config import Settings
from .errors import DatabaseUnavailable, IdempotencyConflict, TaskNotFound, VersionConflict
from .schemas import NewTask, Status, Task, TaskChanges, TaskPage, TaskQuery

Document = dict[str, Any]


@contextmanager
def database_errors() -> Iterator[None]:
    try:
        yield
    except DuplicateKeyError:
        raise
    except PyMongoError as error:
        raise DatabaseUnavailable("The database is unavailable. Try again shortly.") from error


def connect(settings: Settings) -> MongoClient[Document]:
    """Connects lazily, so a pod can start before its database does."""
    credentials: dict[str, Any] = {}
    if settings.mongo_user and settings.mongo_password:
        credentials = {
            "username": settings.mongo_user,
            "password": settings.mongo_password.get_secret_value(),
            "authSource": settings.mongo_database,
        }
    return MongoClient(
        f"mongodb://{settings.mongo_host}",
        appname="task-api",
        serverSelectionTimeoutMS=settings.mongo_timeout_ms,
        timeoutMS=settings.mongo_timeout_ms,
        maxPoolSize=20,
        **credentials,
    )


def to_task(document: Document) -> Task:
    fields = {key: value for key, value in document.items() if key not in ("_id", "idempotency")}
    return Task(id=str(document["_id"]), **fields)


def now() -> datetime:
    """MongoDB stores milliseconds. Truncate here so the first reply matches later reads."""
    moment = datetime.now(UTC)
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


class TaskRepository:
    def __init__(self, client: MongoClient[Document], database: str) -> None:
        self._client = client
        options: CodecOptions[Document] = CodecOptions(tz_aware=True)
        self._tasks = client[database].get_collection("tasks", codec_options=options)
        self._prepared = False

    def check(self) -> None:
        """Reach the database, and create the indexes once. Safe to run from several pods."""
        with database_errors():
            self._client.admin.command("ping")
            if not self._prepared:
                self._tasks.create_index([("status", ASCENDING), ("_id", DESCENDING)])
                # Partial, because tasks created without a key must not collide with each other.
                self._tasks.create_index(
                    "idempotency.key",
                    unique=True,
                    partialFilterExpression={"idempotency.key": {"$exists": True}},
                )
                self._prepared = True

    def create(self, task: NewTask, key: str | None = None) -> tuple[Task, bool]:
        """Returns the task and whether this call created it."""
        moment = now()
        document: Document = {
            **task.model_dump(mode="json", by_alias=False),
            "status": Status.TODO.value,
            "version": 1,
            "created_at": moment,
            "updated_at": moment,
        }
        if key is None:
            with database_errors():
                self._tasks.insert_one(document)
            return to_task(document), True

        # With a key, a repeated insert is harmless, so a dropped connection can be retried here.
        digest = sha256(task.model_dump_json().encode()).hexdigest()
        document["idempotency"] = {"key": key, "digest": digest}
        try:
            for attempt in Retrying(
                retry=retry_if_exception_type(DatabaseUnavailable),
                stop=stop_after_attempt(3),
                wait=wait_random_exponential(multiplier=0.1, max=1),
                reraise=True,
            ):
                with attempt, database_errors():
                    self._tasks.insert_one(document)
            return to_task(document), True
        except DuplicateKeyError:
            with database_errors():
                saved = self._tasks.find_one({"idempotency.key": key})
            if saved is None or saved["idempotency"]["digest"] != digest:
                raise IdempotencyConflict(
                    "This Idempotency-Key was already used for a different task."
                ) from None
            # Our own first attempt may have been stored before its reply was lost.
            return to_task(saved), saved["_id"] == document["_id"]

    def get(self, task_id: str) -> Task:
        with database_errors():
            document = self._tasks.find_one({"_id": self._object_id(task_id)})
        if document is None:
            raise TaskNotFound("There is no task with this id.")
        return to_task(document)

    def list(self, query: TaskQuery) -> TaskPage:
        """Newest first. A cursor stays fast and stable where skipping rows would not."""
        criteria: Document = {}
        if query.status:
            criteria["status"] = query.status.value
        if query.priority:
            criteria["priority"] = query.priority.value
        if query.cursor:
            criteria["_id"] = {"$lt": ObjectId(query.cursor)}
        with database_errors():
            found = self._tasks.find(criteria).sort("_id", DESCENDING).limit(query.limit + 1)
            tasks = [to_task(document) for document in found]
        page = tasks[: query.limit]
        return TaskPage(items=page, next_cursor=page[-1].id if len(tasks) > query.limit else None)

    def update(self, task_id: str, changes: TaskChanges, version: int) -> Task:
        """Applies the change only if nobody else changed the task first."""
        identifier = self._object_id(task_id)
        fields = changes.model_dump(mode="json", by_alias=False, exclude_unset=True)
        with database_errors():
            document = self._tasks.find_one_and_update(
                {"_id": identifier, "version": version},
                {"$set": {**fields, "updated_at": now()}, "$inc": {"version": 1}},
                return_document=ReturnDocument.AFTER,
            )
        if document is None:
            current = self.get(task_id)
            raise VersionConflict(
                f"The task is now at version {current.version}. Read it again and retry."
            )
        return to_task(document)

    def delete(self, task_id: str) -> None:
        with database_errors():
            deleted = self._tasks.delete_one({"_id": self._object_id(task_id)}).deleted_count
        if not deleted:
            raise TaskNotFound("There is no task with this id.")

    @staticmethod
    def _object_id(value: str) -> ObjectId:
        if not ObjectId.is_valid(value):
            raise TaskNotFound("There is no task with this id.")
        return ObjectId(value)
