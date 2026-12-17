"""The first Apex agent: a LangGraph loop of model -> tools -> ... -> verify.

    question ──► model ──(tool calls)──► tools ──► model ──► ... ──► verify ──► answer
                                                    ▲                   │
                                                    └── unsupported ────┘ (once)

- The model chooses tools; deterministic tools compute every number (ADR-0004).
- A tool-call budget bounds cost and loops: when it's spent, the model must answer.
- Verification checks every figure in the answer against the tool evidence; one
  revision is allowed, after which any remaining unsupported figures are reported.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from apex_core.intelligence.grounding import Evidence, evidence_values, verify
from apex_core.intelligence.llm import LLMClient
from apex_core.intelligence.tools import TOOLS, TOOLS_BY_NAME

MAX_TOOL_CALLS = 8
MAX_REVISIONS = 1

SYSTEM_PROMPT = """You are Apex AI, a Formula 1 data analyst. Today is {today}.

Rules:
- Use the tools for every factual statement about results, times, gaps, tyres or pace.
  Never state a figure that is not in a tool result (differences between two tool
  figures are fine; write them with 3 decimals, e.g. 0.436 s). Never estimate or
  recall numbers from memory.
- For a session, start with find_session; championship standings need only get_standings.
  If a year isn't given, use the most recent season and say so.
- If data is missing or partial, say so plainly; use get_data_coverage to explain why.
- Mention the tools' caveats when they matter (e.g. pace trends are not fuel-corrected).
- When a stint's conditions are drying or changing, explain its lap-time trend by the
  track conditions, not by tyre wear.
- When asked why a team made a decision (a pit stop, a strategy), say what the data
  suggests ("consistent with an undercut"); you can't know a team's internal reasoning.
