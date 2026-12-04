"""Batch queue, variant selection and targeted edits shared by the CLI and web."""

import fcntl
import logging
import shutil
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .brief_loader import Brief, load_brief
from .cost_tracker import CostTracker
from .files import PipelineError, read_json, write_json
from .footage_stage import Shot, select_footage
from .llm.client import Claude
from .packager import package_entry
from .production import pipeline_stages
from .qc import check
from .revisions import apply_revision, render_revision
from .run_store import RunStore
from .runner import StageContext, execute
from .settings import Settings
from .timeline_builder import FPS, _prepare_asset

LOGGER = logging.getLogger(__name__)


def _rating(manifest: dict) -> tuple[float, int]:
    scores = []
    passed = 0
    for version in manifest["versions"]:
        report = read_json(Path(manifest["directory"]) / version["path"] / "metadata.json")
        audit = report["final_audit"]["history"]
        if audit:
            scores.extend(item["score"] for item in audit[-1]["scores"])
        passed += report["qc"]["status"] == "pass"
    return (sum(scores) / len(scores) if scores else 0, passed)


def make_variants(store: RunStore, settings: Settings, brief: Brief, *, lang=None, through=None) -> dict:
    rows = []
    for index in range(brief.variants):
        snapshot = store.create(brief, settings, lang=lang, variant=index + 1)
        execute(store, snapshot, pipeline_stages(through))
        directory = store.directory(snapshot.run_id)
        package = directory / "package/result.json"
        if package.exists():
            manifest = read_json(package)
            rows.append({"run_id": snapshot.run_id, "rating": _rating(manifest),
                         "manifest": manifest["directory"]})
        else:
            rows.append({"run_id": snapshot.run_id, "rating": (0, 0)})
    selected = max(rows, key=lambda row: row["rating"])
    report = {"selected": selected["run_id"], "variants": rows,
              "reason": "Итоговый аудит, затем число версий с пройденным QC"}
    destination = store.directory(selected["run_id"]) / "variants.json"
    write_json(destination, report)
    return report


def batch(queue: Path, store: RunStore, settings: Settings, *, lang=None, through=None) -> list[dict]:
    if not queue.is_dir():
        raise PipelineError("Очередь должна быть каталогом с YAML-брифами")
    files = sorted([*queue.glob("*.yaml"), *queue.glob("*.yml")])
    if len(files) > 100:
        raise PipelineError("Один пакет может содержать до 100 брифов")
    store.home.mkdir(parents=True, exist_ok=True)
    state_path = store.home / "batch-state.json"
    with state_path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read_json(state_path) if state_path.is_file() else {}
        rows = []
        for path in files:
            started = time.monotonic()
            key = sha256(path.name.encode() + b"\0" + path.read_bytes()).hexdigest()
            row = {"brief": path.name, "run_id": state.get(key), "status": "error", "api_cost_usd": None}
            try:
                if key in state:
                    snapshot = store.load(state[key])
                else:
                    brief = load_brief(path, agency=settings.style.agency)
                    snapshot = store.create(brief, settings, lang=lang)
                    state[key] = snapshot.run_id
                    write_json(state_path, state)
                row["run_id"] = snapshot.run_id
                result = execute(store, snapshot, pipeline_stages(through))
                directory = store.directory(snapshot.run_id)
                row.update(status="reused" if len(result.completed) == len(result.reused) else "done",
                           api_cost_usd=format(result.cost.total_usd, "f"))
                if (package := directory / "package/result.json").exists():
                    row["output"] = read_json(package)["directory"]
            except (PipelineError, ValueError, OSError) as exc:
                row["error"] = str(exc) if isinstance(exc, PipelineError) else type(exc).__name__
                LOGGER.error("%s: %s", path.name, row["error"])
            row["seconds"] = round(time.monotonic() - started, 2)
            rows.append(row)
        write_json(store.home / "batch-summary.json", {"jobs": rows})
    return rows


