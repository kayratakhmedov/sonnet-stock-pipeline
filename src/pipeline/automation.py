"""Batch queue, variant selection and targeted edits shared by the CLI and web."""

import fcntl
import logging
import re
import shutil
import time
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .brief_loader import Brief, load_brief
from .cost_tracker import CostTracker
from .design_system import LAYOUT
from .files import EditorialHold, PipelineError, file_sha256, read_json, write_json
from .footage_stage import audited_script, replacement_footage
from .packager import description_with_credits, media_credits, package_entry, package_status
from .production import pipeline_stages
from .qc import check
from .revisions import apply_revision, install_replacement, render_revision
from .run_store import RunStore
from .runner import StageContext, execute
from .settings import Settings
from .uz_language import display_uz
from .visual_review import coverage_issues

LOGGER = logging.getLogger(__name__)


def _rating(manifest: dict) -> tuple[int, float, int]:
    scores = []
    passed = 0
    for version in manifest["versions"]:
        report = read_json(Path(manifest["directory"]) / version["path"] / "metadata.json")
        audit = report["final_audit"]["history"]
        if audit:
            scores.extend(item["score"] for item in audit[-1]["scores"])
        passed += report["qc"]["status"] == "pass"
    return (int(package_status(manifest) == "done"), sum(scores) / len(scores) if scores else 0, passed)


def _variant_result(store: RunStore, run_id: str) -> dict:
    package = store.directory(run_id) / "package/result.json"
    if package.exists():
        manifest = read_json(package)
        return {"run_id": run_id, "rating": _rating(manifest), "manifest": manifest["directory"],
                "status": package_status(manifest)}
    return {"run_id": run_id, "rating": (0, 0, 0), "status": "incomplete"}


def make_variants(store: RunStore, settings: Settings, brief: Brief, *, lang=None, through=None) -> dict:
    rows = []
    for index in range(brief.variants):
        snapshot = store.create(brief, settings, lang=lang, variant=index + 1)
        try:
            execute(store, snapshot, pipeline_stages(through))
        except EditorialHold as exc:
            rows.append({"run_id": snapshot.run_id, "rating": (0, 0, 0),
                         "status": "review", "issue": str(exc)})
        else:
            rows.append(_variant_result(store, snapshot.run_id))
    return _record_selection(store, rows)


def _record_selection(store: RunStore, rows: list[dict]) -> dict:
    selected = max(rows, key=lambda row: (row["status"] != "review", row["rating"]))
    report = {"selected": selected["run_id"], "variants": rows,
              "reason": "Допуск по итоговому аудиту, оценка и технический контроль"}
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
            row = {"brief": path.name, "run_id": None, "status": "error", "api_cost_usd": None}
            try:
                brief = load_brief(path, agency=settings.style.agency)
                scope = f"{path.resolve()}\0{lang or ''}\0{settings.model_dump_json()}\0"
                key = sha256(scope.encode() + brief.model_dump_json().encode()).hexdigest()
                saved = state.setdefault(key, [])
                variants = []
                cost = Decimal(0)
                reused = True
                for i in range(brief.variants):
                    if i < len(saved):
                        snapshot = store.load(saved[i])
                    else:
                        snapshot = store.create(brief, settings, lang=lang, variant=i + 1)
                        saved.append(snapshot.run_id)
                        write_json(state_path, state)
                    row["run_id"] = snapshot.run_id
                    try:
                        result = execute(store, snapshot, pipeline_stages(through))
                    except EditorialHold as exc:
                        reused = False
                        cost += Decimal(read_json(store.directory(snapshot.run_id) / "cost.json")["total_usd"])
                        variants.append({"run_id": snapshot.run_id, "rating": (0, 0, 0),
                                         "status": "review", "issue": str(exc)})
                        continue
                    reused &= len(result.completed) == len(result.reused)
                    cost += result.cost.total_usd
                    variants.append(_variant_result(store, snapshot.run_id))
                selected = _record_selection(store, variants)["selected"] if len(variants) > 1 else saved[0]
                row.update(run_id=selected, status="reused" if reused else "done",
                           api_cost_usd=format(cost, "f"))
                if len(variants) > 1:
                    row["variants"] = saved
                chosen = next(v for v in variants if v["run_id"] == selected)
                if chosen["status"] == "review":
                    row.update(status="review", issue=chosen["issue"])
                elif chosen.get("manifest"):
                    row["output"] = chosen["manifest"]
                    if chosen["status"] == "draft":
                        row["status"] = "draft"
            except (PipelineError, ValueError, OSError) as exc:
                row["error"] = str(exc) if isinstance(exc, PipelineError) else type(exc).__name__
                LOGGER.error("%s: %s", path.name, row["error"])
            row["seconds"] = round(time.monotonic() - started, 2)
            rows.append(row)
        write_json(store.home / "batch-summary.json", {"jobs": rows})
    return rows


