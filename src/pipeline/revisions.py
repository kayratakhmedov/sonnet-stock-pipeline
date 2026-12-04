"""Render just an affected range, then splice it into a finished video."""

import shutil
from itertools import pairwise
from pathlib import Path

from .files import PipelineError, write_json
from .media import ffmpeg
from .render import render_video
from .timeline_builder import FPS, cuts_between


def apply_revision(timeline: dict, scene_number: int, action: str, *, new_label: str = "") -> tuple[int, int]:
    if not 1 <= scene_number <= len(timeline["scenes"]):
        raise PipelineError("Номер сцены выходит за пределы сценария")
    scene = timeline["scenes"][scene_number - 1]
    if action == "captions":
        scales = timeline.setdefault("captionOverrides", {})
        old = scales.get(str(scene_number), timeline["captionScale"])
        scales[str(scene_number)] = max(.75, old - .1)
        return scene["from"], scene["to"]
    if action == "hook":
        if new_label:
            timeline["hook"] = new_label
        scene["shots"][0]["motion"] = -.8
        return 0, min(60, scene["to"])
    if new_label:
        scene["label"] = new_label
    if action == "replace_clip":
        for shot in scene["shots"]:
            shot.update(asset=None, kind="kinetic", motion=-.7)
    elif action == "pace":
        words = [word for word in timeline["words"]
                 if scene["from"] <= round(word["start"] * FPS) < scene["to"]]
        points = cuts_between(scene["from"], scene["to"], words, [], False, fast=True)
        shots = []
        for index, (left, right) in enumerate(pairwise(points)):
            previous = scene["shots"][index] if index < len(scene["shots"]) else None
            media = previous if previous and right - left <= previous["to"] - previous["from"] else {}
            shots.append({"from": left, "to": right, "asset": media.get("asset"),
                          "kind": media.get("kind", "kinetic"),
                          "motion": -.65 if index % 2 else .8, "credit": media.get("credit")})
        scene["shots"] = shots
    else:
        raise PipelineError(f"Неизвестный тип доработки: {action}")
    return scene["from"], scene["to"]


def splice(
    source: Path, replacement: Path, output: Path, left: int, right: int, total: int,
) -> None:
    filters = []
    segments = []
    if left:
        filters.append(f"[0:v]trim=end_frame={left},setpts=PTS-STARTPTS[before]")
        segments.append("[before]")
    filters.append(f"[1:v]trim=end_frame={right - left},setpts=PTS-STARTPTS[new]")
    segments.append("[new]")
    if right < total:
        filters.append(f"[0:v]trim=start_frame={right},setpts=PTS-STARTPTS[after]")
        segments.append("[after]")
    filters.append("".join(segments) + f"concat=n={len(segments)}:v=1:a=0[out]")
    ffmpeg("-loglevel", "error", "-i", str(source), "-i", str(replacement),
           "-filter_complex_threads", "1", "-filter_complex", ";".join(filters), "-map", "[out]",
           "-map", "0:a", "-c:a", "copy", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "19", "-pix_fmt", "yuv420p", "-r", "30", "-fps_mode", "cfr",
           "-movflags", "+faststart", str(output), timeout=800)


def render_revision(
    original: Path, public: Path, directory: Path, timeline: dict,
    window: tuple[int, int], filename: str,
) -> Path:
    left, right = window
    if not 0 <= left < right <= timeline["frames"]:
        raise PipelineError("Некорректный диапазон кадров доработки")
    props = directory / f"{Path(filename).stem}-updated.json"
    patch = directory / f"{Path(filename).stem}-patch.mp4"
    output = directory / filename
    write_json(props, timeline)
    render_video(props, public, patch, frame_range=window)
    if window == (0, timeline["frames"]):
        shutil.move(patch, output)
    else:
        splice(original, patch, output, left, right, timeline["frames"])
        patch.unlink()
    return output


def reduce_music(original: Path, destination: Path, public: Path, timeline: dict, vocal: Path,
                 *, speech_speed: float) -> None:
    """Lower the bed by combining the premix with the time-aligned narration."""
    voice = vocal
    filters = (
        f"[1:a]atempo={speech_speed:.6f},adelay=340:all=1,apad[v];"
        "[0:a][v]amix=inputs=2:weights='0.55 0.45':duration=first:normalize=0,"
        "loudnorm=I=-14:TP=-1.5:LRA=9[a]"
    )
    mix = public / f"{timeline['lang']}-reduced-bed.wav"
    ffmpeg("-loglevel", "error", "-i", str(original), "-i", str(voice),
           "-filter_complex", filters, "-map", "[a]", "-t", str(timeline["frames"] / FPS),
           "-ar", "48000", "-ac", "2", str(mix))
    ffmpeg("-loglevel", "error", "-i", str(original), "-i", str(mix), "-map", "0:v",
           "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", str(destination))
    timeline["audio"] = mix.name
