"""Exercise real voice services with one short phrase in each supported language."""

import argparse
import asyncio
import base64
import binascii
import json
import os
import ssl
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

import edge_tts
import httpx
import yaml
from dotenv import load_dotenv
from edge_tts.constants import WSS_URL
from edge_tts.network import SSL_CTX

from pipeline.audio_stage import azure_delivery
from pipeline.files import PipelineError
from pipeline.tts import azure

ROOT = Path(__file__).resolve().parents[1]
PHRASES = {
    "uz": "Oʻzbekcha ovozni tekshiramiz.",
    "ru": "Проверяем русскую озвучку.",
}
MMS_PHRASES = {**PHRASES, "uz": "Ўзбекча овозни текширамиз."}
AZURE_SECOND_LINE = {"uz": "Shoshilmang, hammasini tekshirib chiqamiz.",
                     "ru": "Не спешите, мы всё проверим."}
EXTENSIONS = {"edge": "mp3", "azure": "wav", "gemini": "wav", "mms": "wav"}


class ProbeError(Exception):
    """A voice service returned an unusable response."""


def write_pcm(path: Path, data: bytes, sample_rate: int) -> None:
    if not data or len(data) % 2 or sample_rate <= 0:
        raise ProbeError("Невалидное PCM-аудио")
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        output.writeframes(data)


async def edge_voice(lang: str, path: Path, config: dict[str, Any], gender: str) -> int:
    voice = config["edge"]["voices"][lang][gender]
    chunks = 0
    host = urlsplit(WSS_URL).hostname
    proxies = getproxies()
    proxy = None if proxy_bypass(host) else proxies.get("wss", proxies.get("https"))
    communicate = edge_tts.Communicate(
        PHRASES[lang], voice, rate=config["rate"], boundary="WordBoundary", proxy=proxy,
    )
    with path.open("wb") as audio:
        async for message in communicate.stream():
            if message["type"] == "audio":
                audio.write(message["data"])
            elif message["type"] == "WordBoundary":
                chunks += 1
    if chunks == 0:
        raise ProbeError("Edge вернул аудио без пословных тайм-кодов")
    return chunks


def save_gemini_audio(response: dict[str, Any], path: Path) -> None:
    parts = [
        part
        for step in response.get("steps", []) if step.get("type") == "model_output"
        for part in step.get("content", []) if part.get("type") == "audio"
    ]
    if len(parts) != 1 or not parts[0].get("data"):
        raise ProbeError("Gemini не вернул один завершённый аудиосегмент")
    audio = parts[0]
    try:
        data = base64.b64decode(audio["data"], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ProbeError("Gemini вернул повреждённое аудио") from exc
    mime, *parameters = audio.get("mime_type", "").lower().split(";")
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        path.write_bytes(data)
    elif mime.strip() in {"audio/l16", "audio/pcm", "audio/x-pcm"}:
        options = dict(parameter.strip().split("=", 1) for parameter in parameters if "=" in parameter)
        if options.get("channels", "1") != "1":
            raise ProbeError("Ожидалось монофоническое PCM-аудио")
        write_pcm(path, data, int(options.get("rate", 24000)))
    else:
        raise ProbeError("Gemini вернул неподдерживаемый аудиоформат")


def gemini_voice(lang: str, path: Path, config: dict[str, Any], gender: str) -> None:
    gemini = config["gemini"]
    response = httpx.post(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
        json={
            "model": gemini["model"],
            "input": [{
                "type": "user_input",
                "content": [{
                    "type": "text",
                    "text": PHRASES[lang],
                    "annotations": [{
                        "type": "speech_metadata",
                        "style": "Clear, brisk and neutral newsreader, natural pronunciation.",
                    }],
                }],
            }],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": gemini["voices"][gender]}]},
        },
        timeout=90,
    )
    response.raise_for_status()
    save_gemini_audio(response.json(), path)


def mms_voice(lang: str, path: Path, config: dict[str, Any]) -> None:
    import torch
    from transformers import VitsModel, VitsTokenizer

    model_id = config["mms"]["models"][lang]
    torch.set_num_threads(2)
    tokenizer = VitsTokenizer.from_pretrained(model_id)
    model = VitsModel.from_pretrained(model_id).eval()
    with torch.inference_mode():
        samples = model(**tokenizer(MMS_PHRASES[lang], return_tensors="pt")).waveform[0]
    pcm = (samples.clamp(-1, 1) * 32767).numpy().astype("<i2").tobytes()
    write_pcm(path, pcm, model.config.sampling_rate)


def audio_duration(path: Path) -> float:
    output = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
         "format=duration", "-of", "csv=p=0", str(path)],
        text=True,
    )
    duration = float(output.strip())
    if duration < 0.2:
        raise ProbeError("Аудио короче 0,2 с")
    return round(duration, 3)


