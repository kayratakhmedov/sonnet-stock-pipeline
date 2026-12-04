"""Pixabay image and video endpoints share a key (MoneyPrinterTurbo, MIT reference)."""

from .base import Asset, StockProvider, resolution_order


class Pixabay(StockProvider):
    name = "pixabay"
    license_url = "https://pixabay.com/service/license-summary/"

    def fetch(self, query: str, *, photo: bool) -> list[Asset]:
        data = self.request(
            "https://pixabay.com/api/" if photo else "https://pixabay.com/api/videos/",
            params={"key": self.key, "q": query[:100], "safesearch": "true", "per_page": 12},
        )
        assets = []
        for item in data.get("hits", []):
            if photo:
                url = item.get("largeImageURL", "")
                width, height = item["imageWidth"], item["imageHeight"]
                preview = item.get("webformatURL", "")
            else:
                files = [f for f in item.get("videos", {}).values() if f.get("url")]
                if not files or item.get("duration", 0) < 3:
                    continue
                selected = max(files, key=lambda f: resolution_order(f["width"], f["height"]))
                url, width, height = selected["url"], selected["width"], selected["height"]
                preview = selected.get("thumbnail", "")
            if url:
                assets.append(Asset(
                    provider=self.name, id=str(item["id"]), page=item["pageURL"], download=url,
                    author=item.get("user", ""), license_url=self.license_url,
                    kind="photo" if photo else "video", width=width, height=height,
                    duration=item.get("duration", 0), preview=preview, tags=item.get("tags", ""),
                ))
        return assets
