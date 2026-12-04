"""Align unmarked speech with word times from faster-whisper."""

import subprocess
from pathlib import Path


def audio_samples(path: Path):
    import numpy as np

    pcm = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn",
         "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True, check=True, timeout=45,
    ).stdout
    return np.frombuffer(pcm, dtype="<f4")


def word_boundaries(path: Path, model: str, language: str) -> list[dict]:
    from faster_whisper import WhisperModel

    whisper = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=3, local_files_only=True)
    segments, _ = whisper.transcribe(audio_samples(path), language=language, word_timestamps=True)
    return [{"text": word.word.strip(), "start": word.start, "end": word.end}
            for segment in segments for word in (segment.words or [])]
