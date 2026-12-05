"""MediaGrid display spelling, legacy input search and provider-specific speech text."""

import re
from unicodedata import normalize

APOSTROPHES = "'‘’ʻʼ`"
DIGRAPHS = re.compile(r"[OoGg][" + re.escape(APOSTROPHES) + r"]|[Ss][Hh]|[Cc][Hh]")
PROTECTED = re.compile(
    r"https?://[^\s<>]+|www\.[^\s<>]+|[\w.+-]+@[\w.-]+\.[a-zA-Z]+"
    r"|\[pause:[^\]]+\]|(?:\b[\w-]+\.)+(?:uz|ru|com|org|pdf|html|json|mp4|srt|docx|png)\b"
    r"|(?<!\w)[A-Z][A-Z0-9_-]{1,}(?!\w)"
)
LETTERS = str.maketrans({"Ö": "Oʻ", "ö": "oʻ", "Ğ": "Gʻ", "ğ": "gʻ",
                         "Ş": "Sh", "ş": "sh", "Ç": "Ch", "ç": "ch"})
REFORMED = {"o": "ö", "g": "ğ", "sh": "ş", "ch": "ç"}


def _convert(part: str) -> str:
    def letter(match: re.Match) -> str:
        old = match[0]
        initial = old[0].casefold()
        key = initial if initial in {"o", "g"} else old.casefold()
        value = REFORMED[key]
        return value.upper() if old[0].isupper() else value

    part = DIGRAPHS.sub(letter, part)
    return re.sub(r"(?<=\w)[" + re.escape(APOSTROPHES) + r"](?=\w)", "’", part)


def display_uz(text: str, *, preserved: tuple[str, ...] = ()) -> str:
    """Adapt only generated Uzbek display text, preserving identified source spans."""
    normalized = normalize("NFC", text)
    keep = [PROTECTED.pattern, *(re.escape(normalize("NFC", span)) for span in preserved if span)]
    protected = re.compile("(" + "|".join(keep) + ")")
    return "".join(part if index % 2 else _convert(part)
                   for index, part in enumerate(protected.split(normalized)))


def speech_uz(text: str) -> str:
    """Existing uz-UZ voices are fed their established Latin spelling."""
    return normalize("NFC", text).translate(LETTERS)


def search_key(text: str) -> str:
    from .brief_loader import CYRILLIC

    text = speech_uz(display_uz(text)).casefold().translate(str.maketrans(CYRILLIC))
    return " ".join(re.sub(r"[" + re.escape(APOSTROPHES) + "]", "", text).split())
