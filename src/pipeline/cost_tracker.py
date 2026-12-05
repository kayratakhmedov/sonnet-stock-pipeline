"""Persist Anthropic token usage and cost independently of stage checkpoints."""

import logging
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Annotated, Self

from pydantic import BaseModel, Field, model_validator

from .files import PipelineError, read_json, write_json

LOGGER = logging.getLogger(__name__)
USD = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
Tokens = Annotated[int, Field(ge=0, strict=True)]


class TokenUsage(BaseModel):
    input_tokens: Tokens = 0
    output_tokens: Tokens = 0
    cache_creation_5m_input_tokens: Tokens = 0
    cache_creation_1h_input_tokens: Tokens = 0
    cache_read_input_tokens: Tokens = 0
    web_search_requests: Tokens = 0

    @property
    def prompt_tokens(self) -> int:
        return (
            self.input_tokens + self.cache_creation_5m_input_tokens
            + self.cache_creation_1h_input_tokens + self.cache_read_input_tokens
        )


class TokenRates(BaseModel):
    """Prices in USD per million tokens."""

    input: USD
    output: USD
    cache_write_5m: USD
    cache_write_1h: USD
    cache_read: USD

    def price(self, usage: TokenUsage) -> Decimal:
        return (
            self.input * usage.input_tokens
            + self.output * usage.output_tokens
            + self.cache_write_5m * usage.cache_creation_5m_input_tokens
            + self.cache_write_1h * usage.cache_creation_1h_input_tokens
            + self.cache_read * usage.cache_read_input_tokens
        ) / Decimal(1_000_000)


class ModelPricing(BaseModel):
    standard: TokenRates
    # Server-side web search is billed per request, independently of tokens.
    web_search_per_1000: USD = Decimal(10)
    batch_multiplier: Annotated[Decimal, Field(gt=0, le=1)] = Decimal("0.5")
    long_prompt_over_tokens: Annotated[int, Field(gt=0)] | None = None
    long_prompt: TokenRates | None = None

    @model_validator(mode="after")
    def validate_tier(self) -> Self:
        if (self.long_prompt is None) != (self.long_prompt_over_tokens is None):
            raise ValueError("Для длинного контекста нужны и порог, и тариф")
        return self

    def price(self, usage: TokenUsage, *, batch: bool) -> Decimal:
        rates = self.standard
        if self.long_prompt_over_tokens and usage.prompt_tokens > self.long_prompt_over_tokens:
            rates = self.long_prompt or rates
        multiplier = self.batch_multiplier if batch else Decimal(1)
        searches = self.web_search_per_1000 * usage.web_search_requests / Decimal(1000)
        return rates.price(usage) * multiplier + searches


class APICall(BaseModel):
    request_id: str = Field(min_length=1)
    role: str = Field(min_length=1)
    model: str = Field(min_length=1)
    usage: TokenUsage
    batch: bool = False
    cost_usd: USD


class CostReport(BaseModel):
    total_usd: USD = Decimal(0)
    calls: list[APICall] = Field(default_factory=list)


class CostTracker:
    def __init__(
        self, path: Path, pricing: dict[str, ModelPricing], *, warn_prompt_tokens: int,
    ) -> None:
        self.path = path
        self.pricing = pricing
        self.warn_prompt_tokens = warn_prompt_tokens
        self._lock = Lock()

    def initialize(self) -> None:
        if not self.path.exists():
            write_json(self.path, CostReport().model_dump(mode="json"))

    def report(self) -> CostReport:
        return CostReport.model_validate(read_json(self.path))

    def record(
        self, *, request_id: str, role: str, model: str, usage: TokenUsage, batch: bool = False,
    ) -> APICall:
        pricing = self.pricing.get(model)
        if pricing is None:
            raise PipelineError(f"Укажите тариф в конфигурации для модели {model}")
        call = APICall(
            request_id=request_id, role=role, model=model, usage=usage, batch=batch,
            cost_usd=pricing.price(usage, batch=batch),
        )
        with self._lock:
            report = self.report()
            for saved in report.calls:
                if saved.request_id == request_id:
                    if saved != call:
                        raise PipelineError("Повторный идентификатор API с другими данными")
                    return saved
            report.calls.append(call)
            report.total_usd += call.cost_usd
            write_json(self.path, report.model_dump(mode="json"))

        if usage.prompt_tokens >= self.warn_prompt_tokens:
            LOGGER.warning(
                "%s: %d входных токенов, порог предупреждения %d",
                role, usage.prompt_tokens, self.warn_prompt_tokens,
            )
        LOGGER.info(
            "%s: %d входных и %d выходных токенов, $%s",
            role, usage.prompt_tokens, usage.output_tokens, call.cost_usd,
        )
        return call
