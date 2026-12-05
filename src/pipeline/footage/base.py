"""Stock provider interface, bounded downloads, and filesystem cache."""

import logging
import time
from abc import ABC, abstractmethod
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin

import httpx
from pydantic import BaseModel

from ..files import PipelineError, read_json, write_json
from ..source import validate_public_url

LOGGER = logging.getLogger(__name__)


class Asset(BaseModel):
    provider: str
    id: str
    author: str = ""
    page: str
    download: str
    preview: str = ""
    license_url: str
    kind: str = "video"
    duration: float = 0
    width: int = 0
    height: int = 0
    tags: str = ""
    source_type: str | None = None

    @property
    def identity(self) -> str:
        return f"{self.provider}:{self.id}"

    def credit(self) -> dict[str, str]:
        return self.model_dump(include={"provider", "id", "author", "page", "license_url"})


class StockProvider(ABC):
    name: str
    license_url: str
    requires_key = True

    def __init__(self, key: str, cache: Path) -> None:
        self.key = key
        self.cache = cache
        cache.mkdir(parents=True, exist_ok=True)

    @abstractmethod
    def fetch(self, query: str, *, photo: bool) -> list[Asset]:
        pass

    def search(self, query: str, *, photo: bool = False) -> list[Asset]:
        digest = sha256(f"{self.name}:{photo}:{query.lower()}".encode()).hexdigest()
        saved = self.cache / f"{digest}.json"
        if saved.is_file() and time.time() - saved.stat().st_mtime < 86400:
            return [Asset.model_validate(item) for item in read_json(saved)]
        items = self.fetch(query, photo=photo)
        write_json(saved, [item.model_dump() for item in items])
        return items

    def request(self, url: str, *, headers=None, params=None) -> dict:
        for attempt in range(3):
            try:
                response = httpx.get(url, headers=headers, params=params, timeout=20)
                if remaining := response.headers.get("X-RateLimit-Remaining"):
                    LOGGER.info("%s: остаток запросов %s", self.name, remaining)
                if response.status_code == 429 and attempt < 2:
                    retry = response.headers.get("retry-after", "")
                    time.sleep(min(12, int(retry)) if retry.isdigit() else 2 ** attempt)
                    continue
                if response.status_code >= 400:
                    raise PipelineError(f"{self.name}: HTTP {response.status_code}")
                return response.json()
            except (ValueError, httpx.RequestError) as exc:
                raise PipelineError(f"{self.name}: {type(exc).__name__}") from exc
        raise PipelineError(f"{self.name}: исчерпан лимит запросов")


def download(url: str, cache: Path, suffix: str, *, max_bytes: int = 100_000_000,
             redirects: int = 0) -> Path:
    digest = sha256(url.encode()).hexdigest()
    cache.mkdir(parents=True, exist_ok=True)
    stored = cache / f"{digest}{suffix}"
    if stored.is_file():
        return stored
    headers = {"User-Agent": "SonnetStockPipeline/1.0 (media retrieval)"}
    try:
        for hop in range(redirects + 1):
            validate_public_url(url)
            with httpx.stream("GET", url, timeout=35, follow_redirects=False, headers=headers) as response:
                if hop < redirects and response.is_redirect and response.headers.get("location"):
                    url = urljoin(url, response.headers["location"])
                    continue
                response.raise_for_status()
                length = response.headers.get("content-length", "")
                if length.isdigit() and int(length) > max_bytes:
                    raise PipelineError("Медиафайл превышает допустимый размер")
                with NamedTemporaryFile(dir=cache, delete=False) as handle:
                    temporary = Path(handle.name)
                    try:
                        total = 0
                        for block in response.iter_bytes():
                            total += len(block)
                            if total > max_bytes:
                                raise PipelineError("Медиафайл превышает допустимый размер")
                            handle.write(block)
                        if not total:
                            raise PipelineError("Источник вернул пустой медиафайл")
                        handle.close()
                        temporary.replace(stored)
                    finally:
                        temporary.unlink(missing_ok=True)
                return stored
    except httpx.HTTPStatusError as exc:
        raise PipelineError(f"Недоступен медиафайл (HTTP {exc.response.status_code})") from exc
    except httpx.HTTPError as exc:
        raise PipelineError(f"Недоступен медиафайл ({type(exc).__name__})") from exc
    raise PipelineError("Не удалось получить медиафайл")


def resolution_order(width: int, height: int) -> tuple[int, int, int]:
    return (min(width, height) >= 1080, height >= width, width * height)
