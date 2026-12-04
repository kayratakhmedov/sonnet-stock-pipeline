"""Review a storyboard before footage is composited."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .files import read_yaml, write_json
from .footage_stage import audited_script
from .llm.client import Claude
from .llm.schemas import VisualReview
from .runner import Stage, StageContext
from .settings import project_root


def _card(context: StageContext, scenes: list[dict], file: Path) -> None:
    versions = audited_script(context).versions
    labels = [scene.on_screen_text for scene in versions[0].scenes]
    sheet = Image.new("RGB", (600, ((len(scenes) + 3) // 4) * 137), "#0b203a")
    font = ImageFont.truetype("DejaVuSans.ttf", 10)
    for i, scene in enumerate(scenes):
        x, y = i % 4 * 150, i // 4 * 137
        preview = context.run_dir / "footage" / f"scene-{i + 1}-contact.jpg"
        if scene["items"] and preview.exists():
            with Image.open(preview) as frame:
                candidate = scene["items"][0]["index"]
                frame = frame.crop((0, candidate * 126, frame.width, (candidate + 1) * 126))
                frame.thumbnail((147, 103))
                sheet.paste(frame, (x, y + 4))
        draw = ImageDraw.Draw(sheet)
        draw.text((x + 4, y + 97), f"{i + 1}. {scene['kind']}", font=font, fill="#65e1cc")
        draw.text((x + 4, y + 112), labels[i][:24], font=font, fill="white")
    sheet.save(file, quality=84)


def review_storyboard(context: StageContext, directory: Path) -> dict:
    scenes = [
        {**row, "items": list(row["items"])} for row in context.results["footage"]["scenes"]
    ]
    file = directory / "storyboard.jpg"
    rubric = read_yaml(project_root() / "config/editor_rubric.yaml")
    settings = context.snapshot.settings.pipeline.llm
    history = []
    status = "fixture"
    if settings.provider == "mock":
        _card(context, scenes, file)
    else:
        for _ in range(rubric["max_rewrites"] + 1):
            _card(context, scenes, file)
            review = Claude(settings, context.cost).ask(
                "editor_review", "Review the storyboard as a strict senior video editor. "
                "Score exactly the supplied criteria and identify specific scenes for replacement.",
                {"rubric": rubric, "scenes": [r["kind"] for r in scenes]}, VisualReview, images=[file],
            )
            history.append(review.model_dump(mode="json"))
            values = [s.score for s in review.scores]
            if (values and min(values) >= rubric["minimum_score"]
                and sum(values) / len(values) >= rubric["minimum_mean"]
                and {s.criterion for s in review.scores} == set(rubric["criteria"])):
                status = "pass"
                break
            status = "needs_human"
            if len(history) > rubric["max_rewrites"]:
                break
            changed = False
            for change in review.revisions:
                if change.action == "replace_clip" and 1 <= change.scene <= len(scenes):
                    scene = scenes[change.scene - 1]
                    if scene["items"]:
                        scene["items"].pop(0)
                        if not scene["items"]:
                            scene["kind"] = "kinetic"
                        changed = True
            if not changed:
                break
    write_json(directory / "editor_report.json", {"status": status, "history": history})
    return {"status": status, "scenes": scenes}


EDITOR_STAGE = Stage("editor", "Проверка раскадровки", "Kadrlar rejasini tekshirish", review_storyboard)
