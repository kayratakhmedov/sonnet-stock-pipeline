import wave
from datetime import timedelta
from io import BytesIO
from itertools import pairwise
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from pipeline.audio_stage import _cache_audio, azure_delivery
from pipeline.files import PipelineError
from pipeline.tts import azure


def test_azure_production_failure_never_uses_edge(tmp_path, monkeypatch):
    monkeypatch.setenv("AZURE_SPEECH_KEY", "fixture")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "westeurope")
    settings = SimpleNamespace(pipeline=SimpleNamespace(tts={"provider": "azure", "fallback_chain": []}))
    context = SimpleNamespace(snapshot=SimpleNamespace(settings=settings, brief=SimpleNamespace(voice="female")),
                              run_dir=tmp_path / "runs" / "one")

    def fail(provider, *_args):
        assert provider == "azure"
        raise PipelineError("Azure rejected the request")

    monkeypatch.setattr("pipeline.audio_stage._synthesize", fail)
    with pytest.raises(PipelineError, match="Azure rejected the request"):
        _cache_audio(context, "ru", "Тест", tmp_path / "audio.wav")
    assert not (tmp_path / "audio.wav").exists()


def test_delivery_uses_separate_azure_requests_and_controlled_pause(tmp_path, monkeypatch):
    sdk = pytest.importorskip("azure.cognitiveservices.speech")
    monkeypatch.setenv("AZURE_SPEECH_KEY", "fixture")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "westeurope")
    voice = "ru-RU-Masha:MAI-Voice-2-Flash"
    settings = {"azure": {"prosody": {voice: {"rate": "+2%"}},
                          "delivery_styles": {voice: {"reassuring": "caringempathy"}}}}
    phrases = azure_delivery(settings, voice,
                             ["Факт.", "Что делать?"], ["informative", "reassuring"])
    requests = []
    wav = BytesIO()
    rate = azure.SAMPLE_RATE
    with wave.open(wav, "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x11\x1f" * (rate // 2) + bytes(2 * rate))

    class SpeechSynthesizer:
        def __init__(self, **_kwargs):
            self.synthesis_word_boundary = SimpleNamespace(connect=lambda _callback: None)

        def speak_ssml_async(self, ssml):
            requests.append(ElementTree.fromstring(ssml))
            return SimpleNamespace(get=lambda: SimpleNamespace(
                reason=sdk.ResultReason.SynthesizingAudioCompleted, audio_data=wav.getvalue(),
            ))

    monkeypatch.setattr(sdk, "SpeechSynthesizer", SpeechSynthesizer)
    output = tmp_path / "azure.wav"
    # The fake voice sends no word boundaries: words are timed inside each phrase instead.
    marks = azure._synthesize("", voice, "+0%", output, phrases=phrases)
    assert [mark["text"] for mark in marks] == ["Факт.", "Что", "делать?"]
    assert all(mark["estimated"] for mark in marks)
    clean, styled = requests
    neutral, reassuring = clean.find(".//{*}prosody"), styled.find(".//{*}prosody")
    assert neutral.attrib == {"rate": "+2%", "pitch": "+0%"}
    assert reassuring.attrib == {"rate": "-2%", "pitch": "-1%"}
    assert styled.find(".//{*}express-as").attrib == {"style": "caringempathy"}
    with wave.open(str(output), "rb") as audio:
        assert audio.getnframes() / rate == pytest.approx(1.19)


def test_a_long_unplanned_pause_fails_a_take_and_is_edited_down_on_the_last_one():
    rate = azure.SAMPLE_RATE
    unexpected = b"\x11\x1f" * (rate // 2) + bytes(4 * rate) + b"\x11\x1f" * (rate // 2)
    with pytest.raises(PipelineError, match="неожиданную паузу"):
        azure._trim_phrase(unexpected, authored_pause=False)
    edited, front, cuts = azure._trim_phrase(unexpected, authored_pause=False, shorten=True)
    assert front == 0 and len(cuts) == 1
    assert len(edited) / 2 / rate == pytest.approx(1.0 + .6 + .02, abs=.03)
    assert cuts[0][0] == pytest.approx(.5 + .3, abs=.03) and cuts[0][1] == pytest.approx(2 - .6, abs=.03)


def test_azure_ssml_keeps_pitch_and_supported_voice_style_separate():
    document = ElementTree.fromstring(azure._ssml(
        "Пример & пауза [pause: 0.2s]", "ru-RU-Masha:MAI-Voice-2-Flash", "+5%",
        pitch="-3%", style="reflective", style_degree=.6,
    ))
    style = document.find(".//{http://www.w3.org/2001/mstts}express-as")
    assert style.attrib == {"style": "reflective", "styledegree": "0.6"}
    prosody = style.find("{*}prosody")
    assert prosody.attrib == {"rate": "+5%", "pitch": "-3%"}
    assert prosody.text == "Пример & пауза " and prosody.find("{*}break").get("time") == "200ms"
    plain = ElementTree.fromstring(azure._ssml("Sinov", "uz-UZ-MadinaNeural", "+3%", pitch="-3%"))
    assert plain.find(".//{*}express-as") is None
    assert plain.find(".//{*}prosody").attrib == {"rate": "+3%", "pitch": "-3%"}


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


def test_a_voice_without_word_boundaries_gets_word_times_inside_each_phrase():
    marks = azure._phrase_marks("Повтор меняет всё. [pause: 0.3s] Юко отменяют.", 2.0, 4.0)
    assert [mark["text"] for mark in marks] == ["Повтор", "меняет", "всё.", "Юко", "отменяют."]
    assert marks[0]["start"] == 2.0 and marks[-1]["end"] == pytest.approx(4.0)
    assert all(left["end"] == pytest.approx(right["start"]) for left, right in pairwise(marks))
    assert all(mark["estimated"] for mark in marks)
