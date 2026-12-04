"""Evaluate the configured policy even when enforcement is disabled."""

from .footage.base import Asset


def rejection(asset: Asset, category: str, flags: dict, settings: dict) -> str | None:
    if flags.get("watermark"):
        return "watermark"
    if asset.provider == "pexels" and flags.get("has_identifiable_people") and category in (
        settings.get("pexels_no_people_for", ["policy"])
    ):
        return "pexels_policy_people"
    if asset.provider == "pixabay" and flags.get("has_logos"):
        return "pixabay_logos"
    return None
