"""A scripted stand-in for the LLM, so agent tests are deterministic and free."""

import json
from collections.abc import Callable
from typing import Any

from apex_core.intelligence.llm import LLMReply, ToolCall

Step = Callable[[list[dict[str, Any]]], LLMReply]


class ScriptedLLM:
    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)
        self.calls: list[dict[str, Any]] = []

    def complete(self, messages, tools):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
        step = self.steps.pop(0) if self.steps else say("(no more scripted steps)")
        return step(messages)


def call(name: str, arguments: dict | Callable[[list[dict]], dict], call_id: str = "c1") -> Step:
    def step(messages):
        args = arguments(messages) if callable(arguments) else arguments
        return LLMReply(
            None, [ToolCall(call_id, name, args)], {"prompt_tokens": 10, "completion_tokens": 5}
        )

    return step


def say(text: str) -> Step:
    return lambda messages: LLMReply(
        text, [], {"prompt_tokens": 20, "completion_tokens": 30}, model="scripted"
    )


def last_tool_data(messages: list[dict]) -> dict:
    tool_messages = [m for m in messages if m["role"] == "tool"]
    return json.loads(tool_messages[-1]["content"])
