"""What clients may send and what they get back."""

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic.alias_generators import to_camel

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
ObjectIdText = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{24}$")]


class Status(StrEnum):
    TODO = "todo"
    DOING = "doing"
    DONE = "done"


class Priority(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Schema(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class NewTask(Schema):
    title: Title
    description: Description = ""
    priority: Priority = Priority.MEDIUM
    due_on: date | None = None


class TaskChanges(Schema):
    """Only the fields that were sent are changed."""

    title: Title = ""
    description: Description = ""
    status: Status = Status.TODO
    priority: Priority = Priority.MEDIUM
    due_on: date | None = None

    @model_validator(mode="after")
    def not_empty(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Send at least one field to change")
        return self


class TaskQuery(Schema):
    status: Status | None = None
    priority: Priority | None = None
    limit: int = Field(default=20, ge=1, le=100)
    cursor: ObjectIdText | None = None


class Task(Schema):
    id: str
    title: str
    description: str
    status: Status
    priority: Priority
    due_on: date | None
    version: int
    created_at: datetime
    updated_at: datetime


class TaskPage(Schema):
    items: list[Task]
    next_cursor: str | None
