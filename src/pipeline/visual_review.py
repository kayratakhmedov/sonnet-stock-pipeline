"""Coverage and review checks shared by storyboard and final audit."""

from collections import defaultdict

from .llm.schemas import Criterion, VisualReview


def score_issues(scores: list[Criterion], rubric: dict) -> list[str]:
    if not scores or sorted(score.criterion for score in scores) != sorted(rubric["criteria"]):
        return ["Нужна одна оценка для каждого критерия"]
    issues = [f"{score.criterion} · {score.reason}" for score in scores
              if score.score < rubric["minimum_score"]]
    if not issues and sum(score.score for score in scores) / len(scores) < rubric["minimum_mean"]:
        issues.append("Средняя оценка ниже редакторского порога")
    return issues


def media_coverage(timeline: dict) -> dict:
    frames = {"video": 0, "photo": 0, "graphics": 0}
    by_scene = []
    usage = defaultdict(set)
    for i, scene in enumerate(timeline["scenes"], 1):
        counts = dict.fromkeys(frames, 0)
        for shot in scene["shots"]:
            kind = shot["kind"] if shot.get("asset") and shot["kind"] in ("video", "photo") else "graphics"
            counts[kind] += shot["to"] - shot["from"]
            if kind != "graphics" and (credit := shot.get("credit")):
                usage[f"{credit['provider']}:{credit['id']}"].add(i)
        for kind, count in counts.items():
            frames[kind] += count
        by_scene.append({"scene": i, "planned": scene.get("visualMode", "footage"),
                         "reason": scene.get("mediaReason", "unknown"), "frames": counts})
    return {"frames": frames, "scenes": by_scene,
            "reused_sources": {key: sorted(values) for key, values in usage.items() if len(values) > 1}}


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
