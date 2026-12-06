from pipeline.audio_stage import _timings, mix_timing
from pipeline.settings import EditingSettings
from pipeline.text_normalize_ru import normalize as ru
from pipeline.text_normalize_uz import normalize as uz
from pipeline.tts.translit_uz import transliterate


def test_uzbek_dates_numbers_and_pauses():
    assert uz("BMT 04.12.2026, 21%. [pause: 2s]") == (
        "Birlashgan Millatlar Tashkiloti ikki ming yigirma olti-yil toʻrt-dekabr, "
        "yigirma bir foiz. [pause: 2s]"
    )
    assert transliterate("Oʻzbekcha gʻamxoʻrlik va yordam.") == "Ўзбекча ғамхўрлик ва ёрдам."


def test_russian_dates_signs_and_phone():
    assert ru("04.12.2026, 21%, 0000") == (
        "четвёртое декабря две тысячи двадцать шестого года, "
        "двадцать один процент, ноль ноль ноль ноль"
    )


def test_caption_display_uses_actual_spoken_span_for_number_and_next_scene():
    spans = [("Код", 0., .2), ("двадцать", .3, .6), ("один", .7, .85),
             ("Следующая", 1.3, 1.6), ("фраза", 1.7, 1.9)]
    marks = [{"text": word, "start": start, "end": end} for word, start, end in spans]
    timed, matched = _timings(["Код 21", "Следующая фраза"], ru, marks, 2)
    assert matched == 1
    assert timed[0]["words"][1] == {"text": "21", "start": .3, "end": .85}
    assert timed[1]["start"] == 1.3


def test_extra_provider_boundary_does_not_shift_following_uzbek_words():
    spans = [("Qo'g'irchoq", .15, .7), ("noise", .7, .8), ("va", .9, 1.),
             ("oʻyin", 1.4, 1.7)]
    marks = [{"text": word, "start": start, "end": end} for word, start, end in spans]
    timed, matched = _timings(["Qoʻgʻirchoq va oʻyin"], uz, marks, 2)
    assert matched == 1
    assert [word["start"] for word in timed[0]["words"]] == [.15, .9, 1.4]


def test_editorial_mix_uses_aligned_end_and_keeps_natural_speed_for_shorter_read():
    voice = {"language": "ru", "duration": 40, "alignment": "whisper", "scenes": [{"end": 33.1}]}
    timing = mix_timing(voice, 42, EditingSettings(), automatic=True)
    assert timing["speed"] == 1
    assert timing["speech_length"] == 33.32
    assert timing["duration"] == 34.8
    assert timing["end_card"] == 1.3
    assert mix_timing(voice, 42, None, automatic=True)["duration"] == 42


def test_whisper_model_is_fetched_when_the_cache_is_empty(monkeypatch):
    import sys
    from types import ModuleType

    from huggingface_hub.errors import LocalEntryNotFoundError

    from pipeline.tts import align_whisper

    calls = []

    def model(name, *, local_files_only, **options):
        calls.append(local_files_only)
        if local_files_only:
            raise LocalEntryNotFoundError("not cached")
        return name

    module = ModuleType("faster_whisper")
    module.WhisperModel = model
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    assert align_whisper.load_model("base") == "base"
    assert calls == [True, False]
