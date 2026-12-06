"""Discover public documentary footage and obtain bounded video files for review."""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from ..files import PipelineError, read_json, write_json
from ..source import read_public_html, validate_public_url
from .base import Asset, download

LOGGER = logging.getLogger(__name__)
MAX_VIDEO_BYTES = 100_000_000
MAX_VIDEO_SECONDS = 600
VIDEO_EXTENSION = re.compile(r"\.(mp4|webm|mov|m4v)$", re.IGNORECASE)


def social_page(url: str) -> tuple[str, str] | None:
    parsed = urlsplit(url)
    if parsed.scheme not in {"https", "http"} or parsed.username or parsed.password:
        return None
    host = (parsed.hostname or "").removeprefix("www.").removeprefix("m.")
    parts = parsed.path.strip("/").split("/")
    if host in {"youtube.com", "youtu.be", "youtube-nocookie.com"}:
        ident = (parts[0] if host == "youtu.be" else parts[1] if len(parts) == 2
                 and parts[0] in {"shorts", "embed", "live"} else parse_qs(parsed.query).get("v", [""])[0])
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", ident):
            return "youtube", f"https://www.youtube.com/watch?v={ident}"
    if (host == "instagram.com" and len(parts) >= 2 and parts[0] in {"reel", "p", "tv"}
            and re.fullmatch(r"[A-Za-z0-9_-]{3,32}", parts[1])):
        return "instagram", f"https://www.instagram.com/{parts[0]}/{parts[1]}/"
    if host in {"t.me", "telegram.me"}:
        if parts[0] == "s":
            parts = parts[1:]
        if len(parts) == 2 and re.fullmatch(r"[A-Za-z0-9_]{3,64}", parts[0]) and parts[1].isdigit():
            return "telegram", f"https://t.me/{parts[0].lower()}/{parts[1]}"
    return None


def _media_asset(page: str, url: str, title: str, author: str, description: str, *, provider: str = "web",
                 source_type: str = "file") -> Asset:
    identity = sha256(url.encode()).hexdigest()[:24]
    return Asset(provider=provider, id=identity, page=page, download=url, author=author[:160],
                 tags=f"{title[:250]} {description[:550]}".strip(), license_url="", source_type=source_type)


def media_from_page(page: str, *, title: str = "", author: str = "", description: str = "") -> list[Asset]:
    social = social_page(page)
    if social:
        platform, canonical = social
        if platform != "telegram":
            return [_media_asset(canonical, canonical, title, author, description, provider=platform,
                                 source_type="extractor")]
        page = canonical
    if VIDEO_EXTENSION.search(urlsplit(page).path):
        return [_media_asset(page, page, title, author, description)]

    fetched, html = read_public_html(f"{page}?embed=1" if social else page)
    if social and social_page(fetched) != social:
        return []
    if not social and social_page(fetched):
        return media_from_page(fetched, title=title, author=author, description=description)
    dom = BeautifulSoup(html, "html.parser")
    heading = dom.find("meta", property="og:title")
    summary = dom.find("meta", property="og:description")
    title = str(heading.get("content", title)) if heading else (dom.title.get_text(strip=True) if dom.title else title)
    description = str(summary.get("content", description)) if summary else description
    author = author or ((social[1].split("/")[-2]) if social else (urlsplit(fetched).hostname or ""))
    direct = [tag.get("src") or tag.get("data-src") for tag in dom.select("video, video source")]
    direct.extend(tag.get("content") for tag in dom.select(
        'meta[property="og:video"], meta[property="og:video:url"], meta[property="og:video:secure_url"]',
    ))
    embedded = [tag.get("src") or tag.get("data-src") for tag in dom.select("iframe")]
    embedded.extend(tag["href"] for tag in dom.select("main a[href], article a[href]")
                    if social_page(urljoin(fetched, tag["href"])))
    for tag in dom.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.get_text())
        except ValueError:
            continue
        nodes = data if isinstance(data, list) else [data]
        if isinstance(data, dict) and isinstance(data.get("@graph"), list):
            nodes.extend(data["@graph"])
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") == "VideoObject":
                direct.append(node.get("contentUrl"))
                embedded.append(node.get("embedUrl"))
    result = {}
    page = social[1] if social else fetched
    for value in direct + embedded:
        if not isinstance(value, str) or not value.strip():
            continue
        url = urljoin(fetched, value)
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
            continue
        if linked := social_page(url):
            platform, target = linked
            if platform == "telegram":
                continue
            asset = _media_asset(page, target, title, author, description, provider=platform, source_type="extractor")
        elif value in direct:
            asset = _media_asset(page, url, title, author, description, provider=social[0] if social else "web")
        else:
            continue
        result.setdefault(asset.identity, asset)
    return list(result.values())[:4]