def revise(
    store: RunStore, run_id: str, scene: int, note: str, *, label: str = "", label_uz: str = "",
) -> dict:
    if not note.strip() or any(len(text.split()) > 5 for text in (label, label_uz)):
        raise PipelineError("Укажите комментарий и до пяти слов в новом экранном тексте")
    snapshot = store.load(run_id)
    if snapshot.brief.languages == ["uz"] and not label_uz:
        label_uz = label
    if re.search(r"[А-Яа-яЁёЎўҚқҒғҲҳ]", label_uz):
        raise PipelineError("Узбекский экранный текст нужно писать латиницей")
    if snapshot.settings.style.video_layouts.get("uz") == LAYOUT:
        label_uz = display_uz(label_uz)
    with store.lock(run_id) as run:
        manifest = read_json(run / "package/result.json")
        root = Path(manifest["directory"]).parent
        latest = max((p for p in root.iterdir() if p.is_dir() and p.name[1:].isdigit()
                      and p.name.startswith("v")), key=lambda p: int(p.name[1:]))
        previous = read_json(latest / "manifest.json")
        version = previous["version"] + 1
        current = root / f"v{version}"
        audit = read_json(run / "final_audit/result.json")
        config = snapshot.settings.pipeline.llm
        cost = CostTracker(run / "cost.json", config.pricing, warn_prompt_tokens=config.warn_prompt_tokens)
        context = StageContext(snapshot, run, {"script_audit": read_json(run / "script_audit/result.json")}, cost)
        script = audited_script(context)
        if not 1 <= scene <= len(script.versions[0].scenes):
            raise PipelineError("Номер сцены выходит за пределы сценария")
        music = read_json(run / "music/result.json")["credit"]
        with TemporaryDirectory(dir=root, prefix=".revision-") as temporary:
            draft = Path(temporary)
            edits = draft / "edits"
            edits.mkdir()
            public = edits / "media"
            media = next(path for path in (latest / "edits/media", run / "final_audit/media",
                                           run / "render/media") if path.is_dir())
            shutil.copytree(media, public)
            replacement = None
            for entry in previous["versions"]:
                key = entry["path"]
                report = read_json(latest / key / "metadata.json")
                original = latest / key / "video.mp4"
                original_audit = next(item for item in audit["versions"]
                                      if item["language"] == entry["language"]
                                      and item["format"] == entry["format"])
                timeline = read_json(latest / "edits" / f"{key}.json" if previous["version"] > 1 else
                                     run / "final_audit" / original_audit["timeline"])
                if replacement is None:
                    replacement = replacement_footage(context, timeline, scene, note, edits)
                text = label_uz if entry["language"] == "uz" else label
                original_shots = [shot.copy() for shot in timeline["scenes"][scene - 1]["shots"]]
                if timeline.get("layout") == LAYOUT and not replacement and not (label or label_uz):
                    raise PipelineError("Подходящих кадров для доработки нет. Укажите новый экранный текст.")
                bounds = apply_revision(timeline, scene, "replace_clip", new_label=text)
                if timeline.get("layout") == LAYOUT and not replacement:
                    timeline["scenes"][scene - 1]["shots"] = original_shots
                else:
                    install_replacement(timeline, scene, replacement, public, f"{key}-edit-{version}")
                credits = media_credits(timeline, music)
                body = report["description"].split(f"\n\n{timeline['badge']}\n", 1)[0]
                description = description_with_credits(body, timeline["badge"], credits)
                report.update(credits=credits, description=description)
                for platform in report["platforms"].values():
                    platform["description"] = description
                old = report.get("revisions", [])
                old.append({"scene": scene, "note": note, "range_frames": bounds,
                            "timestamp": datetime.now(UTC).isoformat()})
                updated = render_revision(original, public, edits, timeline, bounds, f"{key}.mp4")
                metadata = check(updated, timeline, round(report["qc"]["duration"]), report["alignment"])
                if metadata["status"] == "fail":
                    raise PipelineError(f"Доработка {key} не прошла QC: {metadata['errors']}")
                metadata["media_issues"] = coverage_issues(metadata["media_coverage"], snapshot.settings.pipeline.footage)
                if metadata["media_issues"] and metadata["status"] == "pass":
                    metadata["status"] = "warn"
                report.update(revisions=old, version=version, qc=metadata,
                              api_cost=cost.report().model_dump(mode="json"))
                report["final_audit"].update(mode="manual_edit", verdict="needs_human", history=[],
                                             changes=[], review_evidence=[], video_sha256=file_sha256(updated),
                                             media_coverage=metadata["media_coverage"],
                                             issues=["Эта версия изменена после итогового редакторского аудита",
                                                     *metadata["media_issues"]])
                entry["verdict"] = "needs_human"
                package_entry(draft / key, updated, timeline, report, metadata)
                write_json(edits / f"{key}.json", timeline)
                updated.unlink()
                for name in ("script_audit.json", "fact_check.json"):
                    shutil.copyfile(latest / key / name, draft / key / name)
                write_json(draft / key / "final_audit.json", report["final_audit"])
            result = {**previous, "version": version, "directory": str(current),
                      "api_cost_usd": format(cost.report().total_usd, "f")}
            result["status"] = package_status(result)
            write_json(draft / "manifest.json", result)
            draft.rename(current)
        return result
