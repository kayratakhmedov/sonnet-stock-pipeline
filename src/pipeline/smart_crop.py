"""Translate a horizontal subject focus into an aspect-ratio-aware crop."""


def filters(width: int, height: int, focus: float) -> str:
    focus = min(1., max(0., focus))
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height}:max(0\\,min(iw-ow\\,iw*{focus:.4f}-ow/2)):(ih-oh)/2"
    )
