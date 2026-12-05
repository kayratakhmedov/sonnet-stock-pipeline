"""Search freely licensed footage and photography on Wikimedia Commons."""

import html
import re
from urllib.parse import urlsplit

from .base import Asset, StockProvider


class Commons(StockProvider):
    name = "commons"
    license_url = "https://commons.wikimedia.org/wiki/Commons:Licensing"
    requires_key = False

    def fetch(self, query: str, *, photo: bool) -> list[Asset]:
        file_type = "bitmap" if photo else "video"
        response = self.request(
            "https://commons.wikimedia.org/w/api.php",
            headers={"User-Agent": "MediaGrid/1.0 (https://github.com/kayratakhmedov/sonnet-stock-pipeline)"},
            params={"action": "query", "format": "json", "formatversion": 2, "generator": "search",
                    "gsrnamespace": 6, "gsrlimit": 14, "gsrsearch": f"{query} filetype:{file_type}",
                    "prop": "imageinfo", "iiprop": "url|mime|size|extmetadata", "iiurlwidth": 480,
                    "iiextmetadatafilter": "LicenseUrl|Artist|Restrictions|Attribution"},
        )
        assets = []
        for page in sorted(response.get("query", {}).get("pages", []), key=lambda item: item.get("index", 0)):
            if not (files := page.get("imageinfo")):
                continue
            file = files[0]
            mime = file.get("mime", "")
            if mime not in ({"image/jpeg", "image/png"} if photo else {"video/webm", "video/ogg", "video/mp4"}):
                continue
            if not 1080 <= min(file.get("width", 0), file.get("height", 0)) or file.get("size", 0) > 100_000_000:
                continue
            url = file.get("url", "")
            if urlsplit(url).hostname != "upload.wikimedia.org" or not url.startswith("https://"):
                continue
            metadata = file.get("extmetadata", {})
            license_url = metadata.get("LicenseUrl", {}).get("value", "").replace("http://", "https://", 1)
            if not re.fullmatch(r"https://creativecommons.org/(?:licenses/by(?:-sa)?/[0-9.]+"
                                r"|publicdomain/(?:zero|mark)/1\.0)/?", license_url):
                continue
            if metadata.get("Restrictions", {}).get("value"):
                continue
            artist = metadata.get("Attribution", {}).get("value") or metadata.get("Artist", {}).get("value", "")
            author = html.unescape(re.sub(r"<[^>]+>", " ", artist))
            author = " ".join(author.split())
            if not author and "/licenses/" in license_url:
                continue
            assets.append(Asset(provider=self.name, id=str(page["pageid"]), author=author,
                                license_url=license_url, kind="photo" if photo else "video",
                                page=f"https://commons.wikimedia.org/?curid={page['pageid']}",
                                download=url, preview=file.get("thumburl", ""), tags=page["title"],
                                width=file["width"], height=file["height"]))
        return assets
