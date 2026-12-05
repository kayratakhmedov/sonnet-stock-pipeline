"""Coverage and review checks shared by storyboard and final audit."""

from collections import defaultdict
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from .llm.schemas import CompositionReview, Criterion, VisualReview


def score_issues(scores: list[Criterion], rubric: dict) -> list[str]:
    if not scores or sorted(score.criterion for score in scores) != sorted(rubric["criteria"]):
        return ["Нужна одна оценка для каждого критерия"]
    issues = [f"{score.criterion} · {score.reason}" for score in scores
              if score.score < rubric["minimum_score"]]
    if not issues and sum(score.score for score in scores) / len(scores) < rubric["minimum_mean"]:
        issues.append("Средняя оценка ниже редакторского порога")
    return issues


DOCUMENTARY_PROVIDERS = {"youtube", "instagram", "telegram", "web"}


def media_coverage(timeline: dict) -> dict:
    frames = {"video": 0, "photo": 0, "graphics": 0}
    documentary = 0
    by_scene = []
    usage = defaultdict(set)
    for i, scene in enumerate(timeline["scenes"], 1):
        counts = dict.fromkeys(frames, 0)
        for shot in scene["shots"]:
            kind = shot["kind"] if shot.get("asset") and shot["kind"] in ("video", "photo") else "graphics"
            counts[kind] += shot["to"] - shot["from"]
            if kind != "graphics" and (credit := shot.get("credit")):
                usage[f"{credit['provider']}:{credit['id']}"].add(i)
                if credit.get("provider") in DOCUMENTARY_PROVIDERS:
                    documentary += shot["to"] - shot["from"]
        for kind, count in counts.items():
            frames[kind] += count
        by_scene.append({"scene": i, "planned": scene.get("visualMode", "footage"),
                         "reason": scene.get("mediaReason", "unknown"), "frames": counts})
    return {"frames": frames, "documentary_frames": documentary, "scenes": by_scene,
            "reused_sources": {key: sorted(values) for key, values in usage.items() if len(values) > 1}}


def documentary_issues(coverage: dict, footage: dict) -> list[str]:
    """Stock and type cards alone read as generic AI video: flag runs with little real coverage.

    A note for the human approver, not a repair target: no edit can create missing footage.
    """
    total = max(1, sum(coverage["frames"].values()))
    share = coverage.get("documentary_frames", 0) / total
    minimum = float(footage.get("minimum_documentary_fraction", .35))
    if share >= minimum:
        return []
    return [(f"Реальной хроники по теме {share:.0%} экранного времени (нужно от {minimum:.0%}): "
            "добавьте ссылки на видео в footage_urls или проверьте доступ к YouTube")]


def coverage_issues(coverage: dict, footage: dict) -> list[str]:
    frames = coverage["frames"]
    total = max(1, sum(frames.values()))
    issues = []
    if (frames["video"] + frames["photo"]) / total < footage.get("minimum_media_fraction", .65):
        issues.append("Недостаточно времени с видео или фото")
    if frames["video"] / total < footage.get("minimum_video_fraction", .50):
        issues.append("Недостаточно движущегося видео")
    uncovered = [s["scene"] for s in coverage["scenes"] if s["planned"] == "footage"
                 and not s["frames"]["video"] and not s["frames"]["photo"]]
    if uncovered:
        issues.append("Нет запланированного видеоряда в сценах " + ", ".join(map(str, uncovered)))
    if coverage["reused_sources"]:
        issues.append("Одни и те же материалы появляются в разных сценах")
    return issues


def visual_review_issues(review: VisualReview, count: int) -> list[str]:
    issues = []
    if sorted(item.scene for item in review.scenes) != list(range(1, count + 1)):
        issues.append("Визуальный аудит должен проверить каждую сцену один раз")
    issues.extend(f"Сцена {item.scene}: {item.correction or item.evidence}"
                  for item in review.scenes if item.outcome != "pass")
    return issues


def contact_sheets(directory: Path, stem: str, samples: list[dict]) -> list[Path]:
    paths = []
    for offset in range(0, len(samples), 4):
        group = samples[offset:offset + 4]
        sheet = Image.new("RGB", (720, 1104), "#172a43")
        draw = ImageDraw.Draw(sheet)
        for index, sample in enumerate(group):
            x, y = index % 2 * 360, index // 2 * 552
            with Image.open(sample["file"]) as source:
                frame = ImageOps.contain(source.convert("RGB"), (350, 522))
                sheet.paste(frame, (x + (360 - frame.width) // 2, y + (522 - frame.height) // 2))
            draw.text((x + 14, y + 525), f"{sample['frame']} · {sample['label']}", fill="white")
        output = directory / f"{stem}-review-{len(paths) + 1}.jpg"
        sheet.save(output, quality=90)
        paths.append(output)
    return paths


def frame_review_issues(review: CompositionReview, frames: list[int]) -> list[str]:
    if sorted(item.frame for item in review.frames) != sorted(frames):
        return ["Проверка монтажа должна охватывать каждый показанный кадр ровно один раз"]
    return [f"Кадр {item.frame} · {item.correction or item.observation}"
            for item in review.frames if item.outcome == "revise" or item.defects]
