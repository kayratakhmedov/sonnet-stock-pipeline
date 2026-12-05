"""Structured Claude requests with usage accounting for standard and Batch calls."""

import base64
import json
import os
import time
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path
from typing import Any, TypeVar

import httpx
from anthropic import transform_schema
from pydantic import BaseModel, ValidationError

from ..cost_tracker import CostTracker, TokenUsage
from ..files import PipelineError, read_json, write_json
from ..settings import LLMSettings

T = TypeVar("T", bound=BaseModel)
RETRY_STATUS = {429, 500, 502, 503, 529}


class StreamFailure(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.retryable = kind in {"overloaded_error", "api_error", "rate_limit_error", "incomplete_stream"}


def assemble_stream(lines: Iterable[str]) -> dict:
    """Rebuild a Messages API response from its server-sent events.

    Only what this client reads is assembled: text with citations, stop reason and usage.
    Thinking and tool blocks keep their start payload.
    """
    message: dict | None = None
    blocks: dict[int, dict] = {}
    finished = False
    for line in lines:
        if not line.startswith("data:"):
            continue
        event = json.loads(line[5:])
        kind = event.get("type")
        if kind == "message_start":
            message = event["message"]
        elif kind == "content_block_start":
            blocks[event["index"]] = dict(event["content_block"])
        elif kind == "content_block_delta":
            block, delta = blocks[event["index"]], event["delta"]
            if delta.get("type") == "text_delta":
                block["text"] = block.get("text", "") + delta["text"]
            elif delta.get("type") == "citations_delta":
                block["citations"] = [*(block.get("citations") or []), delta["citation"]]
        elif kind == "message_delta" and message is not None:
            message.update({key: value for key, value in event.get("delta", {}).items() if value is not None})
            usage = {key: value for key, value in (event.get("usage") or {}).items() if value is not None}
            message["usage"] = {**message.get("usage", {}), **usage}
        elif kind == "message_stop":
            finished = True
        elif kind == "error":
            raise StreamFailure((event.get("error") or {}).get("type") or "api_error")
    if message is None or not finished:
        raise StreamFailure("incomplete_stream")
    message["content"] = [blocks[index] for index in sorted(blocks)]
    return message


class Claude:
    def __init__(self, settings: LLMSettings, cost: CostTracker) -> None:
        key = os.getenv("ANTHROPIC_API_KEY")
        if not key:
            raise PipelineError("Добавьте ANTHROPIC_API_KEY в среду или запустите с --mock")
        self.settings = settings
        self.cost = cost
        self.batch = os.getenv("PIPELINE_SCHEDULED") == "1" and settings.use_batch_for_scheduled
        self.headers = {"x-api-key": key, "anthropic-version": "2026-10-21"}

    def ask(
        self, role: str, instruction: str, payload: Any, schema: type[T],
        *, images: list[Path] | None = None,
    ) -> T:
        model = self.settings.models[role]
        if model not in self.settings.pricing:
            raise PipelineError(f"Укажите тариф для модели {model}")
        prompt = json.dumps(payload, ensure_ascii=False)
        blocks = [{"type": "text", "text": prompt}]
        for path in images or []:
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg",
                "data": base64.b64encode(path.read_bytes()).decode("ascii"),
            }})
        if len(prompt) > 120_000:
            raise PipelineError("Запрос Claude превышает лимит текстового блока")
        format_config = {"format": {"type": "json_schema", "schema": transform_schema(schema)}}
        effort = self.settings.effort.get(role)
        if effort:
            format_config["effort"] = effort
        params = {
            "model": model, "max_tokens": self.settings.output_tokens.get(role, 8192),
            "system": [{"type": "text", "text": instruction,
                        "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": blocks}],
            "output_config": format_config,
        }
        fingerprint = sha256(json.dumps(params, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        directory = self.cost.path.parent / "llm-cache"
        directory.mkdir(exist_ok=True)
        cached = directory / f"{role}-{fingerprint}.json"
        if cached.is_file():
            return schema.model_validate(read_json(cached))
        # Streamed: Opus at high effort can think and write for several minutes, longer than an
        # HTTP read of a whole non-streamed reply should be trusted to stay open.
        with httpx.Client(base_url="https://api.anthropic.com/v1", headers=self.headers,
                          timeout=httpx.Timeout(300, connect=15)) as client:
            for attempt in range(2):
                response = self._batch(client, params) if self.batch else self._stream(client, params)
                usage = response["usage"]
                self._record(response, role, model)
                stop = response.get("stop_reason")
                write_json(directory / f"{role}-{fingerprint}.{attempt + 1}.request.json", {
                    "id": response["id"], "requested_model": model, "returned_model": response.get("model"),
                    "effort": effort, "max_tokens": params["max_tokens"], "stop_reason": stop,
                    "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
                })
                if stop == "end_turn":
                    break
                if stop == "max_tokens" and attempt == 0 and params["max_tokens"] < 49152:
                    params["max_tokens"] = min(49152, params["max_tokens"] * 2)
                    continue
                raise PipelineError(f"Claude не завершил роль {role} ({stop or 'нет причины остановки'})")
        try:
            content = next(block["text"] for block in response["content"] if block["type"] == "text")
            result = schema.model_validate_json(content)
            write_json(cached, result.model_dump(mode="json"))
            return result
        except (StopIteration, ValidationError) as exc:
            raise PipelineError(f"Claude вернул некорректный JSON для роли {role}") from exc

    def _record(self, response: dict, role: str, model: str, *, batch: bool | None = None) -> None:
        usage = response["usage"]
        writes = usage.get("cache_creation") or {}
        server = usage.get("server_tool_use") or {}
        self.cost.record(
            request_id=response["id"], role=role, model=model,
            batch=self.batch if batch is None else batch,
            usage=TokenUsage(
                input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
                cache_creation_5m_input_tokens=writes.get(
                    "ephemeral_5m_input_tokens", usage.get("cache_creation_input_tokens", 0),
                ),
                cache_creation_1h_input_tokens=writes.get("ephemeral_1h_input_tokens", 0),
                cache_read_input_tokens=usage.get("cache_read_input_tokens", 0),
                web_search_requests=int(server.get("web_search_requests") or 0),
            ),
        )

    def research(
        self, role: str, instruction: str, payload: Any, *, max_searches: int = 8, max_fetches: int = 4,
    ) -> dict:
        """Run one web-research turn with server-side search and fetch.

        Returns the report text, the URLs Claude saw, and the verbatim cited passages. Cited
        passages come from the API's citation blocks, so they can serve as checkable evidence.
        """
        model = self.settings.models[role]
        if model not in self.settings.pricing:
            raise PipelineError(f"Укажите тариф для модели {model}")
        tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": max_searches}]
        if max_fetches:
            tools.append({"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": max_fetches})
        params: dict[str, Any] = {
            "model": model, "max_tokens": self.settings.output_tokens.get(role, 16384),
            "system": [{"type": "text", "text": instruction, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": json.dumps(payload, ensure_ascii=False)},
            ]}],
            "tools": tools,
        }
        if effort := self.settings.effort.get(role):
            params["output_config"] = {"effort": effort}
        fingerprint = sha256(json.dumps(params, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        directory = self.cost.path.parent / "llm-cache"
        directory.mkdir(exist_ok=True)
        cached = directory / f"{role}-{fingerprint}.research.json"
        if cached.is_file():
            return read_json(cached)
        texts: list[str] = []
        sources: dict[str, dict] = {}
        citations: list[dict] = []
        with httpx.Client(base_url="https://api.anthropic.com/v1", headers=self.headers,
                          timeout=httpx.Timeout(600, connect=15)) as client:
            for _ in range(5):
                response = self._json(client, "POST", "/messages", json=params)
                self._record(response, role, model, batch=False)
                for block in response.get("content", []):
                    kind = block.get("type")
                    if kind == "text":
                        texts.append(block.get("text", ""))
                        for cite in block.get("citations") or []:
                            if cite.get("url") and cite.get("cited_text"):
                                citations.append({"url": cite["url"], "title": cite.get("title") or "",
                                                  "cited_text": cite["cited_text"]})
                    elif kind == "web_search_tool_result" and isinstance(block.get("content"), list):
                        for hit in block["content"]:
                            if hit.get("url"):
                                sources.setdefault(hit["url"], {"url": hit["url"], "title": hit.get("title") or "",
                                                                "page_age": hit.get("page_age") or ""})
                if container := response.get("container"):
                    params["container"] = container.get("id") if isinstance(container, dict) else container
                if response.get("stop_reason") != "pause_turn":
                    break
                # Resume the server-side loop with the unchanged assistant turn.
                params["messages"] = [*params["messages"],
                                      {"role": "assistant", "content": response["content"]}]
            stop = response.get("stop_reason")
            if stop not in {"end_turn", "max_tokens"} or not "".join(texts).strip():
                raise PipelineError(f"Claude не завершил исследование ({stop or 'нет причины остановки'})")
        unique = list({(c["url"], c["cited_text"]): c for c in citations}.values())
        result = {"text": "".join(texts).strip(), "sources": list(sources.values()), "citations": unique}
        write_json(cached, result)
        return result

    def _batch(self, client: httpx.Client, params: dict) -> dict:
        batch = self._json(client, "POST", "/messages/batches", json={
            "requests": [{"custom_id": "pipeline", "params": params}],
        })
        endpoint = f"/messages/batches/{batch['id']}"
        deadline = time.monotonic() + 7200
        while batch["processing_status"] != "ended":
            if time.monotonic() >= deadline:
                raise PipelineError(f"Ожидание Claude Batch истекло ({batch['id']})")
            time.sleep(20)
            batch = self._json(client, "GET", endpoint)
        response = self._request(client, "GET", f"{endpoint}/results")
        result = json.loads(response.text.splitlines()[0])["result"]
        if result["type"] != "succeeded":
            raise PipelineError(f"Claude Batch: {result['type']}")
        return result["message"]

    @staticmethod
    def _stream(client: httpx.Client, params: dict) -> dict:
        """POST /messages as a server-sent event stream and return the assembled message."""
        for attempt in range(3):
            try:
                with client.stream("POST", "messages", json={**params, "stream": True}) as response:
                    if response.status_code in RETRY_STATUS and attempt < 2:
                        delay = response.headers.get("retry-after", "")
                        response.read()
                        time.sleep(min(15, int(delay)) if delay.isdigit() else 2 ** attempt)
                        continue
                    if response.status_code >= 400:
                        response.read()
                        raise PipelineError(f"Ошибка Claude API (HTTP {response.status_code})")
                    message = assemble_stream(response.iter_lines())
            except httpx.RequestError as exc:
                if attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                raise PipelineError(f"Ошибка соединения с Claude ({type(exc).__name__})") from exc
            except StreamFailure as exc:
                if exc.retryable and attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                raise PipelineError(f"Ошибка Claude API ({exc})") from exc
            return message
        raise PipelineError("Claude API недоступен")

    def _json(self, client: httpx.Client, method: str, path: str, **kwargs) -> dict:
        return self._request(client, method, path, **kwargs).json()

    @staticmethod
    def _request(client: httpx.Client, method: str, path: str, **kwargs) -> httpx.Response:
        for attempt in range(3):
            try:
                response = client.request(method, path.lstrip("/"), **kwargs)
                if response.status_code in RETRY_STATUS and attempt < 2:
                    delay = response.headers.get("retry-after", "")
                    time.sleep(min(15, int(delay)) if delay.isdigit() else 2 ** attempt)
                    continue
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                raise PipelineError(f"Ошибка Claude API (HTTP {exc.response.status_code})") from exc
            except httpx.RequestError as exc:
                raise PipelineError(f"Ошибка соединения с Claude ({type(exc).__name__})") from exc
        raise PipelineError("Claude API недоступен")