- Times are in seconds with millisecond precision.
- Be concise: open with a one-sentence answer, then only the figures that support it.
  Stay under about 200 words unless the user asks for detail; mention unrepresentative
  stints in one line instead of listing their figures."""


class AgentState(TypedDict):
    messages: list[dict[str, Any]]
    tool_calls: int
    revisions: int
    trace: list[dict[str, Any]]
    observations: list[dict[str, Any]]
    evidence: Evidence
    sources: list[str]
    usage: dict[str, int]
    models: list[str]
    answer: str | None
    grounding: dict[str, Any] | None


@dataclass
class AgentResult:
    question: str
    answer: str
    trace: list[dict[str, Any]] = field(default_factory=list)
    # What each successful tool returned (data + caveats). Used by the evaluation suite;
    # left out of as_dict() so API responses stay small.
    observations: list[dict[str, Any]] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    grounding: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, int] = field(default_factory=dict)
    models: list[str] = field(default_factory=list)
    revisions: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "trace": self.trace,
            "sources": self.sources,
            "grounding": self.grounding,
            "usage": self.usage,
            "models": self.models,
            "revisions": self.revisions,
        }


def build_agent(
    llm: LLMClient,
    session_factory: Callable[[], Session],
    *,
    max_tool_calls: int = MAX_TOOL_CALLS,
    max_revisions: int = MAX_REVISIONS,
):
    schemas = [tool.schema() for tool in TOOLS]

    def model(state: AgentState) -> dict[str, Any]:
        budget_left = state["tool_calls"] < max_tool_calls
        reply = llm.complete(state["messages"], schemas if budget_left else None)
        message: dict[str, Any] = {"role": "assistant", "content": reply.content or ""}
        if reply.tool_calls and budget_left:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                }
                for call in reply.tool_calls
            ]
        usage = dict(state["usage"])
        for key, value in reply.usage.items():
            usage[key] = usage.get(key, 0) + value
        models = state["models"]
        if reply.model and reply.model not in models:
            models = [*models, reply.model]
        return {"messages": [*state["messages"], message], "usage": usage, "models": models}

    def after_model(state: AgentState) -> str:
        return "tools" if state["messages"][-1].get("tool_calls") else "verify"

    def tools(state: AgentState) -> dict[str, Any]:
        messages = list(state["messages"])
        trace, evidence, sources = (
            list(state["trace"]),
            list(state["evidence"]),
            set(state["sources"]),
        )
        observations = list(state["observations"])
        count = state["tool_calls"]
        with session_factory() as db:
            for call in messages[-1]["tool_calls"]:
                name = call["function"]["name"]
                arguments = json.loads(call["function"]["arguments"])
                tool = TOOLS_BY_NAME.get(name)
                if tool is None:
                    payload, ms, ok = {"error": f"unknown tool {name!r}"}, 0.0, False
                elif count >= max_tool_calls:
                    payload, ms, ok = {"error": "tool budget exhausted"}, 0.0, False
                else:
                    result, ms = tool.call(db, arguments)
                    payload, ok = result.for_model(), result.error is None
                    if ok:
                        evidence.extend(evidence_values(result.data))
                        sources.update(result.sources)
                        observations.append(
                            {"tool": name, "data": result.data, "caveats": result.caveats}
                        )
                count += 1
                trace.append(
                    {
                        "tool": name,
                        "arguments": arguments,
                        "ok": ok,
                        "error": payload.get("error"),
                        "ms": round(ms, 1),
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(payload, default=str),
                    }
                )
        if count >= max_tool_calls:
            messages.append(
                {
                    "role": "user",
                    "content": "Tool budget reached. Answer now with the evidence you have, "
                    "and say what you could not check.",
                }
            )
        return {
            "messages": messages,
            "tool_calls": count,
            "trace": trace,
            "observations": observations,
            "evidence": sorted(set(evidence)),
            "sources": sorted(sources),
        }

    def verify_answer(state: AgentState) -> dict[str, Any]:
        answer = state["messages"][-1].get("content") or ""
        report = verify(answer, state["evidence"])
        if not report.grounded and state["revisions"] < max_revisions:
            note = (
                "Verification failed: these figures are not supported by any tool result: "
                f"{', '.join(report.unsupported)}. Rewrite the answer using only figures from "
                "tool results (or differences between them), or call a tool to get them."
            )
            return {
                "messages": [*state["messages"], {"role": "user", "content": note}],
                "revisions": state["revisions"] + 1,
                "answer": None,
            }
        return {"answer": answer, "grounding": report.as_dict()}

    def after_verify(state: AgentState) -> str:
        return END if state["answer"] is not None else "model"

    graph = StateGraph(AgentState)
    graph.add_node("model", model)
    graph.add_node("tools", tools)
    graph.add_node("verify", verify_answer)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", after_model, {"tools": "tools", "verify": "verify"})
    graph.add_edge("tools", "model")
    graph.add_conditional_edges("verify", after_verify, {"model": "model", END: END})
    return graph.compile()


def run_agent(
    question: str,
    llm: LLMClient,
    session_factory: Callable[[], Session],
    **options: int,
) -> AgentResult:
    agent = build_agent(llm, session_factory, **options)
    today = datetime.now(UTC).date().isoformat()
    initial: AgentState = {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT.format(today=today)},
            {"role": "user", "content": question},
        ],
        "tool_calls": 0,
        "revisions": 0,
        "trace": [],
        "observations": [],
        "evidence": [],
        "sources": [],
        "usage": {},
        "models": [],
        "answer": None,
        "grounding": None,
    }
    final = agent.invoke(initial, config={"recursion_limit": 50})
    grounding = final["grounding"] or {}
    answer = final["answer"] or ""
    if grounding.get("unsupported"):
        answer += (
            "\n\n⚠ Verification: these figures could not be traced to the data and should "
            f"not be trusted: {', '.join(grounding['unsupported'])}."
        )
    return AgentResult(
        question=question,
        answer=answer,
        trace=final["trace"],
        observations=final["observations"],
        sources=final["sources"],
        grounding=grounding,
        usage=final["usage"],
        models=final["models"],
        revisions=final["revisions"],
    )
