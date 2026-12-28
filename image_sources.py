"""Shared trusted Steam preview-image helpers for thumbnails and downloads."""

from __future__ import annotations

import time
from urllib.parse import urlparse, urlunparse
from urllib.request import Request, urlopen

PREVIEW_MAX_BYTES = 16 * 1024 * 1024
PREVIEW_TIMEOUT = 6
TRUSTED_IMAGE_HOSTS = ("steamusercontent.com", "steamstatic.com", "steampowered.com", "akamaihd.net")
USER_AGENT = "L4D2ModDeck/1.9 (local thumbnail cache)"


def image_suffix(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ""


def trusted_preview_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(host == suffix or host.endswith("." + suffix) for suffix in TRUSTED_IMAGE_HOSTS)


def preview_download_urls(url: str) -> list[str]:
    """Try Steam's accessible CDN mirror before the original image host."""
    parsed = urlparse(url)
    urls = [url]
    if (parsed.scheme == "https" and (parsed.hostname or "").lower() == "images.steamusercontent.com"
            and parsed.path.startswith("/ugc/")):
        urls.insert(0, urlunparse(parsed._replace(netloc="cdn.steamusercontent.com")))
    return urls


def fetch_image(url: str, *, timeout: float = PREVIEW_TIMEOUT,
                max_bytes: int = PREVIEW_MAX_BYTES) -> tuple[bytes, str] | None:
    """Fetch a trusted preview image, returning ``(data, working_url)`` or ``None``."""
    if not trusted_preview_url(url):
        return None
    for candidate in preview_download_urls(url):
        started = time.monotonic()
        try:
            request = Request(candidate, headers={
                "User-Agent": USER_AGENT,
                "Accept": "image/jpeg,image/png,image/gif,image/webp;q=0.9,image/*;q=0.5",
            })
            with urlopen(request, timeout=float(timeout)) as response:
                reader = getattr(response, "read1", response.read)
                chunks: list[bytes] = []
                total = 0
                while True:
                    if time.monotonic() - started > timeout:
                        raise TimeoutError("预览图下载超时")
                    chunk = reader(min(65536, max_bytes + 1 - total))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("预览图超过大小上限")
                data = b"".join(chunks)
        except Exception:
            continue
        if data and len(data) <= max_bytes and image_suffix(data):
            return data, candidate
    return None
