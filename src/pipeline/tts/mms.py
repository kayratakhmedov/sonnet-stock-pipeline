"""Run Meta MMS VITS on CPU for the internal noncommercial test."""

import wave
from pathlib import Path

from ..text_normalize_uz import PAUSES
from .translit_uz import transliterate


def synthesize(text: str, model_id: str, language: str, output: Path) -> None:
    import torch
    from transformers import VitsModel, VitsTokenizer

    torch.set_num_threads(2)
    tokenizer = VitsTokenizer.from_pretrained(model_id)
    model = VitsModel.from_pretrained(model_id).eval()
    rate = model.config.sampling_rate
    with wave.open(str(output), "wb") as wav, torch.inference_mode():
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for paragraph in text.splitlines():
            for segment in PAUSES.split(paragraph):
                if PAUSES.fullmatch(segment):
                    length = min(10, float(segment.split(":")[1].rstrip("s]")))
                    wav.writeframes(b"\0\0" * round(rate * length))
                elif segment.strip():
                    prompt = transliterate(segment) if language == "uz" else segment
                    speech = model(**tokenizer(prompt, return_tensors="pt")).waveform[0]
                    pcm = (speech.clamp(-1, 1) * 32767).numpy().astype("<i2").tobytes()
                    wav.writeframes(pcm)
            wav.writeframes(b"\0\0" * round(rate * .16))
