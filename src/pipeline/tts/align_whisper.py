"""Align unmarked speech with word times from faster-whisper."""

from pathlib import Path


def word_boundaries(path: Path, model: str, language: str) -> list[dict]:
    from faster_whisper import WhisperModel

    whisper = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=3)
    segments, _ = whisper.transcribe(str(path), language=language, word_timestamps=True)
    return [{"text": word.word.strip(), "start": word.start, "end": word.end}
            for segment in segments for word in (segment.words or [])]
