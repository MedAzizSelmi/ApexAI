"""Tool contract: typed input, structured output, sources and caveats.

Tools are deterministic Python over the database. The LLM decides *which* tool to call
and explains the results; it never computes the numbers itself (ADR-0004).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session


class ToolInput(BaseModel):
    model_config = {"extra": "forbid"}


@dataclass
class ToolResult:
    data: Any
    sources: list[str] = field(default_factory=list)  # e.g. "jolpica (non_commercial_terms)"
    caveats: list[str] = field(default_factory=list)  # method limits, missing data
    error: str | None = None

    def for_model(self) -> dict[str, Any]:
        """What the LLM sees. Errors are explicit so the model can recover."""
        if self.error:
            return {"error": self.error}
        out: dict[str, Any] = {"data": self.data}
        if self.caveats:
            out["caveats"] = self.caveats
        if self.sources:
            out["sources"] = self.sources
        return out


class ToolError(Exception):
    """A user-facing problem (e.g. 'no session matches'), returned to the model as text."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[ToolInput]
    run: Callable[[Session, Any], ToolResult]

    def schema(self) -> dict[str, Any]:
        """OpenAI-style function schema, generated from the Pydantic contract."""
        parameters = self.input_model.model_json_schema()
        parameters.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            },
        }

    def call(self, db: Session, arguments: dict[str, Any]) -> tuple[ToolResult, float]:
        started = time.perf_counter()
        try:
            params = self.input_model.model_validate(arguments)
            result = self.run(db, params)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            result = ToolResult(data=None, error=f"invalid arguments ({where}: {first['msg']})")
        except ToolError as exc:
            result = ToolResult(data=None, error=str(exc))
        return result, (time.perf_counter() - started) * 1000


def seconds(ms: int | None) -> float | None:
    """Tools report times in seconds with millisecond precision."""
    return None if ms is None else round(ms / 1000, 3)
