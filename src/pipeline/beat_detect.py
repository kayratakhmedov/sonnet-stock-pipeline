"""Estimate strong musical onsets and expose a tempo grid for the original bed."""

from pathlib import Path

import numpy as np


def beats(path: Path, seconds: float, bpm: int, *, original: bool = False) -> list[float]:
    interval = 60 / bpm
    if original:
        return [round(value, 3) for value in np.arange(0, seconds, interval)]
    try:
        import librosa
    except ImportError:
        return []
    signal, rate = librosa.load(path, sr=16000, mono=True, duration=seconds)
    _tempo, frames = librosa.beat.beat_track(y=signal, sr=rate, bpm=bpm)
    return librosa.frames_to_time(frames, sr=rate).tolist()
