import json
from decimal import Decimal
from pathlib import Path

import httpx
from pydantic import BaseModel

from pipeline.cost_tracker import CostTracker
from pipeline.llm.client import Claude
from pipeline.settings import load_settings

ROOT = Path(__file__).resolve().parents[1]


class Answer(BaseModel):
    title: str


def test_claude_request_path_usage_and_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.delenv("PIPELINE_SCHEDULED", raising=False)
    paths = []
    settings = load_settings(ROOT).pipeline.llm
    cost = CostTracker(tmp_path / "cost.json", settings.pricing, warn_prompt_tokens=90_000)
    cost.initialize()

    def endpoint(request):
        paths.append(request.url.path)
        query = json.loads(request.content)
        assert query["output_config"]["format"]["type"] == "json_schema"
        assert query["output_config"]["effort"] == "high"
        return httpx.Response(200, json={
            "id": "msg-fixture", "usage": {"input_tokens": 100, "output_tokens": 20},
            "model": "claude-haiku-5-5", "stop_reason": "end_turn",
            "content": [{"type": "text", "text": '{"title":"Example"}'}],
        })

    client_class = httpx.Client

    def connect(*args, **kwargs):
        return client_class(*args, **kwargs, transport=httpx.MockTransport(endpoint))

    monkeypatch.setattr("pipeline.llm.client.httpx.Client", connect)
    client = Claude(settings, cost)
    assert client.ask("script_writer", "Write", {"subject": "demo"}, Answer).title == "Example"
    assert client.ask("script_writer", "Write", {"subject": "demo"}, Answer).title == "Example"
    assert paths == ["/v1/messages"]
    assert cost.report().total_usd == Decimal("0.00002")


def test_truncated_structured_output_is_retried_without_caching(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.delenv("PIPELINE_SCHEDULED", raising=False)
    settings = load_settings(ROOT).pipeline.llm
    cost = CostTracker(tmp_path / "cost.json", settings.pricing, warn_prompt_tokens=90_000)
    cost.initialize()
    budgets = []

    def endpoint(request):
        budgets.append(json.loads(request.content)["max_tokens"])
        complete = len(budgets) > 1
        return httpx.Response(200, json={
            "id": f"msg-{len(budgets)}", "usage": {"input_tokens": 100, "output_tokens": 20},
            "model": "claude-haiku-5-5", "stop_reason": "end_turn" if complete else "max_tokens",
            "content": [{"type": "text", "text": json.dumps({"title": "Complete" if complete else "Partial"})}],
        })

    client_class = httpx.Client
    monkeypatch.setattr("pipeline.llm.client.httpx.Client", lambda *args, **kwargs:
                        client_class(*args, **kwargs, transport=httpx.MockTransport(endpoint)))
    client = Claude(settings, cost)
    args = ("script_audit", "Review", {"subject": "demo"}, Answer)
    assert client.ask(*args).title == "Complete"
    assert client.ask(*args).title == "Complete"
    assert budgets == [24576, 49152]
