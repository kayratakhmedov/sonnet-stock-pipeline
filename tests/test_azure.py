import wave
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from pipeline.audio_stage import _cache_audio
from pipeline.tts import azure


@pytest.mark.parametrize("configured,expected", [(True, "azure"), (False, "edge")])
def test_azure_is_selected_only_with_both_settings(tmp_path, monkeypatch, configured, expected):
    monkeypatch.setenv("AZURE_SPEECH_KEY", "fixture")
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)
    if configured:
        monkeypatch.setenv("AZURE_SPEECH_REGION", "westeurope")
    settings = SimpleNamespace(pipeline=SimpleNamespace(tts={"provider": "auto"}))
    context = SimpleNamespace(snapshot=SimpleNamespace(settings=settings,
                                                       brief=SimpleNamespace(voice="female")),
                              run_dir=tmp_path / "runs" / "test")

    def voice(provider, context, text, language, output, cache):
        output.write_bytes(b"fixture")
        return [{"text": text, "start": .1, "end": .2}]

    monkeypatch.setattr("pipeline.audio_stage._synthesize", voice)
    monkeypatch.setattr("pipeline.audio_stage.duration", lambda path: 1)
    provider, words, alignment = _cache_audio(context, "ru", "Проверка", tmp_path / "voice.wav")
    assert provider == expected and alignment == "word_boundary"
    assert words[0]["text"] == "Проверка"


@pytest.mark.parametrize("voice,has_boundary", [
    ("uz-UZ-MadinaNeural", True), ("ru-RU-Masha:MAI-Voice-2-Flash", False),
])
def test_azure_sends_ssml_and_preserves_available_word_boundaries(
    tmp_path, monkeypatch, voice, has_boundary,
):
    sdk = pytest.importorskip("azure.cognitiveservices.speech")
    monkeypatch.setenv("AZURE_SPEECH_KEY", "fixture")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "westeurope")
    pcm = BytesIO()
    with wave.open(pcm, "wb") as audio:
        audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(48000))

    class SpeechSynthesizer:
        def __init__(self, *, speech_config, audio_config):
            assert audio_config is None
            self.synthesis_word_boundary = SimpleNamespace(connect=self.connect)

        def connect(self, callback):
            self.callback = callback

        def speak_ssml_async(self, ssml):
            document = ElementTree.fromstring(ssml)
            prosody = document.find(".//{*}prosody")
            assert prosody.text == "Suv & hayot "
            assert prosody.find("{*}break").get("time") == "700ms"
            assert document.find("{*}voice").get("name") == voice
            if has_boundary:
                self.callback(SimpleNamespace(text="hayot", audio_offset=2_500_000,
                                              duration=timedelta(milliseconds=170),
                                              boundary_type=sdk.SpeechSynthesisBoundaryType.Word))
            return SimpleNamespace(get=lambda: SimpleNamespace(
                reason=sdk.ResultReason.SynthesizingAudioCompleted, audio_data=pcm.getvalue(),
            ))

    monkeypatch.setattr(sdk, "SpeechSynthesizer", SpeechSynthesizer)
    output = tmp_path / "voice.wav"
    marks = azure._synthesize("Suv & hayot [pause: 0.7s] Suv.", voice, "+8%", output)
    expected = [{"text": "hayot", "start": .25, "end": pytest.approx(.42)}] if has_boundary else []
    assert marks == expected
    assert output.read_bytes() == pcm.getvalue()
