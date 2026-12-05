"""Render just an affected range, then splice it into a finished video."""

import shutil
from itertools import pairwise
from pathlib import Path

from .audio_stage import BED_GAIN, SPEECH_LEAD, render_mix
from .design_system import LAYOUT, design_tokens
from .files import PipelineError, write_json
from .media import ffmpeg
from .render import render_video
from .settings import project_root
from .timeline_builder import (
    FPS,
    _scene_shots,
    cuts_between,
    editorial_cut_points,
    item_frames,
    paced_cut_points,
)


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
        if scene_number != 1:
            raise PipelineError("Хук можно заменить только в первой сцене")
        if new_label:
            timeline["hook"] = new_label
            if timeline.get("footageLeads"):
                timeline["showOpeningTitle"] = True
        scene["shots"][0]["motion"] = -.8
        return 0, min(60, scene["to"])
    if new_label:
        scene["label"] = new_label
        if timeline.get("layout") == LAYOUT:
            accent = scene.get("accent")
            if accent and accent["kind"] in {"title", "key_message"}:
                accent["heading"] = new_label
            elif not accent:
                scene["accent"] = {"kind": "key_message", "heading": new_label, "value": "",
                                   "detail": "", "rows": [], "evidence": "", "inFrame": scene["from"],
                                   "outFrame": min(scene["to"], scene["from"] + FPS * 4)}
    if action == "replace_clip":
        scene["illustration"] = None
        for shot in scene["shots"]:
            shot.update(asset=None, kind="kinetic", motion=-.7, credit=None)
    elif action == "pace":
        words = [word for word in timeline["words"]
                 if scene["from"] <= round(word["start"] * FPS) < scene["to"]]
        if timeline.get("footageLeads"):
            previous = scene["shots"]
            points = editorial_cut_points(scene["from"], scene["to"], words, len(previous))
            windows = list(pairwise(points))
            if len(windows) == len(previous) and all(
                shot["asset"] and (shot["kind"] == "photo" or right - left <= shot["to"] - shot["from"])
                for shot, (left, right) in zip(previous, windows, strict=True)
            ):
                scene["shots"] = [{**shot, "from": left, "to": right}
                                  for shot, (left, right) in zip(previous, windows, strict=True)]
            return scene["from"], scene["to"]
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


def install_replacement(timeline: dict, number: int, items: list[dict], public: Path, name: str) -> None:
    scene = timeline["scenes"][number - 1]
    if not items:
        scene["mediaReason"] = "no_replacement"
        return
    points = [scene["from"], *(shot["to"] for shot in scene["shots"])]
    if timeline.get("footageLeads"):
        words = [word for word in timeline["words"]
                 if scene["from"] <= round(word["start"] * FPS) < scene["to"]]
        points = paced_cut_points(scene["from"], scene["to"], words, [item_frames(item) for item in items],
                                  round(2.6 * FPS))
    matte = (design_tokens(project_root())["color"]["documentary_dark"]
             if timeline.get("layout") == LAYOUT else None)
    scene["shots"], scene["mediaReason"] = _scene_shots(
        {"items": items, "kind": items[0]["kind"], "reason": "review_replacement"}, points,
        public, name, timeline["width"], timeline["height"], matte=matte,
    )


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
                 music: Path, *, speech_speed: float, tag: str) -> None:
    """Rebuild the mix with a quieter bed and replace just the audio stream."""
    mix = public / f"{tag}-mix.wav"
    gain = timeline.get("musicGain", BED_GAIN) / 2
    render_mix(vocal, music, mix, seconds=timeline["frames"] / FPS, speed=speech_speed, gain=gain,
               lead=timeline.get("voiceLead", SPEECH_LEAD), speech_length=timeline.get("speechLength"))
    ffmpeg("-loglevel", "error", "-i", str(original), "-i", str(mix), "-map", "0:v",
           "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", str(destination))
    timeline["audio"] = mix.name
    timeline["musicGain"] = gain
