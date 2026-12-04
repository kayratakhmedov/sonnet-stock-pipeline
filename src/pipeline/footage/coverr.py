"""Optional Coverr REST adapter, following the MoneyPrinterTurbo MIT reference."""

from .base import Asset, StockProvider


class Coverr(StockProvider):
    name = "coverr"
    license_url = "https://coverr.co/license"

    def fetch(self, query: str, *, photo: bool) -> list[Asset]:
        if photo:
            return []
        data = self.request(
            "https://api.coverr.co/videos", headers={"Authorization": f"Bearer {self.key}"},
            params={"query": query, "page_size": 12, "urls": "true"},
        )
        assets = []
        for item in data.get("hits", []):
            if item.get("isPremium") or item.get("isSponsored"):
                continue
            url = item.get("urls", {}).get("mp4_download")
            length = float(item.get("duration") or 0)
            if url and length >= 3:
                identity = str(item["id"])
                assets.append(Asset(
                    provider=self.name, id=identity, duration=length, download=url,
                    page=f"https://coverr.co/videos/{item.get('slug') or identity}",
                    author=item.get("author") or "Coverr", license_url=self.license_url,
                    width=int(item.get("max_width") or 0), height=int(item.get("max_height") or 0),
                    preview=item.get("poster") or "", tags=item.get("title") or "",
                ))
        return assets
