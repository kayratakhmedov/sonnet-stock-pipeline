"""Cloud command-line entry points for creating and resuming pipeline runs."""

import argparse
import json
import logging
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from .brief_loader import Brief, load_brief
from .files import PipelineError, read_json, write_json
from .packager import package_status
from .run_store import RunSnapshot, RunStore
from .runner import execute
from .settings import Settings, data_home, load_settings, project_root

LOGGER = logging.getLogger(__name__)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="pipeline", description="Sonnet Stock Pipeline")
    commands = cli.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Запустить YAML-бриф или возобновить работу")
    run.add_argument("--brief", type=Path, help="Файл с брифом")
    run.add_argument("--resume", metavar="RUN_ID", help="Идентификатор сохранённого запуска")
    run.add_argument("--redo", metavar="STAGE", help="С --resume: выполнить заново этот и следующие этапы")

    quick = commands.add_parser("quick", help="Создать запуск без YAML-брифа")
    quick.add_argument("--agency", help="Название ведомства")
    quick.add_argument("--task", help="Задача своими словами")
    quick.add_argument("--facts", type=Path, help="Текстовый файл с фактами")
    quick.add_argument("--url", help="Ссылка на исходную страницу")

    batch = commands.add_parser("batch", help="Обработать очередь YAML-брифов")
    batch.add_argument("queue", type=Path)
    revise = commands.add_parser("revise", help="Собрать новую версию с доработкой сцены")
    revise.add_argument("--run", required=True)
    revise.add_argument("--scene", type=int, required=True)
    revise.add_argument("--note", required=True)
    revise.add_argument("--text", default="", help="Новый русский экранный текст")
    revise.add_argument("--text-uz", default="", help="Новый узбекский экранный текст")
    telegram = commands.add_parser("telegram-sync", help="Получить решения Telegram")
    for command in (run, quick, batch, revise, telegram):
        command.add_argument("--config", type=Path, help="Переопределения pipeline.yaml")
        command.add_argument("--style", type=Path, help="Переопределения style.yaml")
        command.add_argument("--home", type=Path, help="Каталог runs, cache и output")
        command.add_argument("--mock", action="store_true", help="Явный режим демонстрации")
        command.add_argument("--through", help="Последний этап запуска")
        command.add_argument("--lang", choices=("uz", "ru"), help="Выпустить один язык")
    return cli


def resume_run(args: argparse.Namespace, store: RunStore, requested: Settings) -> RunSnapshot:
    saved = store.load(args.resume)
    if args.lang and saved.brief.languages != [args.lang]:
        raise PipelineError("Для другого языка создайте новый запуск")
    # Claude models, effort and token limits may change between attempts (to cut cost or after a
    # model is retired): finished stages keep their results, the remaining ones use the new choice.
    llm = requested.pipeline.llm
    if llm.provider == saved.settings.pipeline.llm.provider and llm != saved.settings.pipeline.llm:
        pipeline = saved.settings.pipeline.model_copy(update={"llm": llm})
        saved = saved.model_copy(update={"settings": saved.settings.model_copy(update={"pipeline": pipeline})})
        write_json(store.directory(saved.run_id) / "run.json", saved.model_dump(mode="json"))
        LOGGER.info("Оставшиеся этапы используют модели Claude из текущей конфигурации")
    if args.config and requested.pipeline != saved.settings.pipeline:
        raise PipelineError("Для другой конфигурации создайте новый запуск")
    if args.style and requested.style != saved.settings.style:
        raise PipelineError("Для другого стиля создайте новый запуск")
    if args.brief:
        brief = load_brief(args.brief, agency=saved.settings.style.agency)
        if saved.language_override:
            brief = brief.model_copy(update={"languages": [saved.language_override]})
        if brief != saved.brief:
            raise PipelineError("Бриф отличается от сохранённого. Создайте новый запуск")
    if redo := getattr(args, "redo", None):
        # After a fix to a check, its stage and everything built on its result run again;
        # earlier stages keep their results and the Claude replies cached for them.
        from .production import STAGES

        names = [stage.name for stage in STAGES]
        if redo not in names:
            raise PipelineError(f"Неизвестный этап: {redo}")
        directory = store.directory(saved.run_id)
        for name in names[names.index(redo):]:
            shutil.rmtree(directory / name, ignore_errors=True)
        LOGGER.info("Этап %s и следующие выполняются заново", redo)
    return saved


