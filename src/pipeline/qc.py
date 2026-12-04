"""Check encoded technical properties and optionally ask Claude to inspect key frames."""

import re
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from PIL import Image

from .files import read_json, write_json
from .footage_stage import audited_script
from .llm.client import Claude
from .llm.schemas import VisualReview
from .media import ffmpeg, probe
from .revisions import apply_revision, render_revision
from .runner import Stage, StageContext

LOUDNESS = re.compile(r"\bI:\s*(-?\d+(?:\.\d+)?)\s+LUFS")
BLACK = re.compile(r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)")


def evidence(file: Path, timeline: dict, directory: Path, tag: str) -> list[Path]:
    total = timeline["frames"] / 30
    mids = [(scene["from"] + scene["to"]) / 60 for scene in timeline["scenes"]]
    picks = [mids[round(i * (len(mids) - 1) / 4)] for i in range(5)] if mids else []
    points = sorted({.40, 1.25, 2.25, *picks[:4], total - 1.2})
    panel = Image.new("RGB", (1080, 590), "#0b203a")
    from PIL import ImageDraw
    draw = ImageDraw.Draw(panel)
    for index, seconds in enumerate(points[:8]):
        frame = directory / f"{tag}-{index}.jpg"
        ffmpeg("-loglevel", "error", "-ss", f"{seconds:.3f}", "-i", str(file),
               "-frames:v", "1", "-vf", "scale=256:270:force_original_aspect_ratio=decrease",
               str(frame))
        with Image.open(frame) as image:
            x = index % 4 * 270
            y = index // 4 * 295
            panel.paste(image.convert("RGB"), (x + (270 - image.width) // 2, y))
            draw.text((x + 92, y + 271), f"{seconds:.2f} s", fill="white")
    result = directory / f"{tag}-contact.jpg"
    panel.save(result, quality=87)
    return [result]


def check(file: Path, timeline: dict, target: int, alignment: str) -> dict:
    info = probe(file)
    video = next(stream for stream in info["streams"] if stream["codec_type"] == "video")
    total = float(info["format"]["duration"])
    warnings = []
    errors = []
    if not (30 <= total <= 120.1) or abs(total - target) > target * .10:
        errors.append("duration")
    if (video["width"], video["height"]) != (timeline["width"], timeline["height"]):
        errors.append("dimensions")
    if Fraction(video["avg_frame_rate"]) != 30 or video["codec_name"] != "h264":
        errors.append("video_codec_or_fps")
    if not any(s["codec_type"] == "audio" for s in info["streams"]):
        errors.append("audio_missing")
        loudness = None
    else:
        log = ffmpeg("-nostats", "-i", str(file), "-vn", "-af", "ebur128=framelog=verbose",
                     "-f", "null", "-").stderr
        values = LOUDNESS.findall(log)
        loudness = float(values[-1]) if values else None
        if loudness is None or abs(loudness + 14) > 1.35:
            warnings.append("loudness")
    black_log = ffmpeg("-nostats", "-i", str(file), "-an", "-vf",
                       "blackdetect=d=0.5:pix_th=0.055", "-f", "null", "-").stderr
    black = [[float(value) for value in match] for match in BLACK.findall(black_log)]
    if black:
        errors.append("black_frames")
    if not timeline.get("badge"):
        errors.append("ai_badge_missing")
    words = timeline["words"]
    if (not words or any(not 0 <= w["start"] <= w["end"] <= total + .05 for w in words)
        or any(left["start"] > right["start"] for left, right in pairwise(words))):
        errors.append("captions_timing")
    if alignment == "estimated":
        warnings.append("captions_estimated")
    return {
        "status": "fail" if errors else "warn" if warnings else "pass", "errors": errors,
        "warnings": warnings, "duration": round(total, 3), "width": video["width"],
        "height": video["height"], "fps": str(Fraction(video["avg_frame_rate"])),
        "lufs": loudness, "black_segments": black, "ai_badge": bool(timeline.get("badge")),
        "alignment": alignment,
        "shot_lengths": [round((s["to"] - s["from"]) / 30, 2)
                         for scene in timeline["scenes"] for s in scene["shots"]],
        "fallback_scenes": sum(all(s["kind"] == "kinetic" for s in scene["shots"])
                               for scene in timeline["scenes"]),
    }


def qc_stage(context: StageContext, directory: Path) -> dict:
    render = context.run_dir / "render"
    target = audited_script(context).duration_sec
    settings = context.snapshot.settings.pipeline.llm
    voices = {voice["language"]: voice for voice in context.results["music"]["versions"]}
    entries = []
    for entry in context.results["render"]["versions"]:
        filename = entry["file"]
        stem = Path(filename).stem
        file = render / filename
        timeline = read_json(render / entry["timeline"])
        alignment = voices[entry["language"]]["alignment"]
        checks = [check(file, timeline, target, alignment)]
        patches = []
        if checks[-1]["black_segments"]:
            point = int(checks[-1]["black_segments"][0][0] * 30)
            scene = next((i + 1 for i, row in enumerate(timeline["scenes"])
                          if row["from"] <= point < row["to"]), None)
            if scene:
                bounds = apply_revision(timeline, scene, "replace_clip")
                file = render_revision(file, render / "media", directory, timeline, bounds, filename)
                checks.append(check(file, timeline, target, alignment))
                patches.append({"scene": scene, "action": "replace_clip"})
        samples = evidence(file, timeline, directory, stem)
        visual = None
        if settings.provider != "mock":
            visual = Claude(settings, context.cost).ask(
                "qc", "Check readability, cropping, context and presence of AI marking in the frames. "
                "Flag affected scenes with concrete fixes.", {"metrics": checks[-1]}, VisualReview,
                images=samples,
            ).model_dump(mode="json")
            if any(score["score"] < 7 for score in visual["scores"]) and checks[-1]["status"] == "pass":
                checks[-1]["warnings"].append("visual_review")
                checks[-1]["status"] = "warn"
        timeline_file = directory / f"{stem}-qc.json"
        write_json(timeline_file, timeline)
        entries.append({**entry, "path": ("qc/" if file.parent == directory else "render/") + file.name,
                        "timeline": timeline_file.name, "sheet": samples[0].name,
                        "checks": checks, "visual": visual, "patches": patches})
    data = {"versions": entries, "mode": "technical" if settings.provider == "mock" else "claude"}
    write_json(directory / "qc_report.json", data)
    return data


QC_STAGE = Stage("qc", "Технический контроль", "Texnik tekshiruv", qc_stage)
