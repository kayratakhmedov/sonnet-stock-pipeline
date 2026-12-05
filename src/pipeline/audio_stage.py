"""Synthesize, align and mix language versions using replaceable audio adapters."""

import logging
import math
import re
import shutil
import time
from collections.abc import Callable
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .files import PipelineError, read_json, write_json
from .footage_stage import audited_script
from .media import duration, ffmpeg
from .music_picker import choose
from .runner import Stage, StageContext
from .settings import EditingSettings, project_root
from .text_normalize_ru import normalize as normalize_ru
from .text_normalize_uz import PAUSES
from .text_normalize_uz import normalize as normalize_uz
from .tts import align_whisper, azure, edge, elevenlabs_stub, gemini, mms

LOGGER = logging.getLogger(__name__)
SPEECH_LEAD = .34
BED_GAIN = .32


def _synthesize(
    provider: str, context: StageContext, text: str, language: str, output: Path, cache: Path,
) -> list[dict]:
    settings = context.snapshot.settings.pipeline.tts
    voice = context.snapshot.brief.voice
    if provider == "azure":
        azure_settings = settings["azure"]
        voice_name = azure_settings["voices"][language][voice]
        prosody = dict(azure_settings.get("prosody", {}).get(voice_name, {}))
        rate = prosody.pop("rate", settings.get("rate", "+8%"))
        return azure.synthesize(text, voice_name, rate, output, **prosody)
    if provider == "edge":
        return edge.synthesize(text, settings["edge"]["voices"][language][voice],
                               settings.get("rate", "+8%"), output, cache)
    if provider == "gemini":
        gemini.synthesize(PAUSES.sub("\n", text), settings["gemini"], voice, output, cache)
    elif provider == "mms":
        return mms.synthesize(text, settings["mms"]["models"][language], language, output)
    elif provider == "elevenlabs":
        elevenlabs_stub.synthesize()
    else:
        raise PipelineError(f"Неизвестный TTS: {provider}")
    return []


def _cache_audio(
    context: StageContext, language: str, text: str, output: Path,
) -> tuple[str, list[dict], str]:
    settings = context.snapshot.settings.pipeline.tts
    primary = settings.get("provider", "edge")
    if primary == "auto":
        primary = "azure" if azure.configured() else "edge"
    chain = [primary, *settings.get("fallback_chain", [])]
    cache = context.run_dir.parent.parent / "cache/tts"
    cache.mkdir(parents=True, exist_ok=True)
    for provider in dict.fromkeys(chain):
        fingerprint = repr((provider, language, context.snapshot.brief.voice, settings, text))
        key = sha256(fingerprint.encode()).hexdigest()
        saved, meta = cache / f"{key}.wav", cache / f"{key}.json"
        if saved.is_file() and meta.is_file():
            stored = read_json(meta)
            if stored["words"] or provider != "mms":
                shutil.copyfile(saved, output)
                return provider, stored["words"], stored["alignment"]
        try:
            with TemporaryDirectory(dir=cache) as temp:
                clip = Path(temp) / "voice.wav"
                words = _synthesize(provider, context, text, language, clip, cache)
                alignment = "word_boundary" if provider in {"azure", "edge"} and words else "estimated"
                if alignment == "estimated":
                    try:
                        recognized = align_whisper.word_boundaries(
                            clip, str(settings.get("whisper_model", "base")), language,
                        )
                        expected = _tokens(PAUSES.sub(" ", text))
                        actual = [token for item in recognized for token in _tokens(item["text"])]
                        if SequenceMatcher(None, expected, actual, autojunk=False).ratio() >= .84:
                            words = recognized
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


def _tokens(text: str) -> list[str]:
    text = re.sub("[ʻʼ‘’']", "", text.casefold())
    return re.findall(r"[^\W_]+", text)


def _timings(
    original: list[str], normalize: Callable[[str], str], marks: list[dict], seconds: float,
) -> tuple[list[dict], float]:
    """Align spoken tokens first, then restore the original display words."""
    displays = [PAUSES.sub(" ", text).split() for text in original]
    spans = [[_tokens(normalize(word)) for word in words] for words in displays]
    expected = [token for scene in spans for word in scene for token in word]
    observed = []
    observed_times = []
    for mark in marks:
        tokens = _tokens(mark["text"])
        if not tokens:
            continue
        start = min(seconds, max(0., mark["start"]))
        end = min(seconds, max(start, mark["end"]))
        observed.extend(tokens)
        observed_times.extend([(start + (end - start) * i / len(tokens),
                                start + (end - start) * (i + 1) / len(tokens))
                               for i in range(len(tokens))])
    timings = [(0., 0.)] * len(expected)
    cursor, previous_end, matched = 0, 0., 0
    for a, b, size in SequenceMatcher(None, expected, observed, autojunk=False).get_matching_blocks():
        next_start = observed_times[b][0] if size else seconds
        gap = max(0., next_start - previous_end) / max(1, a - cursor)
        for index in range(cursor, a):
            offset = index - cursor
            timings[index] = (previous_end + gap * offset, previous_end + gap * (offset + 1))
        for index in range(size):
            timings[a + index] = observed_times[b + index]
        if size:
            previous_end = observed_times[b + size - 1][1]
        matched += size
        cursor = a + size

    cursor, previous_end = 0, 0.
    scenes = []
    for words, groups in zip(displays, spans, strict=True):
        display = []
        for word, group in zip(words, groups, strict=True):
            if not group:
                if display:
                    display[-1]["text"] += " " + word
                continue
            start = max(previous_end, timings[cursor][0])
            cursor += len(group)
            end = max(start, timings[cursor - 1][1])
            display.append({"text": word, "start": round(start, 3), "end": round(end, 3)})
            previous_end = end
        if not display:
            raise PipelineError("В сцене нет слов для озвучки и субтитров")
        scenes.append({"start": display[0]["start"], "end": display[-1]["end"], "words": display})
    return scenes, matched / len(expected)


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
        scenes, matched = _timings(originals, normalization, marks, seconds)
        if matched < .8:
            alignment = "estimated"
        results.append({"language": language, "provider": provider, "alignment": alignment,
                        "duration": seconds, "path": output.name,
                        "scenes": scenes,
                        "matched_word_fraction": round(matched, 3) if alignment != "estimated" else None})
        if index + 1 < len(script.versions):
            time.sleep(1)
    return {"voices": results}


