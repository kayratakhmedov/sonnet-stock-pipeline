"""Microsoft Azure Speech synthesis with word boundaries and explicit pauses."""

import json
import os
import re
import subprocess
import sys
import wave
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import numpy as np

from ..files import PipelineError
from ..text_normalize_uz import PAUSES

SAMPLE_RATE = 24_000


def configured() -> bool:
    return bool(os.getenv("AZURE_SPEECH_KEY") and os.getenv("AZURE_SPEECH_REGION"))


def _spoken(text: str, rate: str, pitch: str | None) -> str:
    content = []
    for part in PAUSES.split(text):
        if PAUSES.fullmatch(part):
            milliseconds = round(min(10, float(part.split(":")[1].rstrip("s]"))) * 1000)
            content.append(f'<break time="{milliseconds}ms"/>')
        else:
            content.append(escape(part))
    pitch_attribute = f" pitch={quoteattr(pitch)}" if pitch else ""
    return f'<prosody rate={quoteattr(rate)}{pitch_attribute}>{"".join(content)}</prosody>'


def _ssml(text: str, voice: str, rate: str, *, pitch: str | None = None,
          style: str | None = None, style_degree: float | None = None) -> str:
    locale = "-".join(voice.split("-")[:2])
    spoken = _spoken(text, rate, pitch)
    if style:
        spoken = _styled(spoken, style, style_degree)
    return (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
        'xmlns:mstts="http://www.w3.org/2001/mstts" '
        f'xml:lang={quoteattr(locale)}><voice name={quoteattr(voice)}>{spoken}</voice></speak>'
    )


def _styled(text: str, style: str, degree: float | None) -> str:
    intensity = f" styledegree={quoteattr(str(degree))}" if degree is not None else ""
    return f'<mstts:express-as style={quoteattr(style)}{intensity}>{text}</mstts:express-as>'


def _pcm(data: bytes) -> bytes:
    with wave.open(BytesIO(data), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, SAMPLE_RATE):
            raise PipelineError("Azure Speech вернул неожиданный формат WAV")
        return audio.readframes(audio.getnframes())


def _trim_phrase(pcm: bytes, *, authored_pause: bool,
                 shorten: bool = False) -> tuple[bytes, int, list[tuple[float, float]]]:
    """Trim the silence around a phrase; return it, the samples cut in front, and inner cuts.

    An unplanned pause over 1.3 s inside a phrase fails the take. With shorten, as on the last
    attempt, the pause is cut to 0.6 s instead; each cut is (seconds into the take, seconds removed).
    """
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    step = SAMPLE_RATE // 50
    blocks = np.pad(samples, (0, -len(samples) % step)).reshape(-1, step)
    rms = np.sqrt(np.mean(blocks ** 2, axis=1))
    active = np.flatnonzero(rms >= max(65., float(rms.max(initial=0)) * .025))
    if not active.size:
        raise PipelineError("Azure Speech вернул тишину вместо реплики")
    left = max(0, int(active[0]) * step - step)
    right = min(len(samples), (int(active[-1]) + 2) * step)
    long_gaps = [] if authored_pause else np.flatnonzero(np.diff(active) > 65)
    if len(long_gaps) and not shorten:
        raise PipelineError("Azure Speech вернул неожиданную паузу дольше 1,3 с внутри реплики")
    keep = 30 * step // 2
    segments, cuts, position = [], [], left
    for index in long_gaps:
        cut_from = (int(active[index]) + 1) * step + keep
        cut_to = int(active[index + 1]) * step - keep
        segments.append(pcm[position * 2:cut_from * 2])
        cuts.append((cut_from / SAMPLE_RATE, (cut_to - cut_from) / SAMPLE_RATE))
        position = cut_to
    segments.append(pcm[position * 2:right * 2])
    return b"".join(segments), left, cuts


def _phrase_marks(text: str, start: float, stop: float) -> list[dict]:
    """Word times spread over one phrase by length, for voices that send no word boundaries.

    Each phrase is a separate request, so its start and end are exact and an estimate can only
    drift within one sentence. Marked estimated so a better alignment can replace it.
    """
    spoken = PAUSES.sub(" ", text).split()
    weights = [len(word) + 1 for word in spoken]
    total, elapsed, marks = sum(weights), 0, []
    for word, weight in zip(spoken, weights, strict=True):
        left = start + (stop - start) * elapsed / total
        elapsed += weight
        marks.append({"text": word, "start": left, "end": start + (stop - start) * elapsed / total,
                      "estimated": True})
    return marks


