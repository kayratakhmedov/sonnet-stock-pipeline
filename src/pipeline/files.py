"""File formats shared by the pipeline's command line and run storage."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import yaml


class PipelineError(Exception):
    """A failure that can be shown to the operator without a traceback."""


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
