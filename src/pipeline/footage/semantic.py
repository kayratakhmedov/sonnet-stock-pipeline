"""Optional CPU CLIP shortlist before any Claude vision request."""

import logging
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image

from ..files import PipelineError
from .base import Asset, download

LOGGER = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _encoder():
    import open_clip

    model, _, preprocess = open_clip.create_model_and_transforms(
        "ViT-B-32", pretrained="laion2b_s34b_b79k", device="cpu",
    )
    return model.eval(), preprocess, open_clip.get_tokenizer("ViT-B-32")


def shortlist(assets: list[Asset], intent: str, cache: Path, *, clip: bool, limit: int = 5) -> list[Asset]:
    terms = set(re.findall(r"[a-z]{3,}", intent.lower()))
    fallback = sorted(
        assets, key=lambda asset: len(terms & set(re.findall(r"[a-z]{3,}", asset.tags.lower()))),
        reverse=True,
    )
    if not clip:
        return fallback[:limit]
    try:
        import torch
        model, preprocess, tokenizer = _encoder()
        images, candidates = [], []
        for asset in assets:
            if not asset.preview:
                continue
            try:
                file = download(asset.preview, cache, ".jpg", max_bytes=6_000_000)
                with Image.open(file) as image:
                    images.append(preprocess(image.convert("RGB")))
                candidates.append(asset)
            except (OSError, PipelineError):
                continue
        if not images:
            return fallback[:limit]
        with torch.inference_mode():
            image_features = model.encode_image(torch.stack(images))
            query = model.encode_text(tokenizer([intent]))
            scores = (torch.nn.functional.normalize(image_features)
                      @ torch.nn.functional.normalize(query).T).flatten().tolist()
        ranked = sorted(zip(scores, candidates, strict=True), key=lambda item: item[0], reverse=True)
        selected = [asset for _, asset in ranked]
        already = {asset.identity for asset in selected}
        return (selected + [asset for asset in fallback if asset.identity not in already])[:limit]
    except Exception as exc:  # noqa: BLE001 - optional model download or backend
        LOGGER.warning("CLIP недоступен (%s), используется поиск по метаданным", type(exc).__name__)
        return fallback[:limit]
