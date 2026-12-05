"""Create Remotion timelines with phrase and beat cuts for each language."""

import shutil
from functools import cache
from itertools import pairwise
from pathlib import Path
from urllib.parse import urlsplit

from PIL import ImageFont

from .agency_registry import agency_identity
from .beat_detect import beats
from .captions import caption_pages
from .clip_trimmer import best_segment
from .color_match import COLOR_TAGS, GRADE
from .design_system import FONT_FILES, LAYOUT, design_revision, design_tokens
from .files import PipelineError
from .footage_stage import audited_script
from .media import duration, ffmpeg, probe
from .runner import StageContext
from .settings import project_root
from .smart_crop import filters

FPS = 30
FORMATS = {"9x16": (1080, 1920), "16x9": (1920, 1080), "1x1": (1080, 1080)}


def editorial_captions(words: list[dict], end: float, root: Path) -> list[dict]:
    video = design_tokens(root)["video"]
    bounds = video["safe_zone_reference_px"]
    width = bounds["right"] - bounds["left"] - 28
    font = ImageFont.truetype(str(root / "design/assets/fonts" / FONT_FILES["Inter"]),
                              video["font_px_ranges"]["caption"][1])
    font.set_variation_by_name("SemiBold")

    def fits(page: list[dict]) -> bool:
        tokens = [word["text"] for word in page]
        return any(font.getlength(" ".join(tokens[:cut])) <= width
                   and font.getlength(" ".join(tokens[cut:])) <= width
                   for cut in range(1, len(tokens) + 1))

    if any(font.getlength(word["text"]) > width * video["max_caption_lines"] for word in words):
        raise PipelineError("Длинное слово не помещается в две строки субтитров")
    return caption_pages(words, end, fits=fits)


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


def editorial_cut_points(start: int, end: int, words: list[dict], source_count: int) -> list[int]:
    if source_count < 2:
        return [start, end]
    midpoint = (start + end) / 2
    minimum = max(24, round((end - start) * .23))
    candidates = []
    for previous, word in pairwise(words):
        frame = round(word["start"] * FPS)
        if start + minimum <= frame <= end - minimum:
            phrase = previous["text"].endswith((".", "?", "!", "…", ",", ":", ";"))
            audible_pause = word["start"] - previous["end"] >= .18
            candidates.append((not (phrase or audible_pause), abs(frame - midpoint), frame))
    return [start, min(candidates)[2], end] if candidates else [start, end]


