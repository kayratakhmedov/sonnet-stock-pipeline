import base64
import wave

import pytest

from scripts.probe_voices import ProbeError, save_gemini_audio


def test_gemini_audio_pcm_has_wav_header(tmp_path):
    samples = b"\x00\x00\x01\x00"
    payload = {
        "steps": [{
            "type": "model_output",
            "content": [{
                "type": "audio",
                "data": base64.b64encode(samples).decode(),
                "mime_type": "audio/L16;rate=24000",
            }],
        }],
    }
    path = tmp_path / "speech.wav"
    save_gemini_audio(payload, path)
    with wave.open(str(path)) as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 24000)
        assert audio.readframes(2) == samples


def test_gemini_audio_absent_is_an_error(tmp_path):
    with pytest.raises(ProbeError, match="аудиосегмент"):
        save_gemini_audio({"steps": []}, tmp_path / "speech.wav")
