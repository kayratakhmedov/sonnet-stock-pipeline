"""Numbers, dates and common institutional abbreviations for Uzbek TTS."""

import re
from datetime import date

from .uz_language import speech_uz

ONES = ("nol", "bir", "ikki", "uch", "toʻrt", "besh", "olti", "yetti", "sakkiz", "toʻqqiz")
TENS = ("", "oʻn", "yigirma", "oʻttiz", "qirq", "ellik", "oltmish", "yetmish", "sakson", "toʻqson")
MONTHS = ("yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust",
          "sentabr", "oktabr", "noyabr", "dekabr")
DATES = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b")
NUMBERS = re.compile(r"(?<!\w)(-?\d+(?:[.,]\d+)?)(%?)(?!\w)")
PAUSES = re.compile(r"(\[pause:\s*\d+(?:\.\d+)?s\])", re.IGNORECASE)


def integer_uz(number: int) -> str:
    if number < 0:
        return f"minus {integer_uz(-number)}"
    if number < 10:
        return ONES[number]
    for scale, label in ((10**12, "trillion"), (10**9, "milliard"),
                         (10**6, "million"), (1000, "ming"), (100, "yuz")):
        if number >= scale:
            quotient, remainder = divmod(number, scale)
            lead = f"{integer_uz(quotient)} {label}"
            return f"{lead} {integer_uz(remainder)}" if remainder else lead
    ten, rest = divmod(number, 10)
    return f"{TENS[ten]} {ONES[rest]}" if rest else TENS[ten]


def normalize(text: str) -> str:
    def speak_date(match: re.Match) -> str:
        day, month, year = map(int, match.groups())
        try:
            date(year, month, day)
        except ValueError:
            return match[0]
        return f"{integer_uz(year)}-yil {integer_uz(day)}-{MONTHS[month - 1]}"

    def speak_number(match: re.Match) -> str:
        raw, percent = match.groups()
        whole, dot, fraction = raw.replace(",", ".").partition(".")
        if dot:
            spoken = f"{integer_uz(int(whole))} butun {' '.join(ONES[int(c)] for c in fraction)}"
        elif len(whole) > 1 and whole.startswith("0"):
            spoken = " ".join(ONES[int(c)] for c in whole)
        else:
            spoken = integer_uz(int(whole))
        return f"{spoken} foiz" if percent else spoken

    def phrase(segment: str) -> str:
        segment = re.sub(r"(?i)([og])['’‘ʼ]", r"\1ʻ", segment)
        for short, long in {"OAV": "ommaviy axborot vositalari",
                            "BMT": "Birlashgan Millatlar Tashkiloti",
                            "IIV": "Ichki ishlar vazirligi"}.items():
            segment = re.sub(rf"\b{short}\b", long, segment)
        return NUMBERS.sub(speak_number, DATES.sub(speak_date, segment))

    return "".join(segment if PAUSES.fullmatch(segment) else phrase(speech_uz(segment))
                   for segment in PAUSES.split(text))
