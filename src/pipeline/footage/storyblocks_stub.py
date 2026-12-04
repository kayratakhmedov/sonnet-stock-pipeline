from ..files import PipelineError
from .base import Asset, StockProvider


class Storyblocks(StockProvider):
    name = "storyblocks"
    license_url = "https://www.storyblocks.com/license"

    def fetch(self, query: str, *, photo: bool) -> list[Asset]:
        raise PipelineError("Адаптер Storyblocks зарезервирован для платного этапа")