def _synthesize(text: str, voice: str, rate: str, output: Path, *,
                phrases: list[dict] | None = None, **prosody) -> list[dict]:
    import azure.cognitiveservices.speech as sdk

    key = os.environ["AZURE_SPEECH_KEY"]
    region = os.environ["AZURE_SPEECH_REGION"].strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9]+", region):
        raise PipelineError("AZURE_SPEECH_REGION должен содержать код региона Azure")
    config = sdk.SpeechConfig(subscription=key, region=region)
    config.set_speech_synthesis_output_format(sdk.SpeechSynthesisOutputFormat.Riff24Khz16BitMonoPcm)
    synthesizer = sdk.SpeechSynthesizer(speech_config=config, audio_config=None)
    words = []

    def on_boundary(event) -> None:
        if event.boundary_type == sdk.SpeechSynthesisBoundaryType.Word:
            start = event.audio_offset / 10_000_000
            words.append({"text": event.text, "start": start,
                          "end": start + event.duration.total_seconds()})

    synthesizer.synthesis_word_boundary.connect(on_boundary)

    def request(ssml: str) -> bytes:
        words.clear()
        result = synthesizer.speak_ssml_async(ssml).get()
        if result.reason != sdk.ResultReason.SynthesizingAudioCompleted:
            cancellation = result.cancellation_details
            category = cancellation.error_code.name if cancellation else result.reason.name
            raise PipelineError(f"Azure Speech отклонил запрос ({category})")
        return result.audio_data

    if not phrases:
        data = request(_ssml(text, voice, rate, **prosody))
        _pcm(data)
        output.write_bytes(data)
        return sorted(words, key=lambda word: word["start"])

    track = bytearray()
    marks = []
    for index, phrase in enumerate(phrases):
        options = {**prosody, "pitch": phrase["pitch"], "style": phrase.get("style", prosody.get("style"))}
        ssml = _ssml(phrase["text"], voice, phrase["rate"], **options)
        for attempt in range(2):
            pcm = _pcm(request(ssml))
            try:
                # The voice is asked once more before a dramatic pause is edited down.
                chunk, trimmed, cuts = _trim_phrase(pcm, authored_pause=bool(PAUSES.search(phrase["text"])),
                                                    shorten=bool(attempt))
                break
            except PipelineError as exc:
                if attempt:
                    raise PipelineError(f"Реплика {index + 1}: {exc}") from exc
        start = len(track) / (2 * SAMPLE_RATE)
        stop = start + len(chunk) / (2 * SAMPLE_RATE)
        offset = start - trimmed / SAMPLE_RATE
        if not words:
            marks.extend(_phrase_marks(phrase["text"], start, stop))
        for word in sorted(words, key=lambda item: item["start"]):
            shift = offset - sum(removed for at, removed in cuts if word["start"] >= at)
            marks.append({**word, "start": min(stop, max(start, word["start"] + shift)),
                          "end": min(stop, max(start, word["end"] + shift))})
        track.extend(chunk)
        if index + 1 < len(phrases):
            track.extend(bytes(2 * round(SAMPLE_RATE * phrase["pause_ms"] / 1000)))
    with wave.open(str(output), "wb") as audio:
        audio.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        audio.writeframes(track)
    return marks


def synthesize(text: str, voice: str, rate: str, output: Path, **prosody) -> list[dict]:
    if not configured():
        raise PipelineError("Укажите AZURE_SPEECH_KEY и AZURE_SPEECH_REGION")
    try:
        result = subprocess.run(
            [sys.executable, "-m", __name__, str(output), voice, rate, json.dumps(prosody)], input=text,
            capture_output=True, text=True, timeout=120 + 15 * len(prosody.get("phrases", [])), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise PipelineError("Истекло время запроса Azure Speech") from exc
    try:
        response = json.loads(result.stdout)
    except ValueError:
        raise PipelineError("Процесс Azure Speech завершился без результата") from None
    if result.returncode:
        raise PipelineError(response["error"])
    return response["words"]


if __name__ == "__main__":
    try:
        output, voice, rate, options = sys.argv[1:]
        words = _synthesize(sys.stdin.read(), voice, rate, Path(output), **json.loads(options))
    except Exception as exc:  # noqa: BLE001 - keep SDK errors and credentials out of logs
        reason = str(exc) if isinstance(exc, PipelineError) else f"Azure Speech: {type(exc).__name__}"
        print(json.dumps({"error": reason}))
        raise SystemExit(1) from None
    print(json.dumps({"words": words}))