def netscape_cookies(text: str) -> tuple[str, list[str]]:
    """Cookies in the Netscape cookies.txt format yt-dlp reads, and their domains.

    Accepts a cookies.txt file, the same file whose tabs became spaces when it was pasted into a
    secret, and the JSON list that browser cookie extensions export.
    """
    text = text.strip().lstrip("\ufeff")
    rows = []
    if text[:1] in "[{":
        data = json.loads(text)
        for item in data.get("cookies", []) if isinstance(data, dict) else data:
            domain = str(item["domain"])
            subdomains = "FALSE" if item.get("hostOnly") else "TRUE"
            expires = int(float(item.get("expirationDate") or item.get("expires") or 0))
            rows.append([domain, subdomains, str(item.get("path") or "/"),
                         "TRUE" if item.get("secure") else "FALSE", str(max(expires, 0)),
                         str(item["name"]), str(item.get("value", ""))])
    else:
        for line in text.splitlines():
            line = line.rstrip("\r")
            if not line.strip() or (line.startswith("#") and not line.startswith("#HttpOnly_")):
                continue
            fields = line.split("\t") if "\t" in line else line.split(None, 6)
            if len(fields) == 6:
                fields.append("")
            if len(fields) == 7:
                rows.append(fields)
    body = "# Netscape HTTP Cookie File\n" + "".join("\t".join(row) + "\n" for row in rows)
    return body, [row[0].removeprefix("#HttpOnly_").lstrip(".") for row in rows]


@cache
def _cookie_file() -> str | None:
    """Cookies for platforms that challenge data-centre IPs: a file path or the file's text."""
    if path := os.getenv("YTDLP_COOKIES_FILE", ""):
        return path if Path(path).is_file() else None
    if text := os.getenv("YTDLP_COOKIES", ""):
        try:
            body, domains = netscape_cookies(text)
        except (ValueError, KeyError, TypeError, AttributeError):
            LOGGER.warning("YTDLP_COOKIES не разобран: нужен cookies.txt (Netscape) или JSON-экспорт cookies")
            return None
        youtube = any(domain == "youtube.com" or domain.endswith(".youtube.com") for domain in domains)
        # Counts and domains only: cookie values never reach the log.
        LOGGER.info("YTDLP_COOKIES: %s cookies, youtube.com: %s", len(domains), "да" if youtube else "нет")
        if not domains:
            return None
        target = Path(gettempdir()) / f"ytdlp-cookies-{os.getpid()}.txt"
        target.touch(mode=0o600, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        return str(target)
    return None


def access_options() -> list[str]:
    options = []
    if cookies := _cookie_file():
        options += ["--cookies", cookies]
    if proxy := os.getenv("YTDLP_PROXY", ""):
        options += ["--proxy", proxy]
    return options


def _yt_dlp(*args: str, timeout: int) -> str:
    command = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-plugin-dirs", "--no-cache-dir",
               "--quiet", "--no-progress", "--socket-timeout", "10", "--retries", "1", "--no-playlist",
               "--js-runtimes", "node", *access_options(), *args]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PipelineError(f"yt-dlp: {type(exc).__name__}") from exc
    if result.returncode:
        lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
        message = ([line for line in lines if line.startswith("ERROR")] or lines or [""])[-1]
        detail = message.lower()
        reason = "source_unavailable"
        if any(word in detail for word in ("login", "sign in", "cookies", "private", "403", "bot")):
            reason = "access_restricted"
        elif "no module named" in detail:
            reason = "extractor_missing"
        if proxy := os.getenv("YTDLP_PROXY", ""):
            message = message.replace(proxy, "<proxy>")
        # yt-dlp's own words say whether cookies, the IP or the format failed.
        raise PipelineError(f"yt-dlp: {reason}: {message[:240]}" if message else f"yt-dlp: {reason}")
    return result.stdout


def _youtube_search(query: str, count: int = 8) -> list[dict]:
    output = _yt_dlp("--use-extractors", "youtube:search,youtube", "--flat-playlist", "--dump-single-json",
                     "--", f"ytsearch{count}:{query}", timeout=30)
    entries = json.loads(output).get("entries", [])
    return [{"url": f"https://www.youtube.com/watch?v={entry['id']}", "title": entry.get("title", ""),
             "description": entry.get("description") or "", "author": entry.get("channel") or ""}
            for entry in entries if entry and re.fullmatch(r"[A-Za-z0-9_-]{11}", entry.get("id", ""))]


def _brave_search(key: str, query: str, scope: str) -> list[dict]:
    try:
        response = httpx.get("https://api.search.brave.com/res/v1/web/search",
                             params={"q": f"{query} {scope}", "count": 4},
                             headers={"X-Subscription-Token": key, "Accept": "application/json"}, timeout=13)
        response.raise_for_status()
        results = response.json().get("web", {}).get("results", [])
    except (httpx.HTTPError, ValueError) as exc:
        code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        raise PipelineError(f"Brave Search: {code}") from exc
    return [{"url": hit["url"], "title": hit.get("title", ""), "description": hit.get("description", "")}
            for hit in results if isinstance(hit.get("url"), str)]


