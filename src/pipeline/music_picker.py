"""Choose licensed music or generate a neutral, original demo bed."""

import wave
from pathlib import Path

import numpy as np

from .files import read_yaml

BPM = 112
CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"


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


def choose(root: Path, directory: Path, seconds: float) -> tuple[Path, dict, int]:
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
    path = directory / "original-bed.wav"
    bed(path, seconds)
    return path, {"title": "Sonnet neutral bed", "author": "Sonnet Stock Pipeline",
                  "provider": "project", "license_url": CC0}, BPM
