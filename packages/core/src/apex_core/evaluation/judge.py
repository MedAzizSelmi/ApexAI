"""Optional LLM-as-judge for what string checks can't see (reasoning quality, framing).

It only runs with --judge, grades against a case's written rubric, and is reported
separately from the deterministic score: a judge is itself a model and can be wrong,
so it informs, it doesn't decide.
"""

from __future__ import annotations

import json
import re
from typing import Any

from apex_core.intelligence.llm import LLMClient

JUDGE_PROMPT = """You grade answers from an F1 data assistant against a rubric.
Judge ONLY what the rubric asks. Do not use your own F1 knowledge to add requirements.

Question: {question}

Rubric: {rubric}

Answer to grade:
<<<
{answer}
>>>

Reply with JSON only: {{"pass": true|false, "reason": "<one sentence>"}}"""

_JSON = re.compile(r"\{.*\}", re.DOTALL)


def judge_answer(llm: LLMClient, question: str, answer: str, rubric: str) -> dict[str, Any]:
    reply = llm.complete(
        [
            {
                "role": "user",
                "content": JUDGE_PROMPT.format(question=question, rubric=rubric, answer=answer),
            }
        ],
        None,
    )
    text = reply.content or ""
    match = _JSON.search(text)
    try:
        verdict = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        verdict = {}
    if not isinstance(verdict.get("pass"), bool):
        return {"pass": None, "reason": f"unparseable judge reply: {text[:120]!r}"}
    return {"pass": verdict["pass"], "reason": str(verdict.get("reason", ""))[:300]}
