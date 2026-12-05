"""Review the selected media against the actual bilingual script."""

import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .files import EditorialHold, PipelineError, json_digest, read_yaml, write_json
from .footage_stage import audited_script, replacement_footage
from .llm.client import Claude
from .llm.schemas import VisualReview
from .media import duration, ffmpeg
from .runner import Stage, StageContext, editorial_gate
from .settings import project_root
from .visual_review import score_issues, visual_review_issues


def _card(scenes: list[dict], file: Path) -> None:
    sheet = Image.new("RGB", (1280, ((len(scenes) + 3) // 4) * 187), "#0b203a")
    font = ImageFont.truetype("DejaVuSans.ttf", 16)
    draw = ImageDraw.Draw(sheet)
    for i, scene in enumerate(scenes):
        x, y = i % 4 * 320, i // 4 * 187
        available = []
        for j, item in enumerate(scene["items"]):
            media = Path(item["path"])
            try:
                if item.get("kind") == "video":
                    image = file.parent / f"{file.stem}-{scene['scene']}-{j}.jpg"
                    window = item.get("source_window")
                    seconds = sum(window) / 2 if window else max(0., duration(media) * .4)
                    ffmpeg("-loglevel", "error", "-ss", str(seconds), "-i", str(media),
                           "-frames:v", "1", "-vf", "scale=304:144:force_original_aspect_ratio=decrease",
                           str(image))
                    media = image
                width = 304 // len(scene["items"])
                with Image.open(media) as source:
                    fitted = ImageOps.contain(ImageOps.exif_transpose(source).convert("RGB"), (width, 144))
                    sheet.paste(fitted, (x + j * width + (width - fitted.width) // 2, y + 6))
            except (OSError, PipelineError):
                scene["reason"] = "preview_failed"
                continue
            available.append(item)
        scene["items"] = available
        if not available:
            scene["kind"] = "kinetic"
        draw.text((x + 8, y + 155), f"Scene {scene['scene']} · {scene['kind']} · {scene.get('reason', '')}",
                  font=font, fill="#65e1cc")
    sheet.save(file, quality=90)


def review_storyboard(context: StageContext, directory: Path) -> dict:
    scenes = [{**row, "items": list(row["items"])} for row in context.results["footage"]["scenes"]]
    rubric = read_yaml(project_root() / "config/editor_rubric.yaml")
    settings = context.snapshot.settings.pipeline.llm
    script = audited_script(context)
    history = []
    issues = []
    status = "fixture" if settings.provider == "mock" else "needs_human"
    for attempt in range(rubric["max_rewrites"] + 1):
        sheet = directory / f"storyboard-{attempt + 1}.jpg"
        _card(scenes, sheet)
        if settings.provider == "mock":
            break
        review = Claude(settings, context.cost).ask(
            "editor_review", "Independently check every numbered scene before rendering. Each image "
            "cell shows actual candidate files that will be used. Empty cells contain no footage. "
            "Compare what is visible to both scripts, the concrete action and the planned visual mode. "
            "A water image behind advice about keeping distance from a dog fails. Missing video or "
            "photo for a footage scene is weak. An intentionally planned diagram may pass. Return one "
            "scene decision each with observable evidence. Mark unjustified generic imagery as "
            "visual_mismatch and suggest a replacement. Flag distracting branding, dated technology, "
            "visible borders, weak composition or a poor vertical crop as visual_mismatch even when "
            "the subject fits. Prefer moving material in footage scenes and flag unjustified photo "
            "substitutions. For a shot presented as coverage of a dated event, verify both the "
            "visible detail and the source credit identifying the same event. Flag generic, "
            "archival or unverified substitutes as visual_mismatch. Judge the overall rubric "
            "only after all scenes.",
            {"rubric": rubric, "script": script.model_dump(mode="json"),
             "media": [{"scene": row["scene"], "kind": row["kind"], "reason": row.get("reason"),
                        "credits": [item["credit"] for item in row["items"]]} for row in scenes],
             "providers": context.results["footage"]["providers"]},
            VisualReview, images=[sheet],
        )
        history.append(review.model_dump(mode="json"))
        issues = visual_review_issues(review, len(scenes))
        issues.extend(f"Сцена {row['scene']}: отсутствует запланированный материал ({row.get('reason')})"
                      for row, scene in zip(scenes, script.versions[0].scenes, strict=True)
                      if scene.visual_mode == "footage" and not row["items"])
        issues.extend(score_issues(review.scores, rubric))
        if not issues:
            status = "pass"
            break
        changes = [item for item in review.scenes if item.outcome in {"visual_mismatch", "weak"}
                   and 1 <= item.scene <= len(scenes)
                   and script.versions[0].scenes[item.scene - 1].visual_mode == "footage"]
        if not changes:
            break
        changed = False
        for finding in changes:
            row = scenes[finding.scene - 1]
            if attempt < rubric["max_rewrites"]:
                work = directory / f"replacement-{attempt + 1}-{finding.scene}"
                work.mkdir(exist_ok=True)
                used = {f"{c['provider']}:{c['id']}" for s in scenes for item in s["items"]
                        if (c := item.get("credit"))}
                replacement = replacement_footage(context, {"scenes": []}, finding.scene,
                                                  finding.correction or finding.evidence, work, exclude=used)
                if replacement:
                    row.update(items=replacement, kind=replacement[0]["kind"], reason="review_replacement")
                    changed = True
                    continue
            row.update(items=[], kind="kinetic", reason="review_rejected")
        if not changed:
            _card(scenes, directory / "storyboard-rejected.jpg")
            break
    final_sheet = directory / "storyboard-rejected.jpg"
    shutil.copyfile(final_sheet if final_sheet.exists() else sheet, directory / "storyboard.jpg")
    result = {"status": status, "issues": issues, "history": history, "scenes": scenes}
    result["script_digest"] = json_digest(context.results["script_audit"]["script"])
    write_json(directory / "editor_report.json", result)
    return result


def require_storyboard_review(context: StageContext) -> None:
    if context.snapshot.settings.pipeline.llm.provider == "mock":
        return
    result = context.results["editor"]
    script = audited_script(context)
    if result.get("script_digest") != json_digest(context.results["script_audit"]["script"]):
        # A storyboard made for another script is stale, not merely weak: never voice it.
        raise EditorialHold("editor", "Раскадровка собрана для другой версии сценария.",
                            "Kadrlar rejasi ssenariyning boshqa versiyasi uchun tayyorlangan.")
    passed = False
    if result.get("status") == "pass" and result.get("history"):
        rubric = read_yaml(project_root() / "config/editor_rubric.yaml")
        review = VisualReview.model_validate(result["history"][-1])
        passed = not (visual_review_issues(review, len(script.versions[0].scenes))
                      or score_issues(review.scores, rubric))
    issues = " · ".join(result.get("issues", [])[:2])
    editorial_gate(context, "hold_on_storyboard", "editor", None if passed else EditorialHold(
        "editor", f"Раскадровка требует правки перед озвучкой. {issues}".strip(),
        "Ovoz yozishdan oldin kadrlar rejasini tahrirlash kerak.",
    ))


EDITOR_STAGE = Stage("editor", "Проверка раскадровки", "Kadrlar rejasini tekshirish", review_storyboard)
