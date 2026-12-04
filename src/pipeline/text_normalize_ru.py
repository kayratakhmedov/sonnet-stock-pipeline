"""Numbers, dates and common abbreviations for Russian TTS."""

import re
from datetime import date
from decimal import Decimal

from num2words import num2words

from .text_normalize_uz import DATES, NUMBERS, PAUSES

MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня",
          "июля", "августа", "сентября", "октября", "ноября", "декабря")


def normalize(text: str) -> str:
    def speak_date(match: re.Match) -> str:
        day, month, year = map(int, match.groups())
        try:
            date(year, month, day)
        except ValueError:
            return match[0]
        head, tail = divmod(year, 1000)
        year_prefix = {1: "тысяча ", 2: "две тысячи "}.get(head, "")
        if year_prefix and tail:
            ordinal = year_prefix + num2words(tail, lang="ru", to="ordinal", case="g")
        else:
            ordinal = num2words(year, lang="ru", to="ordinal", case="g")
        ordinal_day = num2words(day, lang="ru", to="ordinal", gender="n")
        return f"{ordinal_day} {MONTHS[month - 1]} {ordinal} года"

    def speak_number(match: re.Match) -> str:
        number, percent = match.groups()
        raw = number.replace(",", ".")
        if len(raw) > 1 and raw.startswith("0") and "." not in raw:
            spoken = " ".join(num2words(int(digit), lang="ru") for digit in raw)
        else:
            spoken = num2words(Decimal(raw), lang="ru")
        if not percent:
            return spoken
        value = Decimal(raw)
        if value != value.to_integral_value():
            return f"{spoken} процента"
        integer = abs(int(value))
        form = "процент" if integer % 10 == 1 and integer % 100 != 11 else (
            "процента" if 2 <= integer % 10 <= 4 and not 12 <= integer % 100 <= 14
            else "процентов"
        )
        return f"{spoken} {form}"

    def phrase(segment: str) -> str:
        terms = {"МВД": "Министерство внутренних дел", "СМИ": "средства массовой информации",
                 "ООН": "Организация Объединённых Наций"}
        for short, long in terms.items():
            segment = re.sub(rf"\b{short}\b", long, segment)
        return NUMBERS.sub(speak_number, DATES.sub(speak_date, segment))

    return "".join(segment if PAUSES.fullmatch(segment) else phrase(segment)
                   for segment in PAUSES.split(text))