def _prepare_asset(item: dict, public: Path, name: str, kind: str, seconds: float,
                   width: int, height: int, *, matte: str | None = None) -> str:
    source = Path(item["path"])
    target = public / f"{name}{'.jpg' if kind == 'photo' else '.mp4'}"
    if target.exists():
        return target.name
    stream = next((row for row in probe(source)["streams"] if row["codec_type"] == "video"), None)
    window = item.get("source_window")
    minimum = 600 if kind == "photo" else 720 if window else 1080
    if not stream or min(stream["width"], stream["height"]) < minimum:
        raise PipelineError("У исходного кадра недостаточное разрешение")
    focus = item.get("focus_x", .5)
    start = 0.
    if kind == "video":
        source_length = _asset_duration(source)
        available = window[1] - window[0] if window else source_length
        if seconds > available + .04:
            raise PipelineError("Видеофрагмент короче запланированного кадра")
        if window:
            start = window[0]
        else:
            start, focus = best_segment(source, source_length, seconds, item.get("focus_x", .5))
            start = min(start, max(0., source_length - seconds - .03))
    crop_retention = min((stream["width"] / stream["height"]) / (width / height),
                         (width / height) / (stream["width"] / stream["height"]))
    framing = filters(width, height, focus)
    if matte and crop_retention < .72:
        if window and height > width and stream["width"] > stream["height"] and not item.get("preserve_wide"):
            framing = filters(width, min(height, (width * 5 // 8) * 2), focus)
        else:
            framing = f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2"
        framing += f",pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x{matte.lstrip('#')}"
    elif matte is None and (crop_retention < .72 or stream["width"] < width or stream["height"] < height):
        # Fit the original image over a soft extension when filling the frame would discard
        # most of the subject or require enlarging a narrow, low-resolution crop.
        framing = (
            f"split[full][foreground];[full]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=22:2,eq=brightness=-0.12[background];"
            f"[foreground]scale={width}:{height}:force_original_aspect_ratio=decrease:"
            "force_divisible_by=2[content];[background][content]overlay=(W-w)/2:(H-h)/2"
        )
    if kind == "photo":
        ffmpeg("-loglevel", "error", "-i", str(source), "-frames:v", "1", "-vf", framing, str(target))
        return target.name
    ffmpeg(
        "-loglevel", "error", "-ss", str(start), "-i", str(source), "-an",
        "-vf", f"{framing},{GRADE},fps=30,tpad=stop_mode=clone:stop_duration=0.15",
        "-t", str(seconds + .034), "-c:v", "libx264", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", *COLOR_TAGS, str(target),
    )
    return target.name


@cache
def _asset_duration(path: Path) -> float:
    return duration(path)


def _scene_shots(footage: dict, points: list[int], public: Path, prefix: str,
                 width: int, height: int, *, matte: str | None = None) -> tuple[list[dict], str]:
    items = footage["items"]
    reason = footage.get("reason", "unknown")
    if items and len(points) - 1 > len(items):
        segments = len(items)
        start, end = points[0], points[-1]
        points = [start, *sorted({min(points[1:-1], key=lambda p: abs(p - (start + (end - start) * i / segments)))
                                  for i in range(1, segments)}), end]
    shots = []
    for i, (left, right) in enumerate(pairwise(points)):
        shot = {"from": left, "to": right, "asset": None, "kind": "kinetic",
                "motion": (1, -.6, .2, 0)[i % 4], "credit": None}
        if i < len(items):
            item = items[i]
            name = f"{prefix}-{i + 1}"
            kind = item.get("kind", footage["kind"])
            try:
                actual_end = right
                window = item.get("source_window")
                if kind == "video":
                    source_length = window[1] - window[0] if window else _asset_duration(Path(item["path"]))
                    actual_end = min(right, left + max(1, int(source_length * FPS) - (0 if window else 2)))
                if matte:
                    asset = _prepare_asset(item, public, name, kind, (actual_end - left) / FPS,
                                           width, height, matte=matte)
                else:
                    asset = _prepare_asset(item, public, name, kind, (actual_end - left) / FPS, width, height)
                credit = dict(item["credit"])
                if window:
                    credit["source_end_sec"] = round(window[0] + (actual_end - left) / FPS, 3)
                shot.update(kind=kind, asset=asset, credit=credit)
                if actual_end < right:
                    shots.append({**shot, "to": actual_end})
                    shot = {**shot, "from": actual_end, "kind": "kinetic", "asset": None, "credit": None}
                    reason = "video_ends_before_scene"
            except PipelineError:
                shot.update(kind="kinetic", asset=None, credit=None)
                reason = "preparation_failed"
        shots.append(shot)
    return shots, reason


def build_timeline(context: StageContext, public: Path, voice: dict, aspect: str) -> dict:
    snapshot = context.snapshot
    script = audited_script(context)
    lang = voice["language"]
    version = next(version for version in script.versions if version.language == lang)
    width, height = FORMATS[aspect]
    frames = round(voice["duration"] * FPS)
    end = frames - round(voice["end_card"] * FPS)
    style = snapshot.settings.style
    layout = style.video_layouts.get(lang, "classic")
    editorial_edit = layout == LAYOUT and snapshot.settings.pipeline.editing is not None
    root = project_root()
    tokens = design_tokens(root) if layout == LAYOUT else None
    if tokens and style.design_revision and style.design_revision != design_revision(root):
        raise PipelineError("Токены или шрифты изменились. Для нового оформления создайте запуск.")
    audit = context.results["script_audit"]["audit"]
    selected = audit["selected"].get(lang, 0)
    use_illustrations = audit["status"] == "pass" or audit.get("mode") == "fixture"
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
        if editorial_edit:
            points = editorial_cut_points(start, next_end, scene_words, len(footage["items"]))
        elif footage["kind"] == "photo" and footage["items"]:
            points = [start, next_end]
        else:
            points = cuts_between(start, next_end, scene_words, grid, voice["duration"] > 60)
        shots, reason = _scene_shots(footage, points, public, f"{lang}-{aspect}-{index + 1}",
                                    width, height, matte=tokens["color"]["documentary_dark"] if tokens else None)
        scenes.append({"from": start, "to": next_end, "label": scene.on_screen_text,
                       "chapter": scene.chapter, "intent": scene.visual_intent, "shots": shots,
                       "illustration": scene.illustration if use_illustrations
                       and reason not in {"review_rejected", "demo_script_changed"} else None,
                       "visualMode": scene.visual_mode, "mediaReason": reason,
                       "eventFootage": footage.get("event_footage", False)})
        if tokens:
            scene_data = scenes[-1]
            scene_data.update(sceneId=f"scene-{index + 1}", speechStart=timed["start"], speechEnd=timed["end"],
                              rationale=scene.takeaway)
            if scene.accent:
                row_frames = []
                for row in scene.accent.rows:
                    first = row.split()[0].strip(".,:«»").casefold()
                    spoken = next((word["start"] for word in scene_words
                                   if word["text"].strip(".,:«»").casefold() == first), start / FPS)
                    row_frames.append(max(0, round(spoken * FPS) - start))
                scene_data["accent"] = {
                    **scene.accent.model_dump(mode="json"),
                    "source": context.results["brief"].get("source_url"),
                    "inFrame": start,
                    "outFrame": min(next_end, start + 120) if scene.visual_mode == "footage" else next_end,
                    "rowFrames": sorted(row_frames),
                }
    audio = f"{lang}-mix.wav"
    target = public / audio
    if not target.exists():
        shutil.copyfile(context.run_dir / "music" / voice["path"], target)
    source = context.results["brief"].get("source_url")
    result = {
        "width": width, "height": height, "frames": frames, "lang": lang, "audio": audio,
        "hook": version.hook_options[selected], "title": version.title,
        "agency": snapshot.brief.agency, "cta": version.cta, "badge": style.ai_badge[lang],
        "source": urlsplit(source).hostname if source else "", "endAt": end,
        "scenes": scenes, "words": words, "layout": layout,
        "colors": {**style.brand["colors"], **(style.editorial_colors if layout == "editorial" else {})},
        "captionPages": editorial_captions(words, end / FPS, root) if tokens else caption_pages(words, end / FPS),
        "font": style.brand["font"], "captionScale": 1, "showSteps": voice["duration"] > 60,
        "chapterCount": max((scene.chapter or 0 for scene in version.scenes), default=0),
    }
    if tokens:
        for font in FONT_FILES.values():
            target_font = public / font
            if not target_font.exists():
                shutil.copyfile(root / "design/assets/fonts" / font, target_font)
        agency = agency_identity(root, snapshot.brief.agency_id, lang,
                                 demo=snapshot.settings.pipeline.llm.provider == "mock")
        if agency and (asset_path := agency.pop("asset_path", None)):
            mark = f"agency-{agency['id']}{asset_path.suffix}"
            shutil.copyfile(asset_path, public / mark)
            agency["asset"] = mark
        palette = tokens["color"]
        result.update(agency="", organization=agency, font=tokens["font"]["family"], fonts=FONT_FILES,
                      footageLeads=editorial_edit,
                      layoutVersion=tokens["version"], designRevision=style.design_revision,
                      sourceUrl=source,
                      badge=tokens["video"]["ai_disclosure"][lang],
                      colors={"navy": palette["navy"], "paper": palette["paper"], "accent": palette["primary"]})
    if "duration_range" in voice:
        result.update(durationRange=voice["duration_range"], voiceLead=voice["lead"],
                      speechLength=voice["speech_length"], musicGain=voice["music_gain"])
    return result
