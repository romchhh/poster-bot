from dataclasses import asdict, dataclass, field
from datetime import datetime


@dataclass
class Author:
    username: str
    id: str | None = None
    full_name: str | None = None
    is_verified: bool = False
    avatar_url: str | None = None


@dataclass
class Media:
    url: str
    kind: str = "image"          # image | video_thumbnail | link_preview
    width: int | None = None
    height: int | None = None
    local_path: str | None = None


@dataclass
class Post:
    id: str
    code: str | None
    url: str
    text: str
    author: Author
    published_at: datetime | None = None
    media: list[Media] = field(default_factory=list)
    likes: int = 0
    replies: int = 0
    reposts: int = 0
    quotes: int = 0
    link_url: str | None = None
    link_title: str | None = None
    is_reply: bool = False
    query: str | None = None

    def to_dict(self) -> dict:
        data = asdict(self)
        data["published_at"] = self.published_at.isoformat() if self.published_at else None
        return data
