from apex_api import agent
from apex_api.main import app
from apex_core.intelligence.llm import LLMReply
from fastapi.testclient import TestClient

client = TestClient(app)


class OneLineLLM:
    def complete(self, messages, tools):
        return LLMReply(
            "I need a year and a Grand Prix to answer that.", [], {"prompt_tokens": 7}, model="fake"
        )


def test_agent_endpoint_returns_answer_trace_and_grounding():
    app.dependency_overrides[agent.get_llm] = OneLineLLM
    try:
        response = client.post("/api/v1/agent/run", json={"question": "Who won?"})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    body = response.json()
    assert body["answer"].startswith("I need a year")
    assert body["trace"] == [] and body["grounding"]["grounded"] is True
    assert body["usage"] == {"prompt_tokens": 7}
    assert body["models"] == ["fake"]


def test_agent_endpoint_without_llm_configuration_is_503(monkeypatch):
    from apex_core.intelligence.llm import LLMNotConfiguredError

    def not_configured():
        raise LLMNotConfiguredError("LLM_MODEL is not set.")

    monkeypatch.setattr(agent, "llm_from_settings", not_configured)
    response = client.post("/api/v1/agent/run", json={"question": "Who won?"})
    assert response.status_code == 503
    assert "LLM_MODEL" in response.json()["detail"]


def test_question_length_is_validated():
    app.dependency_overrides[agent.get_llm] = OneLineLLM
    try:
        response = client.post("/api/v1/agent/run", json={"question": "x" * 501})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 422
