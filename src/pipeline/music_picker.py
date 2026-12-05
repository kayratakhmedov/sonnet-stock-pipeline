"""Choose licensed music: the curated library, Coverr, Openverse, then an original underscore."""

import logging
import os
import wave
from pathlib import Path

import httpx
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
            if item.get("isPremium") or float(item.get("duration") or 0) < seconds / 2 or "vocals" in instruments:
                continue
            urls = item.get("urls") or {}
            if not urls.get("masterDownload"):
                detail = provider.request(f"https://api.coverr.co/audios/{item['id']}", headers=headers)
                urls = detail.get("urls") or {}
            if not (url := urls.get("masterDownload")):
                continue
            track = download(url, cache / "stock-music", ".wav", max_bytes=60_000_000)
            bpm = _tempo(track, work)
            if not 96 <= bpm <= 132:
                continue
            track = extend(track, float(item.get("duration") or 0), seconds, work)
            creator = item.get("createdBy")
            if isinstance(creator, dict):
                creator = creator.get("name") or creator.get("username")
            return track, {"id": str(item["id"]), "title": item["title"],
                           "author": creator or "Coverr", "provider": "coverr",
                           "page": "https://coverr.co", "license_url": provider.license_url}, bpm
    except (PipelineError, ValueError, KeyError) as exc:
        LOGGER.warning("Музыка Coverr недоступна (%s)", type(exc).__name__)
    return None


OPENVERSE = "https://api.openverse.org/v1/audio/"
OPENVERSE_QUERIES = ("news background instrumental", "corporate upbeat instrumental", "documentary underscore")
VOCAL = ("vocal", "voice", "rap", "song", "lyrics", "singing", "spoken")


