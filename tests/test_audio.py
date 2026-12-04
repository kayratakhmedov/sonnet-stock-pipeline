from pipeline.audio_stage import _timings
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


def test_caption_display_does_not_replace_digit_with_pronunciation():
    timed = _timings(["Код 21", "Следующая фраза"], ["Код двадцать один", "Следующая фраза"],
                     [{"start": s} for s in [0, .3, .7, 1.1, 1.7]], 2)
    assert timed[0]["words"][1]["text"] == "21"
    assert timed[1]["start"] == 1.1
