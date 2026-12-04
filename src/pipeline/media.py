"""Bounded, diagnostic calls to the cloud media tools."""

import json
import subprocess
from pathlib import Path

from .files import PipelineError


def run_media(*args: str, timeout: int = 240) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(args, check=True, text=True, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        stderr = getattr(exc, "stderr", "") or ""
        tail = stderr.strip().splitlines()[-3:]
        raise PipelineError(f"{args[0]}: {' | '.join(tail) or type(exc).__name__}") from exc


def ffmpeg(*args: str, timeout: int = 240) -> subprocess.CompletedProcess[str]:
    return run_media("ffmpeg", "-hide_banner", "-nostdin", "-y", "-threads", "2",
                     "-filter_threads", "2", *args, timeout=timeout)


def probe(path: Path) -> dict:
    return json.loads(run_media(
        "ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path),
    ).stdout)


def duration(path: Path) -> float:
    return float(probe(path)["format"]["duration"])
