import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from pipeline.cost_tracker import CostTracker
from pipeline.files import PipelineError
from pipeline.llm.client import Claude, DeskPending
from pipeline.settings import load_settings

ROOT = Path(__file__).resolve().parents[1]


class Answer(BaseModel):
    title: str


def sse(message: dict) -> httpx.Response:
    """Serve a Messages API reply as the server-sent events the client streams."""
    head = {key: value for key, value in message.items() if key not in {"content", "stop_reason"}}
    usage = head.pop("usage")
    events = [{"type": "message_start", "message": {
        **head, "content": [], "stop_reason": None,
        "usage": {"input_tokens": usage["input_tokens"], "output_tokens": 1}}}, {"type": "ping"}]
    for index, block in enumerate(message["content"]):
        text = block.get("text", "")
        events.append({"type": "content_block_start", "index": index, "content_block": {**block, "text": ""}})
        for start in range(0, len(text), 7):
            events.append({"type": "content_block_delta", "index": index,
                           "delta": {"type": "text_delta", "text": text[start:start + 7]}})
        events.append({"type": "content_block_stop", "index": index})
    events += [{"type": "message_delta", "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                "usage": {"output_tokens": usage["output_tokens"]}}, {"type": "message_stop"}]
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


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
        assert query["output_config"]["effort"] == "medium" and query["stream"] is True
        return sse({
            "id": "msg-fixture", "usage": {"input_tokens": 100, "output_tokens": 20},
            "model": "claude-opus-5-5", "stop_reason": "end_turn",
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
    # Haiku 5.5: 100 input tokens at $0.10/M and 20 output tokens at $0.50/M.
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
        return sse({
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


def test_research_resumes_paused_turns_and_keeps_verbatim_citations(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    settings = load_settings(ROOT).pipeline.llm
    cost = CostTracker(tmp_path / "cost.json", settings.pricing, warn_prompt_tokens=90_000)
    cost.initialize()
    bodies = []

    def endpoint(request):
        body = json.loads(request.content)
        bodies.append(body)
        assert {tool["name"] for tool in body["tools"]} == {"web_search", "web_fetch"}
        assert "output_config" not in body or "format" not in body["output_config"]
        usage = {"input_tokens": 1000, "output_tokens": 100, "server_tool_use": {"web_search_requests": 2}}
        if len(bodies) == 1:
            return httpx.Response(200, json={
                "id": "msg-1", "usage": usage, "stop_reason": "pause_turn", "container": {"id": "ctr-1"},
                "content": [{"type": "server_tool_use", "id": "srv-1", "name": "web_search", "input": {"query": "x"}},
                            {"type": "web_search_tool_result", "tool_use_id": "srv-1", "content": [
                                {"type": "web_search_result", "url": "https://kun.uz/news/1", "title": "News",
                                 "page_age": "2 days ago", "encrypted_content": "..."}]}],
            })
        assert body["messages"][-1]["role"] == "assistant" and body["container"] == "ctr-1"
        return httpx.Response(200, json={
            "id": "msg-2", "usage": usage, "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "Bridge opened on 3 May.", "citations": [
                {"type": "web_search_result_location", "url": "https://kun.uz/news/1", "title": "News",
                 "cited_text": "The bridge opened on 3 May 2026.", "encrypted_index": "..."}]}],
        })

    client_class = httpx.Client
    monkeypatch.setattr("pipeline.llm.client.httpx.Client", lambda *args, **kwargs:
                        client_class(*args, **kwargs, transport=httpx.MockTransport(endpoint)))
    client = Claude(settings, cost)
    result = client.research("research", "Research", {"task": "bridge"})
    assert result["text"] == "Bridge opened on 3 May."
    assert result["citations"] == [{"url": "https://kun.uz/news/1", "title": "News",
                                    "cited_text": "The bridge opened on 3 May 2026."}]
    assert result["sources"][0]["page_age"] == "2 days ago"
    assert client.research("research", "Research", {"task": "bridge"}) == result
    assert len(bodies) == 2
    # Two responses: tokens plus four searches at $10 per 1000.
    assert cost.report().total_usd == Decimal(2) * (Decimal("0.0001") + Decimal("0.00005") + Decimal("0.02"))


def test_overloaded_stream_is_retried(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.delenv("PIPELINE_SCHEDULED", raising=False)
    monkeypatch.setattr("pipeline.llm.client.time.sleep", lambda _: None)
    settings = load_settings(ROOT).pipeline.llm
    cost = CostTracker(tmp_path / "cost.json", settings.pricing, warn_prompt_tokens=90_000)
    cost.initialize()
    calls = []

    def endpoint(request):
        calls.append(request)
        if len(calls) == 1:
            failure = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
            return httpx.Response(200, text=f"event: error\ndata: {json.dumps(failure)}\n\n",
                                  headers={"content-type": "text/event-stream"})
        return sse({"id": "msg-2", "usage": {"input_tokens": 10, "output_tokens": 5}, "model": "claude-opus-5-5",
                    "stop_reason": "end_turn", "content": [{"type": "text", "text": '{"title":"Готово"}'}]})

    client_class = httpx.Client
    monkeypatch.setattr("pipeline.llm.client.httpx.Client", lambda *args, **kwargs:
                        client_class(*args, **kwargs, transport=httpx.MockTransport(endpoint)))
    assert Claude(settings, cost).ask("qc", "Check", {"x": 1}, Answer).title == "Готово"
    assert len(calls) == 2


def test_research_prefers_citable_tools_and_falls_back_when_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    settings = load_settings(ROOT).pipeline.llm
    cost = CostTracker(tmp_path / "cost.json", settings.pricing, warn_prompt_tokens=90_000)
    cost.initialize()
    seen = []

    def endpoint(request):
        body = json.loads(request.content)
        seen.append(([tool["type"] for tool in body["tools"]], request.headers.get("anthropic-beta")))
        fetch = body["tools"][1]
        assert fetch["citations"] == {"enabled": True} and fetch["max_content_tokens"] == 12000
        if body["tools"][0]["type"] == "web_search_20250305":
            return httpx.Response(400, json={"type": "error", "error": {
                "type": "invalid_request_error", "message": "tool version not available"}})
        return httpx.Response(200, json={
            "id": "msg-1", "usage": {"input_tokens": 10, "output_tokens": 5}, "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "Report."}]})

    client_class = httpx.Client
    monkeypatch.setattr("pipeline.llm.client.httpx.Client", lambda *args, **kwargs:
                        client_class(*args, **kwargs, transport=httpx.MockTransport(endpoint)))
    result = Claude(settings, cost).research("research", "Research", {"task": "judo"})
    assert result["text"] == "Report."
    assert seen == [
        (["web_search_20250305", "web_fetch_20250910"], None),
        (["web_search_20250305", "web_fetch_20250910"], "web-fetch-2025-09-10"),
        (["web_search_20260318", "web_fetch_20260318"], None),
    ]


def test_schema_rule_violations_get_one_repair_turn(tmp_path, monkeypatch):
    from pydantic import field_validator

    class Short(BaseModel):
        title: str

        @field_validator("title")
        @classmethod
        def two_words(cls, value):
            if len(value.split()) > 2:
                raise ValueError("Title has at most two words")
            return value

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.delenv("PIPELINE_SCHEDULED", raising=False)
    settings = load_settings(ROOT).pipeline.llm
    cost = CostTracker(tmp_path / "cost.json", settings.pricing, warn_prompt_tokens=90_000)
    cost.initialize()
    bodies = []

    def endpoint(request):
        bodies.append(json.loads(request.content))
        title = "Gold in Tokyo again" if len(bodies) == 1 else "Tokyo gold"
        return sse({"id": f"msg-{len(bodies)}", "usage": {"input_tokens": 100, "output_tokens": 20},
                    "model": "claude-opus-5-5", "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": json.dumps({"title": title})}]})

    client_class = httpx.Client
    monkeypatch.setattr("pipeline.llm.client.httpx.Client", lambda *args, **kwargs:
                        client_class(*args, **kwargs, transport=httpx.MockTransport(endpoint)))
    assert Claude(settings, cost).ask("script_writer", "Write", {"subject": "judo"}, Short).title == "Tokyo gold"
    repair = bodies[1]["messages"]
    assert [m["role"] for m in repair] == ["user", "assistant", "user"]
    assert "Title has at most two words" in repair[2]["content"][0]["text"]
    assert list((tmp_path / "llm-cache").glob("script_writer-*.invalid-1.json"))


def test_mid_stream_error_keeps_its_message_and_is_retried(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.delenv("PIPELINE_SCHEDULED", raising=False)
    monkeypatch.setattr("pipeline.llm.client.time.sleep", lambda _seconds: None)
    settings = load_settings(ROOT).pipeline.llm
    cost = CostTracker(tmp_path / "cost.json", settings.pricing, warn_prompt_tokens=90_000)
    cost.initialize()
    calls = []

    def endpoint(request):
        calls.append(1)
        error = {"type": "error", "error": {"type": "invalid_request_error", "message": "Something odd"}}
        start = {"type": "message_start", "message": {"id": "m", "content": [], "usage": {"input_tokens": 1}}}
        body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in (start, error))
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    client_class = httpx.Client
    monkeypatch.setattr("pipeline.llm.client.httpx.Client", lambda *args, **kwargs:
                        client_class(*args, **kwargs, transport=httpx.MockTransport(endpoint)))
    try:
        Claude(settings, cost).ask("script_audit", "Review", {"subject": "demo"}, Answer)
    except Exception as exc:  # noqa: BLE001 - the message is what this test reads
        assert "invalid_request_error: Something odd" in str(exc)
    else:
        raise AssertionError("the stream error should surface")
    assert len(calls) == 3


def test_desk_mode_saves_the_request_and_reads_the_desk_reply(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("PIPELINE_DESK", "1")

    def offline(*args, **kwargs):
        raise AssertionError("desk mode must not call the API")

    monkeypatch.setattr("pipeline.llm.client.httpx.Client", offline)
    settings = load_settings(ROOT).pipeline.llm
    cost = CostTracker(tmp_path / "cost.json", settings.pricing, warn_prompt_tokens=90_000)
    cost.initialize()
    sheet = tmp_path / "sheet.jpg"
    sheet.write_bytes(b"first cut")
    client = Claude(settings, cost)
    with pytest.raises(DeskPending) as pending:
        client.ask("footage_logger", "Log", {"source": "page"}, Answer, images=[sheet])
    answer = pending.value.args[0].rsplit(": ", 1)[1]
    request = tmp_path / "desk/requests" / Path(answer).stem / "request.json"
    saved = json.loads(request.read_text(encoding="utf-8"))
    assert saved["role"] == "footage_logger" and saved["payload"] == {"source": "page"}
    assert saved["images"] == ["image-1.jpg"] and (request.parent / "image-1.jpg").read_bytes() == b"first cut"
    assert saved["schema"]["required"] == ["title"]
    (tmp_path / answer).write_text('{"title": "Logged"}', encoding="utf-8")
    # The same frames cut again with a few different bytes still find the reply.
    sheet.write_bytes(b"second cut")
    assert client.ask("footage_logger", "Log", {"source": "page"}, Answer, images=[sheet]).title == "Logged"
    (tmp_path / answer).write_text('{"name": "wrong"}', encoding="utf-8")
    with pytest.raises(PipelineError, match="не прошёл проверку"):
        client.ask("footage_logger", "Log", {"source": "page"}, Answer, images=[sheet])
    assert cost.report().total_usd == 0
