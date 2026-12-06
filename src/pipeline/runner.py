"""Run ordered stages and publish each successful stage directory atomically."""

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

from .cost_tracker import CostReport, CostTracker
from .files import EditorialHold, PipelineError, read_json, write_json
from .progress import ProgressLog, Status
from .run_store import RunSnapshot, RunStore

StageResult = dict[str, Any]
LOGGER = logging.getLogger(__name__)
WARNINGS = "editorial_warnings.json"


@dataclass(frozen=True)
class StageContext:
    snapshot: RunSnapshot
    run_dir: Path
    results: dict[str, StageResult]
    cost: CostTracker
    notify: Callable[[str, int, str, str, Status], None] | None = None

    def report(self, substep: str, percent: int, ru: str, uz: str,
               status: Status = "running") -> None:
        if self.notify:
            self.notify(substep, percent, ru, uz, status)


@dataclass(frozen=True)
class Stage:
    name: str
    title_ru: str
    title_uz: str
    execute: Callable[[StageContext, Path], StageResult]
    require: Callable[[StageContext], None] | None = None


@dataclass(frozen=True)
class RunResult:
    completed: list[str]
    reused: list[str]
    cost: CostReport


def execute(
    store: RunStore, snapshot: RunSnapshot, stages: Sequence[Stage],
) -> RunResult:
    names = [stage.name for stage in stages]
    if (
        not names or len(set(names)) != len(names)
        or any(re.fullmatch(r"[a-z][a-z0-9_]*", name) is None for name in names)
    ):
        raise ValueError("Ожидается непустой список этапов с уникальными идентификаторами")

    with store.lock(snapshot.run_id) as directory:
        progress = ProgressLog(directory)
        progress.recover()
        llm = snapshot.settings.pipeline.llm
        cost = CostTracker(
            directory / "cost.json", llm.pricing, warn_prompt_tokens=llm.warn_prompt_tokens,
        )
        cost.initialize()
        context = StageContext(snapshot, directory, {}, cost)
        reused = []
        for index, stage in enumerate(stages):
            checkpoint = directory / stage.name
            start_percent = index * 100 // len(stages)
            end_percent = (index + 1) * 100 // len(stages)
            try:
                if stage.require:
                    stage.require(context)
            except EditorialHold as hold:
                progress.emit(
                    stage=hold.stage, substep="review", status="needs_human",
                    percent=100, overall_percent=start_percent,
                    message_ru=str(hold), message_uz=hold.message_uz,
                )
                raise
            if checkpoint.is_dir():
                result = read_json(checkpoint / "result.json")
                if not isinstance(result, dict):
                    raise PipelineError(f"Повреждён результат этапа {stage.name}")
                context.results[stage.name] = result
                reused.append(stage.name)
                progress.emit(
                    stage=stage.name, substep="resume", status="done",
                    percent=100, overall_percent=end_percent,
                    message_ru=f"{stage.title_ru} · результат восстановлен",
                    message_uz=f"{stage.title_uz} · natija tiklandi",
                )
                continue

            progress.emit(
                stage=stage.name, substep="start", status="running",
                percent=0, overall_percent=start_percent,
                message_ru=f"{stage.title_ru} · выполняется",
                message_uz=f"{stage.title_uz} · bajarilmoqda",
            )
            try:
                with TemporaryDirectory(dir=directory, prefix=f".{stage.name}-") as scratch:
                    stage_dir = Path(scratch)
                    def notify(
                        substep: str, pct: int, ru: str, uz: str, status: Status, *,
                        label: str = stage.name, lower: int = start_percent, upper: int = end_percent,
                    ) -> None:
                        progress.emit(
                            stage=label, substep=substep, status=status, percent=pct,
                            overall_percent=lower + (upper - lower) * pct // 100,
                            message_ru=ru, message_uz=uz,
                        )

                    result = stage.execute(replace(context, notify=notify), stage_dir)
                    if not isinstance(result, dict):
                        raise PipelineError(f"Этап {stage.name} должен вернуть JSON-объект")
                    write_json(stage_dir / "result.json", result)
                    stage_dir.rename(checkpoint)
            except (Exception, KeyboardInterrupt) as exc:
                progress.emit(
                    stage=stage.name, substep="failed", status="error",
                    percent=0, overall_percent=start_percent,
                    message_ru=f"{stage.title_ru} · ошибка ({type(exc).__name__})",
                    message_uz=f"{stage.title_uz} · xatolik ({type(exc).__name__})",
                )
                if isinstance(exc, (PipelineError, KeyboardInterrupt)):
                    raise
                raise PipelineError(f"Ошибка этапа {stage.name}: {type(exc).__name__}") from exc

            context.results[stage.name] = result
            progress.emit(
                stage=stage.name, substep="complete", status="done",
                percent=100, overall_percent=end_percent,
                message_ru=f"{stage.title_ru} · готово",
                message_uz=f"{stage.title_uz} · tayyor",
            )
        return RunResult(names, reused, cost.report())


def editorial_gate(context: StageContext, setting: str, stage: str, hold: EditorialHold | None) -> None:
    """Pass, pause, or continue with a recorded warning after an editorial check.

    SPEC 5.2.1: an automatic run continues with a needs_human mark, while the press desk stops
    and shows the work to a person. ``editorial.<setting>`` chooses the behaviour per check.
    """
    path = context.run_dir / WARNINGS
    previous = read_json(path) if path.is_file() else []
    warnings = [entry for entry in previous if entry["stage"] != stage]
    if hold and not context.snapshot.settings.pipeline.editorial.get(setting, False):
        LOGGER.warning("Редакционная проверка %s не пройдена, продолжаем: %s", stage, hold)
        warnings.append({"stage": stage, "message_ru": str(hold), "message_uz": hold.message_uz})
        hold = None
    if warnings != previous:
        write_json(path, warnings)
    if hold:
        raise hold


def editorial_warnings(run_dir: Path) -> list[dict]:
    path = run_dir / WARNINGS
    return read_json(path) if path.is_file() else []


def prepare_brief(context: StageContext, _directory: Path) -> StageResult:
    from .footage.web import VIDEO_EXTENSION, social_page
    from .source import read_article

    brief = context.snapshot.brief
    data = brief.model_dump(mode="json")
    if brief.source_url:
        page = str(brief.source_url)
        try:
            source = read_article(page)
        except PipelineError as exc:
            # With a task or facts in the brief, an unreadable page (scripted site, bot wall, video post)
            # is not fatal: topic research reads the same link with Claude's web fetch.
            if not (brief.task or brief.facts):
                raise
            if not (social_page(page) or VIDEO_EXTENSION.search(urlsplit(page).path)):
                LOGGER.warning("Текст источника не извлечён, его прочтёт исследование темы: %s", exc)
                data["source_error"] = str(exc)
            data["source_checked"] = True
        else:
            data.update(source_url=source["url"], source_title=source["title"], source_text=source["text"])
    return data


CORE_STAGES = (Stage("brief", "Подготовка брифа", "Brifni tayyorlash", prepare_brief),)