def discover(query: str, pages: list[str], cache: Path, settings: dict) -> tuple[list[Asset], list[str]]:
    key = os.getenv("BRAVE_SEARCH_API_KEY", "")
    issues = []
    found = {}
    # Resolve explicit brief links first. Search results get the same URL and extraction checks.
    seeds = [{"url": page} for page in dict.fromkeys(pages) if page]
    search_key = sha256(repr((query, bool(key), settings)).encode()).hexdigest()
    saved = cache / f"{search_key}.json"
    hits = []
    if not key:
        issues.append("no_brave_search_key")
    if saved.is_file() and time.time() - saved.stat().st_mtime < 86_400:
        hits = read_json(saved)
    elif query:
        with ThreadPoolExecutor(max_workers=5) as pool:
            if key:
                official = settings.get("official_domain", "gov.uz")
                scopes = ["site:youtube.com", "site:instagram.com", "site:t.me", f"site:{official}", "видео"]
                requests = [pool.submit(_brave_search, key, query, scope) for scope in scopes]
            else:
                requests = [pool.submit(_youtube_search, query)]
            lanes = []
            for request in requests:
                try:
                    lanes.append(request.result())
                except (PipelineError, ValueError) as exc:
                    issues.append(str(exc))
            for i in range(max(map(len, lanes), default=0)):
                hits.extend(lane[i] for lane in lanes if i < len(lane))
        if key and not hits:
            try:
                hits = _youtube_search(query)
            except (PipelineError, ValueError) as exc:
                issues.append(str(exc))
        if hits:
            write_json(saved, hits)

    limit = int(settings.get("max_candidates", 6))
    indexed = {hit["url"]: hit for hit in hits}
    candidates = [indexed.get(seed["url"], seed) for seed in seeds]
    candidates.extend(hit for url, hit in indexed.items() if url not in pages)
    with ThreadPoolExecutor(max_workers=4) as pool:
        # One blocked source must not stop the other providers.
        resolving = [pool.submit(media_from_page, hit["url"], title=hit.get("title", ""),
                                 description=hit.get("description", ""), author=hit.get("author", ""))
                     for hit in candidates[:max(limit * 2, len(seeds))]]
        for hit, future in zip(candidates, resolving):
            try:
                resolved = future.result()
                if not resolved and hit["url"] in pages:
                    issues.append(f"{urlsplit(hit['url']).hostname}: no_public_video")
                for asset in resolved:
                    found.setdefault(asset.identity, asset)
            except (PipelineError, ValueError, TypeError) as exc:
                issues.append(f"{urlsplit(hit['url']).hostname}: {exc}")
    return list(found.values()), list(dict.fromkeys(issues))


def acquire(asset: Asset, cache: Path, *, max_seconds: float = MAX_VIDEO_SECONDS,
            max_bytes: int = MAX_VIDEO_BYTES) -> Path:
    if asset.source_type == "file":
        path = download(asset.download, cache, ".web-video", max_bytes=max_bytes, redirects=4)
    else:
        social = social_page(asset.download)
        if not social or social[0] not in {"youtube", "instagram"}:
            raise PipelineError("Неизвестная публичная видеопубликация")
        platform, canonical = social
        validate_public_url(canonical)
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f"{asset.id}.web-video"
        if not path.is_file():
            with TemporaryDirectory(dir=cache) as directory:
                work = Path(directory)
                _yt_dlp("--use-extractors", platform, "--no-part", "--max-filesize", str(max_bytes),
                        "--match-filters", f"!is_live & duration <=? {int(max_seconds)}",
                        "-f", "bv[height<=1920]/b[height<=1920]", "-S", "res:1080,vcodec:h264,ext:mp4",
                        "--write-info-json", "-o", str(work / "source.%(ext)s"), "--", canonical,
                        # Residential proxies are often slower than 2 MB/s.
                        timeout=max(240, 120 + max_bytes // 1_000_000))
                result = next((f for f in work.glob("source.*") if f.suffix in {".mp4", ".mkv", ".webm"}
                               and f.stat().st_size <= max_bytes), None)
                if not result:
                    raise PipelineError("Источник не предоставил файл подходящего размера")
                if (info := work / "source.info.json").is_file():
                    data = read_json(info)
                    write_json(path.with_suffix(".json"), {field: str(data.get(field) or "")[:limit]
                               for field, limit in (("uploader", 160), ("title", 250), ("description", 550),
                                                    ("upload_date", 8))})
                shutil.move(result, path)
    with path.open("rb") as handle:
        signature = handle.read(12)
    if signature[4:8] != b"ftyp" and not signature.startswith(b"\x1a\x45\xdf\xa3"):
        raise PipelineError("Публичная ссылка не вернула MP4 или WebM")
    return path


def identified_asset(asset: Asset, path: Path) -> Asset:
    info = path.with_suffix(".json")
    if asset.source_type != "extractor" or not info.is_file():
        return asset
    data = read_json(info)
    uploaded = data.get("upload_date", "")
    published = f"Published {uploaded[:4]}-{uploaded[4:6]}-{uploaded[6:]}." if len(uploaded) == 8 else ""
    tags = " ".join(part for part in (asset.tags, data["title"], published, data["description"]) if part)
    return asset.model_copy(update={"tags": tags, "author": asset.author or data["uploader"]})
