"""Structured Claude requests with usage accounting for standard and Batch calls."""

import base64
import json
import logging
import os
import shutil
import time
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path
from typing import Any, TypeVar

import httpx
from anthropic import transform_schema
from pydantic import BaseModel, ValidationError

from ..cost_tracker import CostTracker, TokenUsage
from ..files import InvalidOutput, PipelineError, read_json, write_json
from ..settings import LLMSettings

LOGGER = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
RETRY_STATUS = {429, 500, 502, 503, 529}


def _api_error(response: httpx.Response) -> str:
    try:
        error = response.json().get("error") or {}
    except ValueError:
        return ""
    message = " ".join(str(error.get("message", "")).split())[:240]
    return f": {error.get('type', 'error')}: {message}" if message else ""


def _validation_summary(exc: ValidationError) -> list[str]:
    rows = []
    for error in exc.errors()[:8]:
        where = ".".join(str(part) for part in error["loc"]) or "root"
        rows.append(f"{where}: {error['msg']}")
    return rows or [str(exc)[:300]]


# Classic web tools first: their results enter the context as blocks Claude can cite, so the
# research digest gets verbatim evidence. With dynamic filtering (the 2026 versions) Claude reads
# search hits through its own filtering code and live runs returned no citations at all; they stay
# as the fallback when the API rejects the classic set.
RESEARCH_TOOLS = (
    ("web_search_20250305", "web_fetch_20250910", ""),
    ("web_search_20250305", "web_fetch_20250910", "web-fetch-2025-09-10"),
    ("web_search_20260318", "web_fetch_20260318", ""),
)


def desk_mode() -> bool:
    """The editorial desk answers in place of the Anthropic API (PIPELINE_DESK=1).

    Every role reads its reply from the run's llm-cache. A request with no reply on file is saved
    under desk/requests with its images, for the desk to answer before the next attempt.
    """
    return os.getenv("PIPELINE_DESK") == "1"


class DeskPending(PipelineError):
    """In desk mode, a request that has no reply on file yet."""