def extend(track: Path, length: float, seconds: float, work: Path) -> Path:
    """Lengthen a short track by crossfading it into itself instead of rejecting it."""
    if not length or length >= seconds:
        return track
    copies = min(4, int(seconds // max(1., length - 4)) + 1)
    target = work / f"{track.stem}-extended.wav"
    inputs = [arg for _ in range(copies) for arg in ("-i", str(track))]
    chain = "[0:a]" + "".join(f"[{i}:a]acrossfade=d=4:c1=tri:c2=tri" + (f"[x{i}];[x{i}]" if i < copies - 1 else "")
                              for i in range(1, copies))
    ffmpeg("-loglevel", "error", *inputs, "-filter_complex", chain, "-ar", "48000", str(target))
    return target


def _openverse(seconds: float, cache: Path, work: Path) -> tuple[Path, dict, int] | None:
    """Openverse indexes CC0 and CC BY music (Jamendo, ccMixter, Freesound) without an API key."""
    for query in OPENVERSE_QUERIES:
        try:
            response = httpx.get(OPENVERSE, timeout=20, params={
                "q": query, "license": "cc0,by,pdm", "category": "music", "page_size": 20, "mature": "false",
            }, headers={"User-Agent": "mediagrid-pipeline/1.0"})
            response.raise_for_status()
            results = response.json().get("results", [])
        except (httpx.HTTPError, ValueError) as exc:
            LOGGER.warning("Музыка Openverse недоступна (%s)", type(exc).__name__)
            return None
        for item in results:
            text = " ".join([item.get("title") or "", *(item.get("genres") or []),
                             *(tag.get("name", "") for tag in item.get("tags") or [])]).casefold()
            length = float(item.get("duration") or 0) / 1000
            if any(word in text for word in VOCAL) or length < max(45., seconds / 2) or not item.get("url"):
                continue
            suffix = "." + (item.get("filetype") or "mp3").lstrip(".")
            try:
                track = download(item["url"], cache / "stock-music", suffix, max_bytes=40_000_000)
                bpm = _tempo(track, work)
            except PipelineError:
                continue
            if not 96 <= bpm <= 132:
                continue
            credit = {"id": str(item["id"]), "title": item.get("title") or "Untitled",
                      "author": item.get("creator") or item.get("source") or "Openverse",
                      "provider": f"openverse:{item.get('source', 'audio')}",
                      "page": item.get("foreign_landing_url") or OPENVERSE,
                      "license_url": item.get("license_url") or CC0}
            return extend(track, length, seconds, work), credit, bpm
    return None


def _note(frequency: float, t: np.ndarray, partials: tuple[float, ...]) -> np.ndarray:
    tone = np.zeros_like(t)
    for detune in (-.0015, 0, .0015):
        for harmonic, weight in enumerate(partials, 1):
            tone += weight * np.sin(2 * np.pi * frequency * (1 + detune) * harmonic * t)
    return tone / 3


def bed(path: Path, seconds: float) -> None:
    """An original, upbeat news underscore: pad, bass pulse, arpeggio and a light groove.

    Only a last resort: a real library track sounds better. It is generated here so a video
    never ships with silence or a test tone.
    """
    rate = 32000
    total = round(rate * seconds)
    music = np.zeros(total, dtype=np.float64)
    beat = 60 / BPM
    bar = beat * 4
    # D major, I-vi-IV-V, two bars per chord: steady and confident without drama.
    chords = ((146.83, 185.00, 220.00), (123.47, 146.83, 185.00), (98.00, 123.47, 146.83), (110.00, 138.59, 164.81))
    rng = np.random.default_rng(7)
    for index in range(int(seconds / bar) + 1):
        offset = round(index * bar * rate)
        if offset >= total:
            break
        chord = chords[index // 2 % len(chords)]
        length = min(round(bar * 1.25 * rate), total - offset)
        t = np.arange(length) / rate
        envelope = np.minimum(1, t / .35) * np.minimum(1, np.maximum(0, (bar * 1.25 - t) / .3))
        pad = sum(_note(f, t, (1, .35, .12)) for f in chord) * .012 * envelope
        music[offset:offset + length] += pad
        for step in range(8):
            start = offset + round(step * beat / 2 * rate)
            if start >= total:
                break
            size = min(round(beat / 2 * rate), total - start)
            u = np.arange(size) / rate
            bass = (np.sin(2 * np.pi * chord[0] / 2 * u) + .3 * np.sin(2 * np.pi * chord[0] * u)) * np.exp(-u * 7)
            music[start:start + size] += .05 * bass * np.minimum(1, u * 400)
            tone = chord[step % 3] * 2
            pluck = _note(tone, u, (1, .25)) * np.exp(-u * 11) * np.minimum(1, u * 600)
            music[start:start + size] += .016 * pluck
            if step % 2:
                hat = rng.standard_normal(size) * np.exp(-u * 90)
                music[start:start + size] += .012 * np.diff(hat, prepend=0)
            if step % 4 == 0:
                kick = np.sin(2 * np.pi * (48 + 70 * np.exp(-u * 30)) * u) * np.exp(-u * 14)
                music[start:start + size] += .09 * kick
    smoothed = np.copy(music)
    for i in range(1, total):
        smoothed[i] = smoothed[i - 1] + .35 * (music[i] - smoothed[i - 1])
    peak = float(np.max(np.abs(smoothed))) or 1.
    pcm = (smoothed / peak * .5 * 32767).astype("<i2")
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
        track for track in tracks if 96 <= track["bpm"] <= 132
        and track["mood"] in {"news", "corporate", "neutral", "upbeat"}
        and track["duration"] >= seconds / 2 and track.get("license_url")
        and (library / Path(track["file"]).name).is_file()
    ]
    if candidates:
        # Prefer a track that covers the whole video; vary the choice between videos.
        covering = [track for track in candidates if track["duration"] >= seconds] or candidates
        track = covering[int(seconds * 10) % len(covering)]
        path = extend(library / Path(track["file"]).name, track["duration"], seconds, directory)
        return path, track, track["bpm"]
    if cache is not None:
        for source in (_coverr, _openverse):
            if remote := source(seconds, cache, directory):
                return remote
    LOGGER.warning("Музыкальная библиотека пуста: используется собственная подложка. Подключите треки "
                   "в assets/music/index.yaml или ключ Coverr")
    path = directory / "original-bed.wav"
    bed(path, seconds)
    return path, {"title": "MediaGrid news underscore", "author": "MediaGrid", "provider": "project",
                  "license_url": CC0, "synthetic": True}, BPM
