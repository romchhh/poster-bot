from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Settings:
    data_dir: Path = Path("data")
    account: str = "default"          # ім'я сесії (не обов'язково логін)
    headless: bool = True
    proxy: str | None = None          # http://user:pass@host:port
    locale: str = "uk-UA"
    timezone: str = "Europe/Warsaw"

    # Обережні значення за замовчуванням, щоб не спалити акаунт
    min_delay: float = 20.0           # пауза між пошуками, сек
    max_delay: float = 45.0
    daily_limit: int = 200            # пошуків за ковзні 24 години
    scrolls: int = 5                  # максимум прокруток на один запит
    nav_timeout_ms: int = 45_000

    download_media: bool = True
    max_media_bytes: int = 15 * 1024 * 1024

    def __post_init__(self):
        self.data_dir = Path(self.data_dir)

    @property
    def session_file(self) -> Path:
        return self.data_dir / "sessions" / f"{self.account}.json"

    @property
    def db_file(self) -> Path:
        return self.data_dir / "threads.db"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"
