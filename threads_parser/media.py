"""Завантаження фото. Посилання Meta CDN тимчасові, тому качаємо одразу."""
import logging
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .config import Settings
from .models import Post

log = logging.getLogger(__name__)
CDN_SUFFIXES = (".cdninstagram.com", ".fbcdn.net", ".fbsbx.com")
EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


def is_cdn_url(url: str) -> bool:
    u = urlparse(url)
    return u.scheme == "https" and (u.hostname or "").endswith(CDN_SUFFIXES)


class MediaDownloader:
    def __init__(self, settings: Settings):
        self.s = settings
        self.client = httpx.AsyncClient(timeout=30, proxy=settings.proxy)

    async def download(self, post: Post) -> None:
        folder: Path = self.s.media_dir / "".join(c for c in post.id if c.isalnum())
        for i, media in enumerate(post.media):
            if not is_cdn_url(media.url):
                continue
            try:
                async with self.client.stream("GET", media.url) as r:
                    r.raise_for_status()
                    ext = EXT.get(r.headers.get("content-type", "").split(";")[0])
                    if not ext:
                        continue
                    data = bytearray()
                    async for chunk in r.aiter_bytes():
                        data += chunk
                        if len(data) > self.s.max_media_bytes:
                            raise ValueError("файл завеликий")
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f"{i}{ext}"
                path.write_bytes(data)
                media.local_path = str(path)
            except (httpx.HTTPError, ValueError, OSError) as e:
                log.warning("Не вдалося скачати фото поста %s: %s", post.id, e)

    async def close(self) -> None:
        await self.client.aclose()