def render_mix(voice: Path, music: Path, output: Path, *, seconds: float, speed: float, gain: float,
               lead: float = SPEECH_LEAD, speech_length: float | None = None) -> None:
    speech_trim = f"atrim=duration={speech_length:.6f}," if speech_length else ""
    filters = (
        f"[0:a]{speech_trim}atempo={speed:.6f},highpass=f=75,acompressor=threshold=0.125:ratio=2,"
        f"adelay={round(lead * 1000)}:all=1,apad,asplit=2[v][s];"
        f"[1:a]volume={gain},afade=t=in:st=0:d=0.7,"
        f"afade=t=out:st={seconds - 1.6:.3f}:d=1.6[m];"
        "[m][s]sidechaincompress=threshold=0.018:ratio=5:attack=25:release=420[d];"
        "[v][d]amix=inputs=2:duration=first:normalize=0,"
        "loudnorm=I=-14:TP=-1.5:LRA=9[out]"
    )
    ffmpeg("-loglevel", "error", "-i", str(voice), "-stream_loop", "-1", "-i", str(music),
           "-filter_complex_threads", "1", "-filter_complex", filters,
           "-map", "[out]", "-t", str(seconds), "-ar", "48000", "-ac", "2", str(output))


def mix_timing(voice: dict, wanted: int, editing: EditingSettings | None, *, automatic: bool) -> dict:
    lead = editing.opening_seconds if editing else SPEECH_LEAD
    end_card = editing.closing_seconds if editing else 2.5
    speech_length = voice["duration"]
    if editing and voice["alignment"] in {"word_boundary", "whisper"}:
        speech_length = min(speech_length, voice["scenes"][-1]["end"] + .22)
    ideal = speech_length / (wanted - lead - end_card)
    speed = min(editing.max_speech_speed, max(1., ideal)) if editing else min(1.40, max(.75, ideal))
    duration = speech_length / speed + lead + end_card
    seconds = math.ceil((duration if editing else max(wanted, duration)) * 30 - 1e-6) / 30
    minimum = 30 if automatic else max(30, wanted * .9)
    limit = min(120, wanted * 1.1)
    language = voice["language"].upper()
    if seconds > limit:
        raise PipelineError(f"Озвучка {language} не помещается в {wanted} с. Сократите сценарий")
    if editing and seconds < minimum:
        raise PipelineError(f"Озвучка {language} короче {minimum:g} с. Дополните сценарий полезной деталью")
    result = {"duration": seconds, "lead": lead, "end_card": end_card, "speed": speed,
              "music_gain": editing.music_gain if editing else BED_GAIN}
    if editing:
        result.update(speech_length=speech_length, duration_range=[minimum, limit])
    return result


def mix_audio(context: StageContext, directory: Path) -> dict:
    script = audited_script(context)
    wanted = script.duration_sec
    cache = context.run_dir.parent.parent / "cache"
    live_music = context.snapshot.settings.pipeline.llm.provider != "mock"
    music, credit, bpm = choose(project_root(), directory, wanted, cache=cache if live_music else None)
    output = []
    editing = context.snapshot.settings.pipeline.editing
    for voice in context.results["tts"]["voices"]:
        language = voice["language"]
        source = context.run_dir / "tts" / voice["path"]
        timing = mix_timing(voice, wanted, editing, automatic=context.snapshot.brief.target_duration_sec == "auto")
        lead, speed = timing["lead"], timing["speed"]
        mixed = directory / f"{language}-mix.wav"
        render_mix(source, music, mixed, seconds=timing["duration"], speed=speed, gain=timing["music_gain"],
                   lead=lead, speech_length=timing.get("speech_length"))
        adjusted = []
        for scene in voice["scenes"]:
            words = [{**word, "start": word["start"] / speed + lead,
                      "end": word["end"] / speed + lead} for word in scene["words"]]
            adjusted.append({"start": scene["start"] / speed + lead,
                             "end": scene["end"] / speed + lead, "words": words})
        output.append({**voice, **timing, "path": mixed.name, "scenes": adjusted})
    return {"versions": output, "credit": credit, "bpm": bpm, "music_file": None if music.parent == directory else str(music)}


AUDIO_STAGES = (
    Stage("tts", "Озвучка", "Ovozlashtirish", narration),
    Stage("music", "Музыка и сведение", "Musiqa va ovoz aralashmasi", mix_audio),
)
