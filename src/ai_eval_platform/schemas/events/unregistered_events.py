import re
from typing import Any

from pydantic import Field

from .common import AIEvent, declares_producer

UNREGISTERED = "UNREGISTERED"
MAX_EVENT_TYPE_LENGTH = 150
NAMESPACED_EVENT_TYPE_PATTERN = r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_.-]+$"

_NAMESPACED = re.compile(NAMESPACED_EVENT_TYPE_PATTERN[:-1] + r"\Z")
_VERSION = re.compile(r"\A[0-9]{1,9}\.[0-9]{1,9}\Z")


def is_namespaced_event_type(name: Any) -> bool:
    return (
        isinstance(name, str)
        and len(name) <= MAX_EVENT_TYPE_LENGTH
        and _NAMESPACED.match(name) is not None
    )


def names_unregistered_type(event_type: Any, schema_version: Any) -> bool:
    return (
        is_namespaced_event_type(event_type)
        and isinstance(schema_version, str)
        and _VERSION.match(schema_version) is not None
        and declares_producer(schema_version)
    )


class UnregisteredEvent(AIEvent):
    event_type: str = Field(
        ..., pattern=NAMESPACED_EVENT_TYPE_PATTERN, max_length=MAX_EVENT_TYPE_LENGTH
    )

    @property
    def registration(self) -> str:
        return UNREGISTERED


__all__ = [
    "MAX_EVENT_TYPE_LENGTH",
    "NAMESPACED_EVENT_TYPE_PATTERN",
    "UNREGISTERED",
    "UnregisteredEvent",
    "is_namespaced_event_type",
    "names_unregistered_type",
]
