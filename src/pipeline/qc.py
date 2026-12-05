"""Check encoded technical properties and optionally ask Claude to inspect key frames."""

import re
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from PIL import Image

from .files import read_json, write_json
from .footage_stage import audited_script
from .media import ffmpeg, probe
from .revisions import apply_revision, render_revision
from .runner import Stage, StageContext
from .visual_review import coverage_issues, media_coverage

LOUDNESS = re.compile(r"\bI:\s*(-?\d+(?:\.\d+)?)\s+LUFS")
TRUE_PEAK = re.compile(r"\bPeak:\s*(-?\d+(?:\.\d+)?)\s+dBFS")
BLACK = re.compile(r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)")


def evidence(file: Path, timeline: dict, directory: Path, tag: str) -> list[Path]:
    total = timeline["frames"] / 30
    points = []
    for number, scene in enumerate(timeline["scenes"], 1):
        used = set()
        for shot in scene["shots"]:
            key = shot.get("asset") or "graphics"
            if key not in used:
                used.add(key)
                points.append(((shot["from"] + shot["to"]) / 60, f"{number} · {shot['kind']}"))
    points.append(((total + timeline["endAt"] / 30) / 2, "CTA"))
    cell_width, cell_height = 226, 318
    panel = Image.new("RGB", (5 * cell_width, ((len(points) + 4) // 5) * cell_height), "#0b203a")
    from PIL import ImageDraw
    draw = ImageDraw.Draw(panel)
    for index, (seconds, label) in enumerate(points):
        frame = directory / f"{tag}-{index}.jpg"
        ffmpeg("-loglevel", "error", "-ss", f"{seconds:.3f}", "-i", str(file),
               "-frames:v", "1", "-vf", "scale=218:290:force_original_aspect_ratio=decrease",
               str(frame))
        with Image.open(frame) as image:
            x = index % 5 * cell_width
            y = index // 5 * cell_height
            panel.paste(image.convert("RGB"), (x + (cell_width - image.width) // 2, y))
            draw.text((x + 36, y + 295), f"{label} / {seconds:.2f}s", fill="white")
    result = directory / f"{tag}-contact.jpg"
    panel.save(result, quality=87)
    hooks = []
    for index, seconds in enumerate((.4, 1.25, 2.65)):
        path = directory / f"{tag}-opening-{index}.jpg"
        ffmpeg("-loglevel", "error", "-ss", str(seconds), "-i", str(file), "-frames:v", "1",
               "-vf", "scale=540:960:force_original_aspect_ratio=decrease", str(path))
        hooks.append(path)
    return [result, *hooks]


def check(file: Path, timeline: dict, target: int, alignment: str) -> dict:
    info = probe(file)
    video = next(stream for stream in info["streams"] if stream["codec_type"] == "video")
    total = float(info["format"]["duration"])
    warnings = []
    errors = []
    minimum, limit = timeline.get("durationRange", (max(30, target * .9), min(120.1, target * 1.1)))
    if not minimum - .035 <= total <= limit + .035:
        errors.append("duration")
    if (video["width"], video["height"]) != (timeline["width"], timeline["height"]):
        errors.append("dimensions")
    if Fraction(video["avg_frame_rate"]) != 30 or video["codec_name"] != "h264":
        errors.append("video_codec_or_fps")
    peak = None
    if not any(s["codec_type"] == "audio" for s in info["streams"]):
        errors.append("audio_missing")
        loudness = None
    else:
        log = ffmpeg("-nostats", "-i", str(file), "-vn", "-af", "ebur128=framelog=verbose:peak=true",
                     "-f", "null", "-").stderr
        values = LOUDNESS.findall(log)
        loudness = float(values[-1]) if values else None
        peaks = TRUE_PEAK.findall(log)
        peak = float(peaks[-1]) if peaks else None
        if peak is not None and peak >= 0:
            errors.append("audio_clipping")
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
    caption_limit = timeline.get("endAt", round(total * 30)) / 30
    if (not words or any(not 0 <= w["start"] <= w["end"] <= caption_limit + .001 for w in words)
        or any(left["start"] > right["start"] for left, right in pairwise(words))):
        errors.append("captions_timing")
    if "captionPages" in timeline and [word for page in timeline["captionPages"]
                                       for word in page["words"]] != words:
        errors.append("captions_missing_words")
    pause = round(caption_limit - words[-1]["end"], 3) if words else None
    if pause is not None and pause > 2:
        warnings.append("pause_before_end_card")
    if alignment == "estimated":
        warnings.append("captions_estimated")
    return {
        "status": "fail" if errors else "warn" if warnings else "pass", "errors": errors,
        "warnings": warnings, "duration": round(total, 3), "width": video["width"],
        "height": video["height"], "fps": str(Fraction(video["avg_frame_rate"])),
        "lufs": loudness, "true_peak_dbtp": peak, "pause_before_end_card_sec": pause,
        "black_segments": black, "ai_badge": bool(timeline.get("badge")),
        "alignment": alignment,
        "media_coverage": media_coverage(timeline),
        "shot_lengths": [round((s["to"] - s["from"]) / 30, 2)
                         for scene in timeline["scenes"] for s in scene["shots"]],
        "fallback_scenes": sum(all(s["kind"] == "kinetic" for s in scene["shots"])
                               for scene in timeline["scenes"]),
    }


def qc_stage(context: StageContext, directory: Path) -> dict:
    render = context.run_dir / "render"
    target = audited_script(context).duration_sec
    settings = context.snapshot.settings.pipeline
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
        checks[-1]["media_issues"] = coverage_issues(checks[-1]["media_coverage"], settings.footage)
        if checks[-1]["media_issues"] and checks[-1]["status"] == "pass":
            checks[-1]["status"] = "warn"
        timeline_file = directory / f"{stem}-qc.json"
        write_json(timeline_file, timeline)
        entries.append({**entry, "path": ("qc/" if file.parent == directory else "render/") + file.name,
                        "timeline": timeline_file.name, "sheet": samples[0].name,
                        "evidence": [sample.name for sample in samples],
                        "checks": checks, "patches": patches})
    data = {"versions": entries, "mode": "technical"}
    write_json(directory / "qc_report.json", data)
    return data


QC_STAGE = Stage("qc", "Технический контроль", "Texnik tekshiruv", qc_stage)
