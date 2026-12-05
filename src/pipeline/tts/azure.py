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

from ..files import PipelineError
from ..text_normalize_uz import PAUSES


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
          style: str | None = None, style_degree: float | None = None, phrases: list[dict] | None = None) -> str:
    locale = "-".join(voice.split("-")[:2])
    spoken = _spoken(text, rate, pitch)
    if phrases:
        parts = []
        for index, phrase in enumerate(phrases):
            if index:
                parts.append(f'<break time="{phrases[index - 1]["pause_ms"]}ms"/>')
            section = _spoken(phrase["text"], phrase["rate"], phrase["pitch"])
            if expression := phrase.get("style"):
                section = _styled(section, expression, style_degree)
            parts.append(section)
        spoken = "".join(parts)
    if style and not any(phrase.get("style") for phrase in phrases or []):
        spoken = _styled(spoken, style, style_degree)
    return (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
        'xmlns:mstts="http://www.w3.org/2001/mstts" '
        f'xml:lang={quoteattr(locale)}><voice name={quoteattr(voice)}>{spoken}</voice></speak>'
    )


def _styled(text: str, style: str, degree: float | None) -> str:
    intensity = f" styledegree={quoteattr(str(degree))}" if degree is not None else ""
    return f'<mstts:express-as style={quoteattr(style)}{intensity}>{text}</mstts:express-as>'


def _synthesize(text: str, voice: str, rate: str, output: Path, **prosody) -> list[dict]:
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
    result = synthesizer.speak_ssml_async(_ssml(text, voice, rate, **prosody)).get()
    if result.reason != sdk.ResultReason.SynthesizingAudioCompleted:
        cancellation = result.cancellation_details
        category = cancellation.error_code.name if cancellation else result.reason.name
        raise PipelineError(f"Azure Speech отклонил запрос ({category})")
    # Successful synthesis and word-boundary availability are independent.
    with wave.open(BytesIO(result.audio_data), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 24000):
            raise PipelineError("Azure Speech вернул неожиданный формат WAV")
    output.write_bytes(result.audio_data)
    return sorted(words, key=lambda word: word["start"])


def synthesize(text: str, voice: str, rate: str, output: Path, **prosody) -> list[dict]:
    if not configured():
        raise PipelineError("Укажите AZURE_SPEECH_KEY и AZURE_SPEECH_REGION")
    try:
        result = subprocess.run(
            [sys.executable, "-m", __name__, str(output), voice, rate, json.dumps(prosody)], input=text,
            capture_output=True, text=True, timeout=120, check=False,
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
