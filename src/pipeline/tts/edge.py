"""Stream Edge speech with WordBoundary timestamps (MoneyPrinterTurbo MIT reference)."""

import asyncio
import fcntl
import ssl
import time
import wave
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

import edge_tts
from edge_tts.constants import WSS_URL
from edge_tts.network import SSL_CTX

from ..files import PipelineError
from ..media import ffmpeg
from ..text_normalize_uz import PAUSES


async def stream_edge(text: str, voice: str, rate: str, path: Path) -> list[dict]:
    if ca_file := ssl.get_default_verify_paths().cafile:
        SSL_CTX.load_verify_locations(cafile=ca_file)
    host = urlsplit(WSS_URL).hostname
    proxies = getproxies()
    proxy = None if proxy_bypass(host) else proxies.get("wss", proxies.get("https"))
    speak = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary", proxy=proxy,
                                 receive_timeout=25, max_retries=0)
    words = []
    with path.open("wb") as output:
        async for word in speak.stream():
            if word["type"] == "audio":
                output.write(word["data"])
            elif word["type"] == "WordBoundary":
                start = word["offset"] / 10_000_000
                words.append({"text": word["text"], "start": start,
                              "end": start + word["duration"] / 10_000_000})
    if not words:
        raise PipelineError("Edge TTS не вернул пословные метки")
    return words


def synthesize(text: str, voice: str, rate: str, output: Path, cache: Path) -> list[dict]:
    words = []
    offset = 0.
    voice_tag = "".join(char for char in voice if char.isalnum())
    with (cache / f".edge-{voice_tag}.lock").open("a") as lock, wave.open(str(output), "wb") as wav:
        fcntl.flock(lock, fcntl.LOCK_EX)
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        for segment in PAUSES.split(text):
            if not segment.strip():
                continue
            if PAUSES.fullmatch(segment):
                seconds = min(10, float(segment.split(":")[1].rstrip("s]")))
                wav.writeframes(b"\0\0" * round(seconds * 24000))
                offset += seconds
                continue
            raw, converted = output.with_suffix(".mp3"), output.with_suffix(".segment.wav")
            deadline = max(50, min(240, len(segment) / 7 + 25))
            for attempt in range(3):
                try:
                    fragment = asyncio.run(asyncio.wait_for(
                        stream_edge(segment.strip(), voice, rate, raw), timeout=deadline,
                    ))
                    break
                except Exception as exc:
                    if attempt == 2:
                        raise PipelineError(f"Edge TTS: {type(exc).__name__}") from exc
                    time.sleep(2 ** attempt)
            try:
                ffmpeg("-loglevel", "error", "-i", str(raw), "-ac", "1", "-ar", "24000",
                       str(converted))
                with wave.open(str(converted), "rb") as audio:
                    frames = audio.getnframes()
                    wav.writeframes(audio.readframes(frames))
                words.extend({**w, "start": w["start"] + offset, "end": w["end"] + offset}
                             for w in fragment)
                offset += frames / 24000
            finally:
                raw.unlink(missing_ok=True)
                converted.unlink(missing_ok=True)
    return words
