"""File formats shared by the pipeline's command line and run storage."""

import json
import os
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import yaml


class PipelineError(Exception):
    """A failure that can be shown to the operator without a traceback."""


class InvalidOutput(PipelineError):
    """Claude's reply broke the output rules again after a repair turn."""


class EditorialHold(PipelineError):
    """Production is paused at a completed editorial check."""

    def __init__(self, stage: str, message: str, message_uz: str) -> None:
        super().__init__(message)
        self.stage = stage
        self.message_uz = message_uz


def json_digest(data: Any) -> str:
    return sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f" (строка {mark.line + 1})" if mark else ""
        raise PipelineError(f"Некорректный YAML в {path}{location}") from exc
    except (OSError, UnicodeError) as exc:
        raise PipelineError(f"Не удалось прочитать YAML: {path}") from exc
    if not isinstance(data, dict) or any(not isinstance(key, str) for key in data):
        raise PipelineError(f"Ожидается YAML-объект со строковыми ключами: {path}")
    return data


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise PipelineError(f"Не удалось прочитать JSON: {path}") from exc


def write_json(path: Path, data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    # Caches such as cache/web-search start empty in a fresh container.
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}-", delete=False,
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
