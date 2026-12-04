"""Segment caption cues consistently in the rendered video and in the SRT."""

from collections.abc import Callable


def caption_pages(words: list[dict], end: float | None = None, *,
                  fits: Callable[[list[dict]], bool] | None = None) -> list[dict]:
    pages = []
    current = []
    for word in words:
        if current and (
            word.get("scene") != current[-1].get("scene")
            or word["start"] - current[-1]["end"] > .42
            or current[-1]["text"].endswith((".", "!", "?", "…"))
            or len(current) >= 6
            or sum(len(token["text"]) + 1 for token in current) + len(word["text"]) > 55
            or word["end"] - current[0]["start"] > 2.5
            or (fits is not None and not fits([*current, word]))
        ):
            pages.append(current)
            current = []
        current.append(word)
    if current:
        pages.append(current)
    cues = []
    stops = [page[0]["start"] for page in pages[1:]] + [end if end is not None else float("inf")]
    for page, stop in zip(pages, stops, strict=False):
        start = page[0]["start"]
        finish = min(stop, max(start + .8, page[-1]["end"] + .14))
        if finish > start:
            cues.append({"start": start, "end": finish, "words": page})
    return cues
