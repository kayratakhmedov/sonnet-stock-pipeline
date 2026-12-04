"""Synthesize, align and mix language versions using replaceable audio adapters."""

import logging
import shutil
import time
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .files import PipelineError, read_json, write_json
from .footage_stage import audited_script
from .media import duration, ffmpeg
from .music_picker import choose
from .runner import Stage, StageContext
from .settings import project_root
from .text_normalize_ru import normalize as normalize_ru
from .text_normalize_uz import PAUSES
from .text_normalize_uz import normalize as normalize_uz
from .tts import align_whisper, edge, elevenlabs_stub, gemini, mms

LOGGER = logging.getLogger(__name__)


def _synthesize(
    provider: str, context: StageContext, text: str, language: str, output: Path, cache: Path,
) -> list[dict]:
    settings = context.snapshot.settings.pipeline.tts
    voice = context.snapshot.brief.voice
    if provider == "edge":
        return edge.synthesize(text, settings["edge"]["voices"][language][voice],
                               settings.get("rate", "+8%"), output, cache)
    if provider == "gemini":
        gemini.synthesize(PAUSES.sub("\n", text), settings["gemini"], voice, output, cache)
    elif provider == "mms":
        mms.synthesize(text, settings["mms"]["models"][language], language, output)
    elif provider == "elevenlabs":
        elevenlabs_stub.synthesize()
    else:
        raise PipelineError(f"Неизвестный TTS: {provider}")
    return []


def _cache_audio(
    context: StageContext, language: str, text: str, output: Path,
) -> tuple[str, list[dict], str]:
    settings = context.snapshot.settings.pipeline.tts
    chain = [settings.get("provider", "edge"), *settings.get("fallback_chain", [])]
    cache = context.run_dir.parent.parent / "cache/tts"
    cache.mkdir(parents=True, exist_ok=True)
    for provider in dict.fromkeys(chain):
        fingerprint = repr((provider, language, context.snapshot.brief.voice, settings, text))
        key = sha256(fingerprint.encode()).hexdigest()
        saved, meta = cache / f"{key}.wav", cache / f"{key}.json"
        if saved.is_file() and meta.is_file():
            stored = read_json(meta)
            shutil.copyfile(saved, output)
            return provider, stored["words"], stored["alignment"]
        try:
            with TemporaryDirectory(dir=cache) as temp:
                clip = Path(temp) / "voice.wav"
                words = _synthesize(provider, context, text, language, clip, cache)
                alignment = "word_boundary" if words else "estimated"
                if not words:
                    try:
                        words = align_whisper.word_boundaries(
                            clip, str(settings.get("whisper_model", "large-v3-turbo")), language,
                        )
                        if words:
                            alignment = "whisper"
                    except Exception as exc:  # noqa: BLE001 - optional alignment backend
                        LOGGER.warning("Озвучка %s: выравнивание недоступно (%s)",
                                       language, type(exc).__name__)
                if duration(clip) <= 0.5:
                    raise PipelineError("Слишком короткое аудио")
                clip.replace(saved)
                write_json(meta, {"words": words, "alignment": alignment})
                shutil.copyfile(saved, output)
                return provider, words, alignment
        except Exception as exc:  # noqa: BLE001 - a failed provider must not stop the chain
            reason = str(exc) if isinstance(exc, PipelineError) else type(exc).__name__
            LOGGER.warning("Озвучка %s: %s недоступен (%s)", language, provider, reason)
            context.report(language, 0, f"Озвучка {language.upper()} · меняем голос",
                           f"Ovoz {language.upper()} · boshqa ovoz", "retrying")
    raise PipelineError(f"Ни один голос для {language} не сработал. Повторите запуск через --resume")


def _timings(original: list[str], normalized: list[str], marks: list[dict], seconds: float) -> list[dict]:
    """Project provider word boundaries back to the exact display text."""
    sizes = [max(1, len(PAUSES.sub("", text).split())) for text in normalized]
    total = sum(sizes)
    cursor = 0
    scenes = []
    for text, size in zip(original, sizes, strict=True):
        words = PAUSES.sub("", text).split()

        def time_at(position: float) -> float:
            if not marks:
                return seconds * position / total
            if position >= total:
                return seconds
            index = min(len(marks) - 1, int(position * len(marks) / total))
            return min(seconds, marks[index]["start"])

        start, end = time_at(cursor), time_at(cursor + size)
        display = []
        for index, word in enumerate(words):
            left = cursor + index * size / len(words)
            right = cursor + (index + 1) * size / len(words)
            word_start = time_at(left)
            word_end = min(seconds, max(word_start + .04, time_at(right)))
            display.append({"text": word, "start": round(word_start, 3), "end": round(word_end, 3)})
        scenes.append({"start": round(start, 3), "end": round(end, 3), "words": display})
        cursor += size
    return scenes


