"""Load versionable settings while keeping credentials in the environment."""

import os
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .brief_loader import Language
from .cost_tracker import ModelPricing
from .design_system import LAYOUT, design_revision, design_tokens
from .files import PipelineError, read_yaml


class StorageSettings(BaseModel):
    home: str | None = None


class LLMSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["anthropic", "mock"] = "anthropic"
    models: dict[str, str]
    pricing: dict[str, ModelPricing]
    effort: dict[str, Literal["low", "medium", "high", "xhigh", "max"] | None] = Field(default_factory=dict)
    output_tokens: dict[str, int] = Field(default_factory=dict)
    warn_prompt_tokens: int = Field(default=90_000, gt=0)
    use_batch_for_scheduled: bool = True


class EditingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opening_seconds: float = Field(.18, ge=0, le=.5)
    closing_seconds: float = Field(1.3, ge=1, le=3)
    max_speech_speed: float = Field(1.12, ge=1, le=1.25)
    music_gain: float = Field(.18, ge=0, le=1)
    # Narration characters a second, spaces and delivery pauses included, per language voice.
    characters_per_second: dict[str, float] = Field(default_factory=lambda: {"ru": 11.0, "uz": 13.5})


class PipelineSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    storage: StorageSettings = Field(default_factory=StorageSettings)
    llm: LLMSettings
    research: dict[str, JsonValue] = Field(default_factory=dict)
    footage: dict[str, JsonValue] = Field(default_factory=dict)
    tts: dict[str, JsonValue] = Field(default_factory=dict)
    editorial: dict[str, JsonValue] = Field(default_factory=dict)
    editing: EditingSettings | None = None
    license_guard: dict[str, JsonValue] = Field(default_factory=dict)
    output: dict[str, JsonValue] = Field(default_factory=dict)
    publish: dict[str, JsonValue] = Field(default_factory=dict)


class StyleSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand: dict[str, JsonValue]
    ai_badge: dict[str, str]
    video_layouts: dict[Language, Literal["classic", "editorial", "editorial_motion_v1"]] = Field(default_factory=dict)
    editorial_colors: dict[str, str] = Field(default_factory=dict)
    design_revision: str | None = None

    @property
    def agency(self) -> str:
        agency = self.brand.get("agency")
        if not isinstance(agency, str) or not agency.strip():
            raise PipelineError("Укажите название ведомства в style.brand.agency")
        return agency.strip()


class Settings(BaseModel):
    pipeline: PipelineSettings
    style: StyleSettings


def project_root() -> Path:
    package_root = Path(__file__).resolve().parents[2]
    for path in (package_root, Path.cwd(), *Path.cwd().parents):
        if (path / "config/pipeline.yaml").is_file() and (path / "config/style.yaml").is_file():
            return path
    raise PipelineError("Запустите команду из репозитория Project_MediaGrid")


def merge_settings(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    merged = base.copy()
    for key, value in overrides.items():
        saved = merged.get(key)
        merged[key] = merge_settings(saved, value) if (
            isinstance(saved, dict) and isinstance(value, dict)
        ) else value
    return merged


def reject_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise PipelineError("Ключи конфигурации должны быть строками")
            name = key.casefold()
            if name in {"api_key", "token", "secret", "password", "hf_token"} or name.endswith(
                ("_api_key", "_password", "_secret", "_bot_token")
            ):
                raise PipelineError("Храните ключи и пароли в переменных окружения или в .env")
            reject_secrets(item)
    elif isinstance(value, list):
        for item in value:
            reject_secrets(item)


def load_settings(
    root: Path, *, config: Path | None = None, style: Path | None = None,
) -> Settings:
    load_dotenv(root / ".env")
    pipeline_data = read_yaml(root / "config/pipeline.yaml")
    style_data = read_yaml(root / "config/style.yaml")
    if config is not None:
        pipeline_data = merge_settings(pipeline_data, read_yaml(config))
    if style is not None:
        style_data = merge_settings(style_data, read_yaml(style))
    if LAYOUT in style_data.get("video_layouts", {}).values():
        tokens = design_tokens(root)
        style_data["design_revision"] = design_revision(root)
        footage = pipeline_data.setdefault("footage", {})
        for setting, key in (("minimum_video_fraction", "minimum_main_video_fraction"),
                             ("minimum_media_fraction", "minimum_main_media_fraction")):
            limit = tokens["video"][key]
            footage[setting] = max(limit, footage.get(setting, limit))
    reject_secrets(pipeline_data)
    reject_secrets(style_data)
    return Settings.model_validate({"pipeline": pipeline_data, "style": style_data})


def data_home(root: Path, settings: Settings, override: Path | None) -> Path:
    if override is not None:
        return override.expanduser().resolve()
    if environment_home := os.environ.get("PIPELINE_HOME"):
        return Path(environment_home).expanduser().resolve()
    if configured_home := settings.pipeline.storage.home:
        return (root / Path(configured_home).expanduser()).resolve()
    return root
