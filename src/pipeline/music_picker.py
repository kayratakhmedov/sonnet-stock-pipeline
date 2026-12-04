"""Choose licensed music or generate a neutral, original demo bed."""

import logging
import os
import wave
from pathlib import Path

import numpy as np

from .files import PipelineError, read_yaml
from .footage.base import download
from .footage.coverr import Coverr
from .media import ffmpeg

BPM = 112
CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
LOGGER = logging.getLogger(__name__)


def _tempo(path: Path, work: Path) -> int:
    analyzed = work / "tempo-reference.wav"
    ffmpeg("-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", "8000", "-t", "40",
           str(analyzed))
    with wave.open(str(analyzed), "rb") as wav:
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(float)
    groups = samples[:len(samples) // 160 * 160].reshape(-1, 160)
    onset = np.maximum(0, np.diff(np.sqrt(np.mean(groups * groups, axis=1))))
    centered = onset - onset.mean()
    correlation = np.correlate(centered, centered, mode="full")[len(centered) - 1:]
    if len(correlation) < 50 or correlation[0] <= 0:
        return 0
    lag = int(np.argmax(correlation[20:43])) + 20
    return round(3000 / lag)


def _coverr(seconds: float, cache: Path, work: Path) -> tuple[Path, dict, int] | None:
    key = os.getenv("COVERR_API_KEY")
    if not key:
        return None
    provider = Coverr(key, cache / "stock-search")
    headers = {"Authorization": f"Bearer {key}"}
    try:
        body = provider.request("https://api.coverr.co/audios", headers=headers, params={
            "query": "corporate instrumental", "page_size": 12, "filter": "is_premium:false",
        })
        for item in body.get("hits", []):
            instruments = " ".join(item.get("instruments") or []).lower()
            if item.get("isPremium") or float(item.get("duration") or 0) < seconds or "vocals" in instruments:
                continue
            urls = item.get("urls") or {}
            if not urls.get("masterDownload"):
                detail = provider.request(f"https://api.coverr.co/audios/{item['id']}", headers=headers)
                urls = detail.get("urls") or {}
            if not (url := urls.get("masterDownload")):
                continue
            track = download(url, cache / "stock-music", ".wav", max_bytes=60_000_000)
            bpm = _tempo(track, work)
            if not 100 <= bpm <= 128:
                continue
            creator = item.get("createdBy")
            if isinstance(creator, dict):
                creator = creator.get("name") or creator.get("username")
            return track, {"id": str(item["id"]), "title": item["title"],
                           "author": creator or "Coverr", "provider": "coverr",
                           "page": "https://coverr.co", "license_url": provider.license_url}, bpm
    except (PipelineError, ValueError, KeyError) as exc:
        LOGGER.warning("Музыка Coverr недоступна (%s)", type(exc).__name__)
    return None


def bed(path: Path, seconds: float) -> None:
    rate = 24000
    music = np.zeros(round(rate * seconds), dtype=np.float32)
    beat = 60 / BPM
    roots = (146.83, 116.54, 130.81, 110.0)
    for index in range(int(seconds / beat) + 1):
        offset = round(index * beat * rate)
        length = min(round(beat * rate * 1.6), len(music) - offset)
        if length <= 0:
            break
        t = np.arange(length) / rate
        root = roots[index // 4 % len(roots)]
        chord = (.018 * np.sin(2 * np.pi * root * t)
                 + .009 * np.sin(2 * np.pi * root * 1.5 * t))
        pulse = .04 * np.sin(2 * np.pi * 55 * t + 1.8 * np.exp(-t * 50)) * np.exp(-t * 18)
        if index % 2:
            pulse *= .4
        envelope = np.minimum(1, t * 35) * np.exp(-t * 4)
        music[offset:offset + length] += chord * envelope + pulse * np.minimum(1, t * 120)
    pcm = (music.clip(-1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(pcm.tobytes())


def choose(
    root: Path, directory: Path, seconds: float, *, cache: Path | None = None,
) -> tuple[Path, dict, int]:
    library = root / "assets/music"
    index = library / "index.yaml"
    tracks = read_yaml(index).get("tracks", []) if index.exists() else []
    candidates = [
        track for track in tracks if 100 <= track["bpm"] <= 128
        and track["mood"] in {"news", "corporate", "neutral"}
        and track["duration"] >= seconds and track.get("license_url")
        and (library / Path(track["file"]).name).is_file()
    ]
    if candidates:
        track = min(candidates, key=lambda item: item["duration"])
        return library / Path(track["file"]).name, track, track["bpm"]
    if cache is not None and (remote := _coverr(seconds, cache, directory)):
        return remote
    path = directory / "original-bed.wav"
    bed(path, seconds)
    return path, {"title": "Sonnet neutral bed", "author": "Sonnet Stock Pipeline",
                  "provider": "project", "license_url": CC0}, BPM
