"""Persistent run inputs, checkpoint paths, and an exclusive lock per run."""

import fcntl
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel

from .agency_registry import lookup
from .brief_loader import Brief, Language, brief_slug
from .files import PipelineError, read_json, write_json
from .settings import Settings, project_root

RUN_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class RunSnapshot(BaseModel):
    schema_version: Literal[1] = 1
    run_id: str
    created_at: datetime
    brief: Brief
    settings: Settings
    language_override: Language | None = None
    variant: int = 1


class RunStore:
    def __init__(self, home: Path) -> None:
        self.home = home

    def directory(self, run_id: str) -> Path:
        if len(run_id) > 100 or RUN_ID.fullmatch(run_id) is None:
            raise PipelineError("Некорректный идентификатор запуска")
        directory = self.home / "runs" / run_id
        if directory.is_symlink():
            raise PipelineError("Каталог запуска не должен быть символической ссылкой")
        return directory

    def create(
        self, brief: Brief, settings: Settings, *, lang: Language | None, variant: int = 1,
    ) -> RunSnapshot:
        if brief.agency_id:
            entry = lookup(project_root(), brief.agency_id)
            if entry["status"] == "demo" and settings.pipeline.llm.provider != "mock":
                raise PipelineError("Демонстрационная организация доступна в режиме черновика")
        for name in ("runs", "cache", "output"):
            (self.home / name).mkdir(parents=True, exist_ok=True)
        run_id = f"{brief_slug(brief)}-{uuid4().hex[:12]}"
        directory = self.directory(run_id)
        directory.mkdir(mode=0o700)
        snapshot = RunSnapshot(
            run_id=run_id,
            created_at=datetime.now(UTC),
            brief=brief.model_copy(update={"languages": [lang]}) if lang else brief,
            settings=settings,
            language_override=lang, variant=variant,
        )
        write_json(directory / "run.json", snapshot.model_dump(mode="json"))
        return snapshot

    def load(self, run_id: str) -> RunSnapshot:
        path = self.directory(run_id) / "run.json"
        if not path.is_file():
            raise PipelineError(f"Запуск {run_id} не найден в {self.home / 'runs'}")
        snapshot = RunSnapshot.model_validate(read_json(path))
        if snapshot.run_id != run_id:
            raise PipelineError("Сохранённый идентификатор не совпадает с каталогом запуска")
        return snapshot

    @contextmanager
    def lock(self, run_id: str) -> Iterator[Path]:
        directory = self.directory(run_id)
        with (directory / ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise PipelineError(f"Запуск {run_id} уже выполняется") from exc
            yield directory