def narration(context: StageContext, directory: Path) -> dict:
    script = audited_script(context)
    results = []
    for index, version in enumerate(script.versions):
        language = version.language
        context.report(language, index * 100 // len(script.versions),
                       f"Озвучка {language.upper()} · {index + 1} из {len(script.versions)}",
                       f"Ovoz {language.upper()} · {index + 1}/{len(script.versions)}")
        normalization = normalize_uz if language == "uz" else normalize_ru
        originals = [scene.voiceover for scene in version.scenes]
        normalized = [normalization(text) for text in originals]
        output = directory / f"{language}-voice.wav"
        provider, marks, alignment = _cache_audio(context, language, "\n".join(normalized), output)
        seconds = duration(output)
        results.append({"language": language, "provider": provider, "alignment": alignment,
                        "duration": seconds, "path": output.name,
                        "scenes": _timings(originals, normalized, marks, seconds)})
        if index + 1 < len(script.versions):
            time.sleep(1)
    return {"voices": results}


def mix_audio(context: StageContext, directory: Path) -> dict:
    script = audited_script(context)
    wanted = script.duration_sec
    cache = context.run_dir.parent.parent / "cache"
    live_music = context.snapshot.settings.pipeline.llm.provider != "mock"
    music, credit, bpm = choose(project_root(), directory, wanted, cache=cache if live_music else None)
    output = []
    for voice in context.results["tts"]["voices"]:
        language = voice["language"]
        source = context.run_dir / "tts" / voice["path"]
        lead, end_card = .34, 2.5
        speech_available = wanted - lead - end_card
        speed = voice["duration"] / speech_available
        # Keep synthesized speech intelligible while filling the requested duration.
        speed = min(1.40, max(.75, speed))
        seconds = max(wanted, min(120, voice["duration"] / speed + lead + end_card))
        if seconds > 120:
            raise PipelineError("Озвучка не помещается в 120 секунд")
        mixed = directory / f"{language}-mix.wav"
        filters = (
            f"[0:a]atempo={speed:.6f},highpass=f=75,acompressor=threshold=0.125:ratio=2,"
            f"adelay={round(lead * 1000)}:all=1,apad,asplit=2[v][s];"
            f"[1:a]volume=0.32,afade=t=in:st=0:d=0.7,"
            f"afade=t=out:st={seconds - 1.6:.3f}:d=1.6[m];"
            "[m][s]sidechaincompress=threshold=0.018:ratio=5:attack=25:release=420[d];"
            "[v][d]amix=inputs=2:duration=first:normalize=0,"
            "loudnorm=I=-14:TP=-1.5:LRA=9[out]"
        )
        ffmpeg("-loglevel", "error", "-i", str(source), "-stream_loop", "-1", "-i", str(music),
               "-filter_complex_threads", "1", "-filter_complex", filters,
               "-map", "[out]", "-t", str(seconds), "-ar", "48000", "-ac", "2", str(mixed))
        adjusted = []
        for scene in voice["scenes"]:
            words = [{**word, "start": word["start"] / speed + lead,
                      "end": word["end"] / speed + lead} for word in scene["words"]]
            adjusted.append({"start": scene["start"] / speed + lead,
                             "end": scene["end"] / speed + lead, "words": words})
        output.append({
            **voice, "path": mixed.name, "duration": seconds, "scenes": adjusted,
            "end_card": end_card, "speed": speed,
        })
    return {"versions": output, "credit": credit, "bpm": bpm, "music_file": None if music.parent == directory else str(music)}


AUDIO_STAGES = (
    Stage("tts", "Озвучка", "Ovozlashtirish", narration),
    Stage("music", "Музыка и сведение", "Musiqa va ovoz aralashmasi", mix_audio),
)
