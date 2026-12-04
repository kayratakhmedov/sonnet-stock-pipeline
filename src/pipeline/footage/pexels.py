"""Pexels search, using the rendition selection pattern in MoneyPrinterTurbo (MIT)."""

from .base import Asset, StockProvider, resolution_order


class Pexels(StockProvider):
    name = "pexels"
    license_url = "https://www.pexels.com/license/"

    def fetch(self, query: str, *, photo: bool) -> list[Asset]:
        data = self.request(
            "https://api.pexels.com/v1/search" if photo else "https://api.pexels.com/videos/search",
            headers={"Authorization": self.key},
            params={"query": query, "per_page": 12},
        )
        assets = []
        for item in data.get("photos" if photo else "videos", []):
            if photo:
                url = item["src"].get("large2x") or item["src"]["original"]
                width, height = item["width"], item["height"]
            else:
                files = [f for f in item.get("video_files", []) if f.get("width") and f.get("height")
                         and f.get("link") and f.get("file_type") == "video/mp4"]
                if not files or item.get("duration", 0) < 3:
                    continue
                selected = max(files, key=lambda f: resolution_order(f["width"], f["height"]))
                url, width, height = selected["link"], selected["width"], selected["height"]
            assets.append(Asset(
                provider=self.name, id=str(item["id"]), page=item["url"], download=url,
                author=item.get("photographer") or item.get("user", {}).get("name", ""),
                license_url=self.license_url, kind="photo" if photo else "video",
                width=width, height=height, duration=item.get("duration", 0),
                preview=item.get("image") or url if photo else item.get("image", ""),
                tags=item.get("alt", ""),
            ))
        return assets