def _live_replacement(context: StageContext, note: str, number: int, work: Path) -> list[dict]:
    config = context.snapshot.settings.pipeline.llm
    if config.provider == "mock":
        return []
    audit = context.results["script_audit"]
    shot = Claude(config, context.cost).ask(
        "shot_planner", "Rewrite stock search to implement the editor's note for one scene. "
        "Keep the meaning of the existing scene. Provide three English queries.",
        {"note": note, "scenes": [v["scenes"][number - 1] for v in audit["script"]["versions"]]},
        Shot,
    )
    context.results["shot_plan"] = {"scenes": [shot.model_dump(mode="json")]}
    return select_footage(context, work)["scenes"][0]["items"]


def revise(store: RunStore, run_id: str, scene: int, note: str, *, label: str = "") -> dict:
    if not note.strip() or len(label.split()) > 5:
        raise PipelineError("Укажите комментарий и до пяти слов в новом экранном тексте")
    snapshot = store.load(run_id)
    with store.lock(run_id) as run:
        manifest = read_json(run / "package/result.json")
        root = Path(manifest["directory"]).parent
        latest = max((p for p in root.iterdir() if p.is_dir() and p.name[1:].isdigit()
                      and p.name.startswith("v")), key=lambda p: int(p.name[1:]))
        previous = read_json(latest / "manifest.json")
        version = previous["version"] + 1
        current = root / f"v{version}"
        audit = read_json(run / "final_audit/result.json")
        if not 1 <= scene <= len(read_json(run / "script_audit/result.json")["script"]["versions"][0]["scenes"]):
            raise PipelineError("Номер сцены выходит за пределы сценария")
        config = snapshot.settings.pipeline.llm
        cost = CostTracker(run / "cost.json", config.pricing, warn_prompt_tokens=config.warn_prompt_tokens)
        context = StageContext(snapshot, run, {"script_audit": read_json(run / "script_audit/result.json")}, cost)
        with TemporaryDirectory(dir=root, prefix=".revision-") as temporary:
            draft = Path(temporary)
            edits = draft / "edits"
            edits.mkdir()
            public = edits / "media"
            shutil.copytree(latest / "edits/media" if (latest / "edits/media").is_dir()
                            else run / "render/media", public)
            replacement = _live_replacement(context, note, scene, edits)
            for entry in previous["versions"]:
                key = entry["path"]
                report = read_json(latest / key / "metadata.json")
                original = latest / key / "video.mp4"
                original_audit = next(item for item in audit["versions"]
                                      if item["language"] == entry["language"]
                                      and item["format"] == entry["format"])
                timeline = read_json(latest / "edits" / f"{key}.json" if previous["version"] > 1 else
                                     run / "final_audit" / original_audit["timeline"])
                bounds = apply_revision(timeline, scene, "replace_clip", new_label=label)
                target = timeline["scenes"][scene - 1]
                for index, (shot, item) in enumerate(zip(target["shots"], replacement, strict=False)):
                    kind = "photo" if str(item["path"]).endswith(".jpg") else "video"
                    filename = _prepare_asset(item, public, f"{key}-edit-{version}-{index}", kind,
                                              (shot["to"] - shot["from"]) / FPS,
                                              timeline["width"], timeline["height"])
                    shot.update(kind=kind, asset=filename)
                    if item["credit"] not in report["credits"]:
                        report["credits"].append(item["credit"])
                old = report.get("revisions", [])
                old.append({"scene": scene, "note": note, "range_frames": bounds,
                            "timestamp": datetime.now(UTC).isoformat()})
                updated = render_revision(original, public, edits, timeline, bounds, f"{key}.mp4")
                metadata = check(updated, timeline, round(report["qc"]["duration"]), report["alignment"])
                if metadata["status"] == "fail":
                    raise PipelineError(f"Доработка {key} не прошла QC: {metadata['errors']}")
                report.update(revisions=old, version=version, qc=metadata,
                              api_cost=cost.report().model_dump(mode="json"))
                report["final_audit"]["verdict"] = "needs_human"
                entry["verdict"] = "needs_human"
                package_entry(draft / key, updated, timeline, report, metadata)
                write_json(edits / f"{key}.json", timeline)
                updated.unlink()
                for name in ("script_audit.json", "fact_check.json"):
                    shutil.copyfile(latest / key / name, draft / key / name)
                write_json(draft / key / "final_audit.json", report["final_audit"])
            result = {**previous, "version": version, "directory": str(current),
                      "api_cost_usd": format(cost.report().total_usd, "f")}
            write_json(draft / "manifest.json", result)
            draft.rename(current)
        return result
