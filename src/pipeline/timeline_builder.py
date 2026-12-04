"""Create Remotion timelines with phrase and beat cuts for each language."""

import shutil
from functools import cache
from itertools import pairwise
from pathlib import Path
from urllib.parse import urlsplit

from .beat_detect import beats
from .captions import caption_pages
from .clip_trimmer import best_segment
from .color_match import COLOR_TAGS, GRADE
from .files import PipelineError
from .footage_stage import audited_script
from .media import duration, ffmpeg, probe
from .runner import StageContext
from .smart_crop import filters

FPS = 30
FORMATS = {"9x16": (1080, 1920), "16x9": (1920, 1080), "1x1": (1080, 1080)}


def cuts_between(start: int, end: int, words: list[dict], grid: list[float], long: bool, *, fast: bool = False) -> list[int]:
    boundaries = {round(word[key] * FPS) for word in words for key in ("start", "end")}
    for beat in grid:
        if not any(word["start"] < beat < word["end"] for word in words):
            boundaries.add(round(beat * FPS))
    cuts = [start]
    limits = (60, 105) if long else (45, 75)
    rhythm = (62, 51, 70, 57, 65) if not long else (82, 70, 94, 73)
    if fast:
        limits, rhythm = (36, 62), (47, 54, 40, 55)
    minimum, maximum = limits
    allowed = sorted(point for point in boundaries if start < point < end)

    @cache
    def fit(previous: int, index: int) -> tuple[int, ...] | None:
        if end - previous <= maximum:
            return (end,) if end - previous >= minimum else None
        target = previous + rhythm[index]
        candidates = [point for point in allowed if previous + minimum <= point <= previous + maximum]
        for point in sorted(candidates, key=lambda point: (abs(target - point), point)):
            tail = fit(point, (index + 1) % len(rhythm))
            if tail is not None:
                return point, *tail
        return None

    if ideal := fit(start, 0):
        return [start, *ideal]
    while end - cuts[-1] > limits[1]:
        previous = cuts[-1]
        target = previous + rhythm[(len(cuts) - 1) % len(rhythm)]
        candidates = [point for point in boundaries
                      if previous + limits[0] <= point <= min(previous + limits[1], end - 30)]
        if not candidates:
            candidates = [point for point in boundaries if previous + 18 <= point < end - 18]
        if not candidates:
            break
        cuts.append(min(candidates, key=lambda point: (abs(target - point), point)))
    return [*cuts, end]


def _prepare_asset(item: dict, public: Path, name: str, kind: str, seconds: float,
                   width: int, height: int) -> str:
    source = Path(item["path"])
    if kind == "photo":
        target = public / f"{name}.jpg"
        if not target.exists():
            ffmpeg("-loglevel", "error", "-i", str(source), "-frames:v", "1",
                   "-vf", filters(width, height, item.get("focus_x", .5)), str(target))
        return target.name
    target = public / f"{name}.mp4"
    if not target.exists():
        stream = next((item for item in probe(source)["streams"] if item["codec_type"] == "video"), None)
        if not stream or stream["width"] < width or stream["height"] < height:
            raise PipelineError("У видеоклипа недостаточное разрешение после кадрирования")
        source_length = duration(source)
        start, focus = best_segment(source, source_length, seconds, item.get("focus_x", .5))
        ffmpeg(
            "-loglevel", "error", "-ss", str(start), "-i", str(source), "-an",
            "-vf", f"{filters(width, height, focus)},{GRADE},fps=30,tpad=stop_mode=clone:stop_duration=1",
            "-t", str(seconds + .05), "-c:v", "libx264", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", *COLOR_TAGS, str(target),
        )
    return target.name


def build_timeline(context: StageContext, public: Path, voice: dict, aspect: str) -> dict:
    snapshot = context.snapshot
    script = audited_script(context)
    lang = voice["language"]
    version = next(version for version in script.versions if version.language == lang)
    width, height = FORMATS[aspect]
    frames = round(voice["duration"] * FPS)
    end = frames - round(voice["end_card"] * FPS)
    style = snapshot.settings.style
    selected = context.results["script_audit"]["audit"]["selected"].get(lang, 0)
    original = context.run_dir / "music" / "original-bed.wav"
    beat_source = original if original.is_file() else context.results["music"].get("music_file")
    grid = (beats(Path(beat_source), voice["duration"], context.results["music"]["bpm"],
                  original=original.is_file()) if beat_source else [])
    scenes = []
    words = []
    for index, (scene, timed, footage) in enumerate(zip(
        version.scenes, voice["scenes"], context.results["editor"]["scenes"], strict=True,
    )):
        start = 0 if not index else round(timed["start"] * FPS)
        next_end = end if index == len(version.scenes) - 1 else round(voice["scenes"][index + 1]["start"] * FPS)
        if next_end <= start:
            raise PipelineError("Тайминг сцен озвучки выходит за пределы ролика")
        scene_words = [{**word, "scene": index + 1} for word in timed["words"]]
        if any(word["end"] > end / FPS + .001 for word in scene_words):
            raise PipelineError("Последняя фраза озвучки пересекает финальную карточку")
        words.extend(scene_words)
        points = ([start, next_end] if footage["kind"] == "photo" and footage["items"]
                  else cuts_between(start, next_end, scene_words, grid, voice["duration"] > 60))
        shots = []
        for j, (left, right) in enumerate(pairwise(points)):
            row = footage["items"][j] if j < len(footage["items"]) else None
            kind = footage["kind"] if row else "kinetic"
            asset = None
            if row:
                try:
                    asset = _prepare_asset(row, public, f"{lang}-{aspect}-{index + 1}-{j + 1}",
                                           kind, (right - left) / FPS, width, height)
                except PipelineError:
                    kind = "kinetic"
            shots.append({"from": left, "to": right, "asset": asset, "kind": kind,
                          "motion": (1, -.6, .2, 0)[(index + j) % 4],
                          "credit": row["credit"] if row and asset else None})
        scenes.append({"from": start, "to": next_end, "label": scene.on_screen_text,
                       "chapter": scene.chapter, "intent": scene.visual_intent, "shots": shots})
    audio = f"{lang}-mix.wav"
    target = public / audio
    if not target.exists():
        shutil.copyfile(context.run_dir / "music" / voice["path"], target)
    source = context.results["brief"].get("source_url")
    return {
        "width": width, "height": height, "frames": frames, "lang": lang, "audio": audio,
        "hook": version.hook_options[selected], "title": version.title,
        "agency": snapshot.brief.agency, "cta": version.cta, "badge": style.ai_badge[lang],
        "source": urlsplit(source).hostname if source else "", "endAt": end,
        "scenes": scenes, "words": words, "colors": style.brand["colors"],
        "captionPages": caption_pages(words, end / FPS),
        "font": style.brand["font"], "captionScale": 1, "showSteps": voice["duration"] > 60,
        "chapterCount": max((scene.chapter or 0 for scene in version.scenes), default=0),
    }
