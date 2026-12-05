"""Single-worker web queue sharing the CLI's run store and stage plan."""

import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from pipeline.approval_telegram import save_decision
from pipeline.automation import revise
from pipeline.brief_loader import Brief
from pipeline.cost_tracker import CostTracker
from pipeline.files import EditorialHold, PipelineError, read_json, write_json
from pipeline.llm.schemas import Script
from pipeline.packager import latest_manifest, package_status
from pipeline.production import STAGES, pipeline_stages
from pipeline.progress import ProgressLog
from pipeline.run_store import RunStore
from pipeline.runner import StageContext, execute
from pipeline.script_writer import audit_stage, check_facts, normalize_script_display, write_checked
from pipeline.settings import Settings

LOGGER = logging.getLogger(__name__)


class Jobs:
    def __init__(self, store: RunStore, settings: Settings, *, mock_offered: bool) -> None:
        self.store = store
        self.settings = settings
        self.mock_offered = mock_offered
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="press-desk")
        self._lock = Lock()
        self.active: dict[str, Future] = {}

    def submit(
        self, run_id: str, action, *, final: str, through: str | None = None,
        operation: dict | None = None,
    ) -> str:
        directory = self.store.directory(run_id)
        path = directory / "web-job.json"
        with self._lock:
            current = self.active.get(run_id)
            if current and not current.done():
                raise PipelineError("Этот запуск уже выполняется")
            job = {"submitted": time.time(), "through": through, "operation": operation}
            write_json(path, {**job, "status": "queued"})

            def work():
                started = time.time()
                job["started"] = started
                write_json(path, {**job, "status": "running"})
                try:
                    action()
                    if final == "review":
                        with self.store.lock(run_id):
                            ProgressLog(directory).emit(
                                stage="script_audit", substep="review", status="needs_human",
                                percent=100, overall_percent=23,
                                message_ru="Сценарий ждёт вашего решения",
                                message_uz="Ssenariy qaroringizni kutmoqda",
                            )
                    manifest = self.manifest(run_id) if final == "done" else None
                    write_json(path, {**job, "status": package_status(manifest) if manifest else final,
                                      "seconds": round(time.time() - started, 1)})
                except EditorialHold as exc:
                    status = "review" if exc.stage == "script_audit" else "blocked"
                    write_json(path, {**job, "status": status, "issue": str(exc), "issue_uz": exc.message_uz})
                except Exception as exc:  # noqa: BLE001 - keep the queue running
                    error = str(exc) if isinstance(exc, PipelineError) else type(exc).__name__
                    LOGGER.error("Заказ %s: %s", run_id, error)
                    write_json(path, {**job, "status": "error", "error": error})
            self.active[run_id] = self.pool.submit(work)
        return run_id

    def start(self, data: dict, *, review: bool, mock: bool) -> str:
        brief = Brief.model_validate(data)
        settings = self.settings.model_copy(deep=True)
        if mock and self.mock_offered:
            settings.pipeline.llm.provider = "mock"
        # SPEC 5.2.1: the press desk stops and shows a script that failed its audit to a person.
        settings.pipeline.editorial["hold_on_script"] = True
        snapshot = self.store.create(brief, settings, lang=None)
        return self.render(snapshot.run_id, reviewing=review)

    def render(self, run_id: str, *, reviewing: bool = False) -> str:
        snapshot = self.store.load(run_id)
        through = "script_audit" if reviewing else None
        return self.submit(
            run_id, lambda: execute(self.store, snapshot, pipeline_stages(through)),
            final="review" if reviewing else "done", through=through,
        )

    def retry(self, run_id: str) -> str:
        path = self.store.directory(run_id) / "web-job.json"
        state = read_json(path) if path.exists() else {}
        operation = state.get("operation") or {}
        if operation.get("kind") == "revision":
            return self.revision(run_id, operation["scene"], operation["note"], operation["label"],
                                 operation.get("label_uz", ""))
        if operation.get("kind") == "edit_script":
            return self.edit_script(run_id, operation["rows"], operation["note"],
                                    rewrite=operation["rewrite"])
        return self.render(run_id, reviewing=state.get("through") == "script_audit")

    def edit_script(self, run_id: str, rows: list, note: str, *, rewrite: bool) -> str:
        snapshot = self.store.load(run_id)
        run = self.store.directory(run_id)
        if (run / "render").exists():
            raise PipelineError("Монтаж уже выполнен. Для готового ролика доступна доработка сцены")

        def change():
            with self.store.lock(run_id):
                if (run / "render").exists():
                    raise PipelineError("После монтажа используйте доработку сцены")
                previous = read_json(run / "script_audit/result.json")
                script = Script.model_validate(previous["script"])
                llm = snapshot.settings.pipeline.llm
                cost = CostTracker(run / "cost.json", llm.pricing,
                                   warn_prompt_tokens=llm.warn_prompt_tokens)
                context = StageContext(snapshot, run, {"brief": read_json(run / "brief/result.json")}, cost)
                if plan := previous.get("story_plan"):
                    context.results["story_plan"] = plan
                context.results["research"] = previous.get("research")
                if rewrite:
                    if llm.provider == "mock":
                        for version in script.versions:
                            hooks = version.hook_options
                            version.hook_options = hooks[1:] + hooks[:1]
                            version.title = version.hook_options[0]
                        facts = check_facts(context, script)
                    else:
                        script, facts = write_checked(context, [note or "Усилить хук"], script)
                else:
                    changed_scenes = set()
                    for version in script.versions:
                        offset = 1 if version.language == "uz" else 3
                        if len(rows) != len(version.scenes):
                            raise PipelineError("Оставьте то же количество сцен")
                        for i, (scene, row) in enumerate(zip(version.scenes, rows, strict=True)):
                            if len(row) < offset + 2:
                                raise PipelineError("Не заполнен текст сцены")
                            voiceover = str(row[offset] or "").strip()
                            label = str(row[offset + 1] or "").strip()
                            if (voiceover, label) != (scene.voiceover, scene.on_screen_text):
                                changed_scenes.add(i)
                                scene.voiceover = voiceover
                                scene.on_screen_text = label
                                scene.takeaway = label
                    for version in script.versions:
                        for i in changed_scenes:
                            scene = version.scenes[i]
                            scene.illustration = None
                            if scene.accent and scene.accent.kind in {"title", "key_message"}:
                                scene.accent.heading = scene.on_screen_text
                    try:
                        script = normalize_script_display(context, Script.model_validate(script.model_dump()))
                    except ValidationError as exc:
                        raise PipelineError("Проверьте язык, длину и заполнение сцен") from exc
                    facts = check_facts(context, script)
                if any(claim.classification == "unsupported" for claim in facts.claims):
                    raise PipelineError("Fact Guard обнаружил неподтверждённые утверждения")
                context.results["script"] = {"script": script.model_dump(mode="json"),
                                             "facts": facts.model_dump(mode="json"),
                                             "story_plan": previous.get("story_plan"),
                                             "research": previous.get("research")}
                with TemporaryDirectory(dir=run, prefix=".review-") as temporary:
                    draft = Path(temporary)
                    result = audit_stage(context, draft)
                    write_json(draft / "result.json", result)
                    archived = run / "reviews" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
                    archived.mkdir(parents=True)
                    stages = [stage.name for stage in STAGES]
                    dependents = stages[stages.index("script_audit"):stages.index("render")]
                    moved = []
                    try:
                        for name in dependents:
                            if (directory := run / name).exists():
                                directory.rename(archived / name)
                                moved.append(name)
                        draft.rename(run / "script_audit")
                    except OSError:
                        for name in reversed(moved):
                            (archived / name).rename(run / name)
                        raise
        operation = {"kind": "edit_script", "rows": rows, "note": note, "rewrite": rewrite}
        return self.submit(run_id, change, final="review", through="script_audit", operation=operation)

    def revision(self, run_id: str, scene: int, note: str, label: str, label_uz: str = "") -> str:
        operation = {"kind": "revision", "scene": scene, "note": note, "label": label, "label_uz": label_uz}
        return self.submit(run_id, lambda: revise(self.store, run_id, scene, note, label=label, label_uz=label_uz),
                           final="done", operation=operation)

    def approve(self, run_id: str, expected_version: int | None = None) -> str:
        with self.store.lock(run_id) as directory:
            if not (directory / "package/result.json").is_file():
                raise PipelineError("Дождитесь готового ролика")
            save_decision(directory, "approved", expected_version=expected_version)
        return run_id

    def remake(self, run_id: str) -> str:
        previous = self.store.load(run_id)
        settings = self.settings.model_copy(deep=True)
        settings.pipeline.llm.provider = previous.settings.pipeline.llm.provider
        settings.pipeline.editorial["hold_on_script"] = True
        snapshot = self.store.create(previous.brief, settings, lang=previous.language_override)
        return self.render(snapshot.run_id)

    def history(self) -> list[tuple[str, str]]:
        root = self.store.home / "runs"
        if not root.exists():
            return []
        entries = []
        for p in root.iterdir():
            if (p / "run.json").is_file():
                data = read_json(p / "run.json")
                status = self.state(p.name)
                created = datetime.fromisoformat(data["created_at"]).astimezone(ZoneInfo("Asia/Tashkent"))
                manifest = self.manifest(p.name)
                verdict = "/".join(dict.fromkeys(entry["verdict"] for entry in manifest["versions"])) if manifest else ""
                entries.append((created, p.name, data["brief"].get("task") or p.name,
                                status.get("status", "unknown"), verdict))
        return [(f"{created:%Y-%m-%d %H:%M:%S} · {task[:65]} · {status}"
                 + (f" · {verdict}" if verdict else "") + f" · {run_id[-6:]}", run_id)
                for created, run_id, task, status, verdict in sorted(entries, reverse=True)[:50]]

    def state(self, run_id: str) -> dict:
        run = self.store.directory(run_id)
        path = run / "web-job.json"
        if path.exists():
            state = read_json(path)
            if state.get("status") in {"queued", "running"} and run_id not in self.active:
                return {**state, "status": "error", "error": "Работа прервана. Повторите с этого шага"}
            if state.get("status") == "done" and (manifest := self.manifest(run_id)):
                return {**state, "status": package_status(manifest)}
            return state
        if manifest := self.manifest(run_id):
            return {"status": package_status(manifest)}
        progress = run / "progress.json"
        if progress.is_file() and (event := read_json(progress))["status"] == "needs_human":
            status = "review" if event["stage"] == "script_audit" else "blocked"
            return {"status": status, "issue": event["message_ru"], "issue_uz": event["message_uz"]}
        if (run / "script_audit").exists():
            return {"status": "review"}
        return {"status": "queued"}

    def manifest(self, run_id: str) -> dict | None:
        return latest_manifest(self.store.home / "output" / run_id)
