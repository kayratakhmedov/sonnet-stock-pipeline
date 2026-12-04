"""One Gemini Interactions TTS request per language and a shared daily quota."""

import base64
import fcntl
import os
import wave
from datetime import UTC, datetime
from pathlib import Path

import httpx

from ..files import PipelineError, read_json, write_json


def synthesize(text: str, settings: dict, gender: str, output: Path, cache: Path) -> None:
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise PipelineError("Gemini: GEMINI_API_KEY отсутствует")
    quota = cache / "gemini-quota.json"
    day = datetime.now(UTC).date().isoformat()
    with quota.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entry = read_json(quota) if quota.exists() else {}
        used = entry.get("requests", 0) if entry.get("day") == day else 0
        if used >= settings.get("daily_limit", 10):
            raise PipelineError("Gemini: исчерпан дневной лимит")
        write_json(quota, {"day": day, "requests": used + 1})
    try:
        response = httpx.post(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            headers={"x-goog-api-key": key},
            json={"model": settings["model"], "response_format": {"type": "audio"},
                  "input": [{"type": "user_input", "content": [{
                      "type": "text", "text": text,
                      "annotations": [{"type": "speech_metadata", "style":
                          "Brisk but clear official newsreader. Respect paragraph pauses."}],
                  }]}], "generation_config": {
                      "speech_config": [{"voice": settings["voices"][gender]}],
                  }},
            timeout=180,
        )
        response.raise_for_status()
        audio = next(p for s in response.json()["steps"] if s["type"] == "model_output"
                     for p in s.get("content", []) if p["type"] == "audio")
        data = base64.b64decode(audio["data"], validate=True)
    except (httpx.HTTPError, StopIteration, KeyError, ValueError) as exc:
        raise PipelineError(f"Gemini TTS: {type(exc).__name__}") from exc
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        output.write_bytes(data)
    elif audio.get("mime_type", "").lower().startswith(("audio/l16", "audio/pcm")) and len(data) % 2 == 0:
        with wave.open(str(output), "wb") as wav:
            wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            wav.writeframes(data)
    else:
        raise PipelineError("Gemini TTS: нераспознанный формат звука")