def quick_brief(args: argparse.Namespace, settings: Settings) -> Brief:
    facts = None
    if args.facts:
        try:
            facts = args.facts.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise PipelineError(f"Не удалось прочитать файл фактов: {args.facts}") from exc
    return Brief.model_validate({
        "agency": args.agency if args.agency is not None else settings.style.agency,
        "task": args.task,
        "facts": facts,
        "source_url": args.url,
    })


def main(argv: Sequence[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    if args.command == "run" and not args.brief and not args.resume:
        cli.error("для run требуется --brief или --resume")
    if args.command == "run" and args.redo and not args.resume:
        cli.error("--redo работает только вместе с --resume")

    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        root = project_root()
        settings = load_settings(root, config=args.config, style=args.style)
        if args.mock:
            settings.pipeline.llm.provider = "mock"
        store = RunStore(data_home(root, settings, args.home))
        if args.command in {"batch", "revise", "telegram-sync"}:
            from .approval_telegram import sync_telegram
            from .automation import batch, revise

            if args.command == "batch":
                rows = batch(args.queue, store, settings, lang=args.lang, through=args.through)
                for row in rows:
                    LOGGER.info("%s · %s · %ss · $%s · %s", row["brief"], row["status"],
                                row["seconds"], row["api_cost_usd"], row.get("output", ""))
                print(json.dumps(rows, ensure_ascii=False))
                return int(any(row["status"] in {"error", "review"} for row in rows))
            result = (revise(store, args.run, args.scene, args.note, label=args.text, label_uz=args.text_uz)
                      if args.command == "revise" else {"decisions": sync_telegram(store.home)})
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.command == "run" and args.resume:
            snapshot = resume_run(args, store, settings)
        else:
            brief = (
                load_brief(args.brief, agency=settings.style.agency)
                if args.command == "run" else quick_brief(args, settings)
            )
            if brief.variants > 1:
                from .automation import make_variants

                report = make_variants(store, settings, brief, lang=args.lang, through=args.through)
                print(json.dumps(report, ensure_ascii=False))
                return int(all(row["status"] == "review" for row in report["variants"]))
            snapshot = store.create(brief, settings, lang=args.lang)

        LOGGER.info("Запуск %s", snapshot.run_id)
        from .production import pipeline_stages

        if args.mock and snapshot.settings.pipeline.llm.provider != "mock":
            raise PipelineError("Для режима демонстрации создайте новый запуск")
        result = execute(store, snapshot, pipeline_stages(args.through))
        total = format(result.cost.total_usd, "f")
        manifest_path = store.directory(snapshot.run_id) / "package/result.json"
        manifest = read_json(manifest_path) if "package" in result.completed else None
        LOGGER.info("Стоимость API $%s", total)
        print(json.dumps({
            "run_id": snapshot.run_id,
            "run_dir": str(store.directory(snapshot.run_id)),
            "languages": snapshot.brief.languages,
            "completed_steps": result.completed,
            "reused_steps": result.reused,
            "api_cost_usd": total,
            "status": package_status(manifest) if manifest else "done",
            "output": manifest["directory"] if manifest else None,
        }, ensure_ascii=False))
        return 0
    except ValidationError as exc:
        for error in exc.errors(include_input=False, include_context=False, include_url=False):
            field = ".".join(str(part) for part in error["loc"]) or "бриф или конфигурация"
            LOGGER.error("%s · %s", field, error["msg"])
    except (PipelineError, OSError) as exc:
        LOGGER.error("%s", exc)
    except KeyboardInterrupt:
        LOGGER.error("Запуск прерван. Для продолжения используйте --resume")
        return 130
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
