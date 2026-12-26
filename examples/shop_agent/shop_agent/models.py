from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from smolagents import ChatMessage, Model
from smolagents.models import (
    ChatMessageToolCall,
    ChatMessageToolCallFunction,
    MessageRole,
)

from .script_sets import DEFAULT_SET, SCRIPT_SETS

Turn = list[dict[str, Any]]
Scripts = dict[str, list[Turn]]


class UnscriptedQuestionError(Exception):
    pass


class ScriptExhaustedError(Exception):
    pass


class RequestLimitReachedError(Exception):
    pass


class ProviderError(Exception):
    def __init__(
        self, message: str, *, repeatable: bool, detail: str | None = None
    ) -> None:
        super().__init__(message)
        self.repeatable = repeatable
        self.detail = detail


@dataclass(frozen=True)
class AnsweredCall:
    model_id: str | None
    requests: int
    latency_ms: float


@dataclass(frozen=True)
class AgentModel:
    model: Model
    model_id: str
    model_version: str | None
    provider: str | None


ModelFactory = Callable[[], AgentModel]


class ScriptedModel(Model):
    def __init__(self, scripts: Scripts) -> None:
        super().__init__(model_id="scripted-shop-model")
        self._scripts = scripts
        self._turn = 0

    def generate(
        self,
        messages: list[ChatMessage],
        stop_sequences: list[str] | None = None,
        response_format: dict[str, str] | None = None,
        tools_to_call_from: list[Any] | None = None,
        **kwargs: Any,
    ) -> ChatMessage:
        turns = self._scripts.get(_question(messages))

        if turns is None:
            raise UnscriptedQuestionError("The scripted model has no such question.")

        if self._turn >= len(turns):
            raise ScriptExhaustedError("The script has no further turn.")

        turn = turns[self._turn]
        self._turn += 1

        return ChatMessage(
            role=MessageRole.ASSISTANT,
            content="",
            tool_calls=[
                ChatMessageToolCall(
                    id=f"scripted-{index}",
                    type="function",
                    function=ChatMessageToolCallFunction(
                        name=call["tool"], arguments=dict(call["arguments"])
                    ),
                )
                for index, call in enumerate(turn, start=1)
            ],
        )


def _question(messages: list[ChatMessage]) -> str:
    prefix = "New task:\n"

    for message in messages:
        if message.role != MessageRole.USER or not isinstance(message.content, list):
            continue

        for part in message.content:
            text = part.get("text", "")

            if text.startswith(prefix):
                return text[len(prefix) :]

    raise UnscriptedQuestionError("The messages contain no task.")


def load_scripts(path: Path = SCRIPT_SETS[DEFAULT_SET].scripts) -> Scripts:
    entries = json.loads(path.read_text(encoding="utf-8"))
    scripts = {entry["question"]: entry["turns"] for entry in entries}

    if len(scripts) != len(entries):
        raise ValueError(f"{path.name} contains a question twice.")

    return scripts


def scripted_model_factory(scripts: Scripts | None = None) -> ModelFactory:
    resolved = load_scripts() if scripts is None else scripts

    def build() -> AgentModel:
        return AgentModel(
            model=ScriptedModel(resolved),
            model_id="scripted-shop-model",
            model_version="1",
            provider="scripted",
        )

    return build
