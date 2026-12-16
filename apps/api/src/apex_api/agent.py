"""POST /api/v1/agent/run: ask the Apex agent a question.

Synchronous for now (a few seconds per question). Streaming the agent's steps over a
WebSocket comes with the chat UI.
"""

from __future__ import annotations

from typing import Annotated, Any

from apex_core.infrastructure.database.session import SessionLocal
from apex_core.intelligence.agent import run_agent
from apex_core.intelligence.llm import (
    LLMClient,
    LLMNotConfiguredError,
    LLMUnavailableError,
    llm_from_settings,
)
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

router = APIRouter(prefix="/agent", tags=["agent"])


class AgentRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)


class AgentResponse(BaseModel):
    question: str
    answer: str
    trace: list[dict[str, Any]]
    sources: list[str]
    grounding: dict[str, Any]
    usage: dict[str, int]
    models: list[str]
    revisions: int


def get_llm() -> LLMClient:
    try:
        return llm_from_settings()
    except LLMNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc


def get_session_factory():
    return SessionLocal


@router.post("/run", response_model=AgentResponse)
def run(
    request: AgentRequest,
    llm: Annotated[LLMClient, Depends(get_llm)],
    session_factory: Annotated[Any, Depends(get_session_factory)],
) -> dict[str, Any]:
    try:
        return run_agent(request.question, llm, session_factory).as_dict()
    except LLMUnavailableError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
