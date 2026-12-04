"""Convert Latin script to Uzbek Cyrillic for Meta MMS."""

import re

SINGLES = str.maketrans("abcdefghijklmnopqrstuvxyz", "абcдефгҳижклмнопқрстувхйз")
SPECIAL = {"oʻ": "ў", "gʻ": "ғ", "sh": "ш", "ch": "ч", "yo": "ё",
           "yu": "ю", "ya": "я", "ye": "е"}


def transliterate(text: str) -> str:
    text = re.sub(r"(?i)([og])['’‘ʼ]", r"\1ʻ", text)
    chunks = re.split(r"(oʻ|gʻ|sh|ch|yo|yu|ya|ye)", text, flags=re.IGNORECASE)
    result = []
    for chunk in chunks:
        if chunk.lower() in SPECIAL:
            letter = SPECIAL[chunk.lower()]
            result.append(letter.upper() if chunk[0].isupper() else letter)
        else:
            segment = chunk.lower().translate(SINGLES)
            segment = segment.replace("c", "ц").replace("ʼ", "ъ").replace("ʻ", "ъ")
            result.append("".join(c.upper() if original.isupper() else c
                                  for c, original in zip(segment, chunk, strict=True)))
    return "".join(result)