def desk_key(params: dict) -> str:
    """Name a request by its text: frames cut again from the same video can differ in a few bytes."""
    def text(value: Any) -> Any:
        if isinstance(value, dict):
            return {"type": "image"} if value.get("type") == "image" else {k: text(v) for k, v in value.items()}
        if isinstance(value, list):
            return [text(item) for item in value]
        return value
    return sha256(json.dumps(text(params), ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]


class ResearchRejected(Exception):
    """The API refused a tool set before any research ran."""


class StreamFailure(Exception):
    def __init__(self, kind: str, detail: str = "", *, mid_stream: bool = False) -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        # An error event after HTTP 200 means the request itself was accepted: try it again.
        self.retryable = mid_stream or kind in {
            "overloaded_error", "api_error", "rate_limit_error", "incomplete_stream"}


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
            error = event.get("error") or {}
            raise StreamFailure(error.get("type") or "api_error",
                                " ".join(str(error.get("message", "")).split())[:240], mid_stream=True)
    if message is None or not finished:
        raise StreamFailure("incomplete_stream")
    message["content"] = [blocks[index] for index in sorted(blocks)]
    return message


class Claude:
    def __init__(self, settings: LLMSettings, cost: CostTracker) -> None:
        key = os.getenv("ANTHROPIC_API_KEY")
        if not key and not desk_mode():
            raise PipelineError("Добавьте ANTHROPIC_API_KEY в среду или запустите с --mock")
        self.settings = settings
        self.cost = cost
        self.batch = os.getenv("PIPELINE_SCHEDULED") == "1" and settings.use_batch_for_scheduled
        self.headers = {"x-api-key": key or "", "anthropic-version": "2026-10-21"}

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
        if desk_mode():
            reply = self._desk_reply(role, instruction, payload, params, directory, images or [],
                                     schema.model_json_schema())
            try:
                return schema.model_validate(reply)
            except ValidationError as exc:
                raise PipelineError(f"Ответ редакции для роли {role} не прошёл проверку: "
                                    f"{_validation_summary(exc)[0]}") from exc
        # Streamed: Opus at high effort can think and write for several minutes, longer than an
        # HTTP read of a whole non-streamed reply should be trusted to stay open.
        with httpx.Client(base_url="https://api.anthropic.com/v1", headers=self.headers,
                          timeout=httpx.Timeout(300, connect=15)) as client:
            for repair in range(2):
                content = self._complete(client, params, role, model, fingerprint, effort, directory)
                try:
                    result = schema.model_validate_json(content)
                except ValidationError as exc:
                    # The JSON schema fixes the shape, but word limits, alphabets and cross-field rules
                    # are checked here. Show Claude what failed once, instead of discarding a long reply.
                    problems = _validation_summary(exc)
                    (directory / f"{role}-{fingerprint}.invalid-{repair + 1}.json").write_text(
                        content, encoding="utf-8")
                    if repair:
                        raise InvalidOutput(
                            f"Claude вернул некорректный JSON для роли {role}: {problems[0]}") from exc
                    params = {**params, "messages": [
                        *params["messages"],
                        {"role": "assistant", "content": [{"type": "text", "text": content}]},
                        {"role": "user", "content": [{"type": "text", "text": (
                            "The JSON above failed validation:\n- " + "\n- ".join(problems)
                            + "\nReturn the complete corrected JSON. Change only what these rules require."
                        )}]},
                    ]}
                    continue
                write_json(cached, result.model_dump(mode="json"))
                return result
        raise InvalidOutput(f"Claude вернул некорректный JSON для роли {role}")

    def _desk_reply(self, role: str, instruction: str, payload: Any, params: dict, directory: Path,
                    images: list[Path], schema: dict) -> Any:
        """Return the desk's reply on file, or save the request for the desk and stop this call."""
        name = f"{role}-desk-{desk_key(params)}"
        answer = directory / f"{name}.json"
        if answer.is_file():
            LOGGER.info("Ответ редакции: %s", answer.name)
            return read_json(answer)
        request = self.cost.path.parent / "desk" / "requests" / name
        request.mkdir(parents=True, exist_ok=True)
        for index, path in enumerate(images, 1):
            shutil.copyfile(path, request / f"image-{index}.jpg")
        write_json(request / "request.json", {
            "role": role, "answer": f"llm-cache/{answer.name}", "instruction": instruction,
            "payload": payload, "images": [f"image-{index}.jpg" for index in range(1, len(images) + 1)],
            "schema": schema,
        })
        raise DeskPending(f"Запрос {role} ждёт ответа редакции: llm-cache/{answer.name}")

    def _complete(self, client: httpx.Client, params: dict, role: str, model: str,
                  fingerprint: str, effort: str | None, directory: Path) -> str:
        """Send one structured request, allowing one larger retry on max_tokens; return its JSON text."""
        for attempt in range(2):
            response = self._batch(client, params) if self.batch else self._stream(client, params)
            usage = response["usage"]
            self._record(response, role, model)
            stop = response.get("stop_reason")
            turn = (len(params["messages"]) - 1) // 2  # 0, or 1 for the validation repair
            label = f"{attempt + 1}" if not turn else f"repair.{attempt + 1}"
            write_json(directory / f"{role}-{fingerprint}.{label}.request.json", {
                "id": response["id"], "requested_model": model, "returned_model": response.get("model"),
                "effort": effort, "max_tokens": params["max_tokens"], "stop_reason": stop,
                "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
            })
            if stop == "end_turn":
                text = next((b["text"] for b in response["content"] if b["type"] == "text"), None)
                if text is None:
                    raise PipelineError(f"Claude не вернул текст для роли {role}")
                return text
            if stop == "max_tokens" and attempt == 0 and params["max_tokens"] < 49152:
                params["max_tokens"] = min(49152, params["max_tokens"] * 2)
                continue
            raise PipelineError(f"Claude не завершил роль {role} ({stop or 'нет причины остановки'})")
        raise PipelineError(f"Claude не завершил роль {role}")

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
        variants = []
        for search, fetch, beta in RESEARCH_TOOLS:
            tools = [{"type": search, "name": "web_search", "max_uses": max_searches}]
            if max_fetches:
                tools.append({"type": fetch, "name": "web_fetch", "max_uses": max_fetches,
                              "citations": {"enabled": True}, "max_content_tokens": 12000})
            if (tools, beta if max_fetches else "") not in variants:
                variants.append((tools, beta if max_fetches else ""))
        tools = variants[0][0]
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
        if desk_mode():
            return self._desk_reply(role, instruction, payload, params, directory, [],
                                    {"text": "report", "sources": [{"url": "", "title": "", "page_age": ""}],
                                     "citations": [{"url": "", "title": "", "cited_text": ""}]})
        for index, (tools, beta) in enumerate(variants):
            headers = {**self.headers, **({"anthropic-beta": beta} if beta else {})}
            try:
                texts, sources, citations = self._research_turns(
                    {**params, "tools": tools}, headers, role, model)
                break
            except ResearchRejected as exc:
                if index == len(variants) - 1:
                    raise PipelineError(str(exc)) from exc
                LOGGER.warning("Инструменты поиска %s отклонены (%s), пробуем следующие",
                               tools[0]["type"], exc)
        unique = list({(c["url"], c["cited_text"]): c for c in citations}.values())
        result = {"text": "".join(texts).strip(), "sources": list(sources.values()), "citations": unique}
        write_json(cached, result)
        return result

    def _research_turns(self, params: dict, headers: dict, role: str,
                        model: str) -> tuple[list[str], dict[str, dict], list[dict]]:
        texts: list[str] = []
        sources: dict[str, dict] = {}
        citations: list[dict] = []
        with httpx.Client(base_url="https://api.anthropic.com/v1", headers=headers,
                          timeout=httpx.Timeout(600, connect=15)) as client:
            for turn in range(5):
                try:
                    response = self._json(client, "POST", "/messages", json=params)
                except PipelineError as exc:
                    # A 400 before any research ran means the tool set was refused; billing and
                    # key problems also answer 400 but no other tool set would get past them.
                    if turn == 0 and "HTTP 400" in str(exc) and "credit balance" not in str(exc):
                        raise ResearchRejected(str(exc)) from exc
                    raise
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
        return texts, sources, citations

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
                        raise PipelineError(
                            f"Ошибка Claude API (HTTP {response.status_code}{_api_error(response)})")
                    message = assemble_stream(response.iter_lines())
            except httpx.RequestError as exc:
                if attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                raise PipelineError(f"Ошибка соединения с Claude ({type(exc).__name__})") from exc
            except StreamFailure as exc:
                if exc.retryable and attempt < 2:
                    LOGGER.warning("Поток Claude прерван (%s), повторяем запрос", exc)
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
                raise PipelineError(f"Ошибка Claude API (HTTP {exc.response.status_code}"
                                    f"{_api_error(exc.response)})") from exc
            except httpx.RequestError as exc:
                raise PipelineError(f"Ошибка соединения с Claude ({type(exc).__name__})") from exc
        raise PipelineError("Claude API недоступен")