def error_detail(exc: Exception) -> str:
    status = getattr(exc, "status", None) or getattr(getattr(exc, "response", None), "status_code", None)
    if status:
        return f"{type(exc).__name__} (HTTP {status})"
    if isinstance(exc, (ProbeError, PipelineError)):
        return str(exc)
    return type(exc).__name__


def probe(provider: str, directory: Path, gender: str) -> int:
    load_dotenv(ROOT / ".env")
    config = yaml.safe_load((ROOT / "config/pipeline.yaml").read_text(encoding="utf-8"))["tts"]
    if provider == "edge" and (ca_file := ssl.get_default_verify_paths().cafile):
        SSL_CTX.load_verify_locations(cafile=ca_file)
    directory.mkdir(parents=True, exist_ok=True)
    report = {}
    for lang, phrase in PHRASES.items():
        path = directory / f"{provider}-{lang}.{EXTENSIONS[provider]}"
        path.unlink(missing_ok=True)
        if provider == "gemini" and not os.getenv("GEMINI_API_KEY"):
            report[lang] = {"status": "skip", "reason": "GEMINI_API_KEY отсутствует"}
            continue
        try:
            boundaries = None
            voice_info = {}
            with TemporaryDirectory(dir=directory) as scratch:
                temp_path = Path(scratch) / path.name
                if provider == "edge":
                    boundaries = asyncio.run(
                        asyncio.wait_for(edge_voice(lang, temp_path, config, gender), timeout=60)
                    )
                elif provider == "azure":
                    voice = config["azure"]["voices"][lang][gender]
                    prosody = dict(config["azure"].get("prosody", {}).get(voice, {}))
                    rate = prosody.pop("rate", config["rate"])
                    voice_info["voice"] = voice
                    if config["azure"].get("automatic_delivery"):
                        lines = [phrase, AZURE_SECOND_LINE[lang]]
                        phrases = azure_delivery(config, voice, lines, ["informative", "reassuring"])
                        prosody["phrases"] = phrases
                        voice_info["delivery"] = [{k: v for k, v in row.items() if k != "text"} for row in phrases]
                    boundaries = len(azure.synthesize(phrase, voice, rate, temp_path, **prosody))
                elif provider == "gemini":
                    gemini_voice(lang, temp_path, config, gender)
                else:
                    mms_voice(lang, temp_path, config)
                duration = audio_duration(temp_path)
                temp_path.replace(path)
            report[lang] = {
                "status": "pass", "file": path.name, "duration_sec": duration,
                "word_boundaries": boundaries, **voice_info,
            }
        except Exception as exc:  # noqa: BLE001 - report each provider/language independently
            report[lang] = {"status": "fail", "reason": error_detail(exc)}
    result = {"provider": provider, "gender_requested": gender, "languages": report}
    serialized = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    (directory / f"{provider}-report.json").write_text(serialized, encoding="utf-8")
    print(serialized, end="")
    return int(any(item["status"] == "fail" for item in report.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=EXTENSIONS, required=True)
    parser.add_argument("--voice", choices=("female", "male"), default="female")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    raise SystemExit(probe(args.provider, args.directory, args.voice))
