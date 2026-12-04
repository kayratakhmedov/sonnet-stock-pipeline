"""Write a chronological progress log and a snapshot for polling clients."""

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Literal

from .files import write_json

LOGGER = logging.getLogger(__name__)
Status = Literal["waiting", "running", "done", "retrying", "needs_human", "error"]


class ProgressLog:
    def __init__(self, directory: Path) -> None:
        self.latest = directory / "progress.json"
        self.journal = directory / "progress.jsonl"
        self._lock = Lock()

    def recover(self) -> None:
        if not self.journal.exists() or not self.journal.stat().st_size:
            return
        with self.journal.open("r+b") as log:
            log.seek(-1, os.SEEK_END)
            if log.read(1) != b"\n":
                log.seek(0)
                log.truncate(log.read().rfind(b"\n") + 1)

    def emit(
        self,
        *,
        stage: str,
        substep: str,
        status: Status,
        percent: int,
        overall_percent: int,
        message_ru: str,
        message_uz: str,
    ) -> None:
        event = {
            "stage": stage,
            "substep": substep,
            "status": status,
            "percent": percent,
            "overall_percent": overall_percent,
            "message_ru": message_ru,
            "message_uz": message_uz,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        with self._lock:
            with self.journal.open("a", encoding="utf-8") as log:
                log.write(json.dumps(event, ensure_ascii=False) + "\n")
                log.flush()
                os.fsync(log.fileno())
            write_json(self.latest, event)
        LOGGER.log(logging.ERROR if status == "error" else logging.INFO, "%s", message_ru)
