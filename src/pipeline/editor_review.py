"""Review the selected media against the actual bilingual script."""

import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .files import PipelineError, read_yaml, write_json
from .footage_stage import audited_script, replacement_footage
from .llm.client import Claude
from .llm.schemas import VisualReview
from .media import duration, ffmpeg
from .runner import Stage, StageContext
from .settings import project_root
from .visual_review import visual_review_issues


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
                    ffmpeg("-loglevel", "error", "-ss", str(max(0., duration(media) * .4)), "-i", str(media),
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
            "substitutions. Judge the overall rubric only after all scenes.",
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
        scores = [item.score for item in review.scores]
        if (not issues and len(scores) == len(rubric["criteria"])
            and {item.criterion for item in review.scores} == set(rubric["criteria"])
            and min(scores) >= rubric["minimum_score"] and sum(scores) / len(scores) >= rubric["minimum_mean"]):
            status = "pass"
            break
        changes = [item for item in review.scenes if item.outcome == "visual_mismatch"
                   and 1 <= item.scene <= len(scenes)]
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
    write_json(directory / "editor_report.json", result)
    return result


EDITOR_STAGE = Stage("editor", "Проверка раскадровки", "Kadrlar rejasini tekshirish", review_storyboard)
