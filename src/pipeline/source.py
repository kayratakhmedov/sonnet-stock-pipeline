"""Extract readable text from public source pages."""

import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from readability import Document

from .files import PipelineError

MAX_PAGE_BYTES = 2_000_000


def validate_public_url(url: str) -> None:
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.port not in {80, 443, None}
        ):
            raise ValueError("unexpected URL")
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise ValueError("non-public address")
    except (OSError, ValueError) as exc:
        raise PipelineError("Источник должен быть публичной страницей HTTP(S)") from exc


def read_public_html(url: str) -> tuple[str, str]:
    try:
        with httpx.Client(timeout=20, headers={"User-Agent": "SonnetStockPipeline/0.1"}) as client:
            for _ in range(6):
                validate_public_url(url)
                with client.stream("GET", url) as response:
                    if response.is_redirect and response.headers.get("location"):
                        url = urljoin(url, response.headers["location"])
                        continue
                    response.raise_for_status()
                    if "html" not in response.headers.get("content-type", "").lower():
                        raise PipelineError("Ожидается источник в формате HTML")
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > MAX_PAGE_BYTES:
                            raise PipelineError("Страница источника превышает 2 МБ")
                    encoding = response.encoding or "utf-8"
                    break
            else:
                raise PipelineError("Слишком много переадресаций у источника")
    except httpx.HTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        reason = f"HTTP {status}" if status else type(exc).__name__
        raise PipelineError(f"Источник недоступен ({reason})") from exc

    return url, bytes(content).decode(encoding, errors="replace")


def read_article(url: str) -> dict[str, str]:
    url, html = read_public_html(url)
    document = Document(html)
    body = BeautifulSoup(document.summary(html_partial=True), "html.parser")
    for item in body(["script", "style", "nav", "noscript"]):
        item.decompose()
    text = " ".join(body.stripped_strings)
    if len(text) < 180:
        raise PipelineError("На странице слишком мало основного текста")
    return {"url": url, "title": document.short_title(), "text": text[:22_000]}
