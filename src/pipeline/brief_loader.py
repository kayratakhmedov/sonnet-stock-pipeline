"""Validate and normalize the input shared by file, quick, and future web entry points."""

import re
import unicodedata
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from .files import read_yaml

Language = Literal["uz", "ru"]
Duration = Annotated[int, Field(strict=True, ge=30, le=120)]

CYRILLIC = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюяўқғҳ",
    (
        "a", "b", "v", "g", "d", "e", "yo", "zh", "z", "i", "y", "k", "l", "m",
        "n", "o", "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch",
        "", "y", "", "e", "yu", "ya", "o", "q", "g", "h",
    ),
    strict=True,
))
SLUG_TRANSLATION = str.maketrans(CYRILLIC | {"ʻ": "", "ʼ": "", "’": "", "'": ""})


class Brief(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str | None = None
    agency: str = Field(default="Demo Agency", min_length=1)
    agency_id: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")
    languages: list[Language] = Field(default_factory=lambda: ["uz", "ru"], min_length=1)
    voice: Literal["female", "male"] = "female"
    variants: int = Field(default=1, ge=1, strict=True)
    task: str | None = None
    facts: str | None = None
    source_url: HttpUrl | None = None
    footage_urls: list[HttpUrl] = Field(default_factory=list, max_length=8)
    cta: str | None = None
    target_duration_sec: Literal["auto"] | Duration = "auto"
    content_category: Literal["social", "policy"] | None = None

    @field_validator("id", "task", "facts", "source_url", "cta", "content_category", mode="before")
    @classmethod
    def empty_is_absent(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("languages")
    @classmethod
    def unique_languages(cls, value: list[Language]) -> list[Language]:
        if len(set(value)) != len(value):
            raise ValueError("Языки в брифе должны быть уникальными")
        return value

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if self.source_url and (self.source_url.username or self.source_url.password):
            raise ValueError("Ссылка на источник должна быть без учётных данных")
        if any(url.username or url.password for url in self.footage_urls):
            raise ValueError("Ссылки на видео должны быть без учётных данных")
        if not self.task and not self.source_url:
            raise ValueError("Укажите задачу или ссылку на источник")
        return self


def load_brief(path: Path, *, agency: str) -> Brief:
    return Brief.model_validate({"agency": agency, **read_yaml(path)})


def brief_slug(brief: Brief) -> str:
    label = brief.id or brief.task or "source"
    label = label.casefold().translate(SLUG_TRANSLATION)
    label = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", label).strip("-")[:48].rstrip("-") or "brief"
