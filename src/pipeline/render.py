"""Render Remotion compositions from the persisted timeline."""

import logging
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .files import PipelineError, write_json
from .runner import Stage, StageContext
from .settings import project_root
from .timeline_builder import FORMATS, build_timeline

LOGGER = logging.getLogger(__name__)


def render_video(props: Path, public: Path, output: Path, *, frame_range: tuple[int, int] | None = None) -> None:
    renderer = project_root() / "renderer"
    executable = renderer / "node_modules/.bin/remotion"
    if not executable.is_file():
        raise PipelineError("Remotion не установлен. Запустите make setup")
    args = [
        str(executable), "render", "src/index.ts", "Short9x16", str(output.resolve()),
        f"--props={props.resolve()}", f"--public-dir={public.resolve()}",
        "--is-production=false", "--codec=h264", "--x264-preset=veryfast",
        "--image-format=jpeg", "--jpeg-quality=82", "--log=warn", "--concurrency=2",
    ]
    if frame_range:
        args.append(f"--frames={frame_range[0]}-{frame_range[1] - 1}")
    if browser := os.getenv("REMOTION_BROWSER_EXECUTABLE"):
        # Cloud sandboxes ship Chromium but cannot download Remotion's headless shell.
        args.append(f"--browser-executable={browser}")
    env = os.environ.copy()
    env.setdefault("NODE_USE_ENV_PROXY", "1")
    if Path("/etc/ssl/certs/ca-certificates.crt").is_file():
        env.setdefault("NODE_EXTRA_CA_CERTS", "/etc/ssl/certs/ca-certificates.crt")
    try:
        subprocess.run(args, cwd=renderer, env=env, capture_output=True, text=True,
                       check=True, timeout=2400)
    except (OSError, subprocess.SubprocessError) as exc:
        message = (getattr(exc, "stderr", None) or getattr(exc, "stdout", None) or "").strip()
        raise PipelineError(f"Ошибка Remotion: {message[-1700:] or type(exc).__name__}") from exc


def prepare_timelines(context: StageContext, directory: Path) -> list[dict]:
    formats = context.snapshot.settings.pipeline.output.get("formats", ["9x16"])
    if not formats or any(aspect not in FORMATS for aspect in formats):
        raise PipelineError("Допустимые форматы: 9x16, 16x9, 1x1")
    public = directory / "media"
    public.mkdir()
    entries = []
    pairs = [(voice, aspect) for voice in context.results["music"]["versions"]
             for aspect in dict.fromkeys(formats)]
    for voice, aspect in pairs:
        stem = f"{voice['language']}-{aspect}"
        props = directory / f"{stem}.json"
        output = directory / f"{stem}.mp4"
        timeline = build_timeline(context, public, voice, aspect)
        write_json(props, timeline)
        entries.append({"language": voice["language"], "format": aspect, "timeline": props.name,
                        "file": output.name})
    return entries


def render_all(context: StageContext, directory: Path) -> dict:
    prepared = context.run_dir / "composition"
    composition = context.results["composition"]
    entries = composition["versions"]
    public = directory / "media"
    copy_render_assets(prepared, directory)
    for entry in entries:
        shutil.copyfile(prepared / entry["timeline"], directory / entry["timeline"])
    start = time.monotonic()

    def render_entry(entry: dict) -> None:
        LOGGER.info("Монтаж %s · %s", entry["language"].upper(), entry["format"])
        render_video(directory / entry["timeline"], public, directory / entry["file"])

    with ThreadPoolExecutor(max_workers=min(2, len(entries))) as pool:
        list(pool.map(render_entry, entries))
    return {"versions": entries, "seconds": round(time.monotonic() - start, 2),
            "composition_digest": composition.get("input_digest")}


def copy_render_assets(source: Path, destination: Path) -> None:
    shutil.copytree(source / "media", destination / "media", dirs_exist_ok=True)


RENDER_STAGE = Stage("render", "Монтаж ролика", "Videoni montaj qilish", render_all)
