"""Налаштування пулу. Усі значення можна перевизначити при створенні NewsPool."""
from __future__ import annotations

from dataclasses import dataclass

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


@dataclass
class PoolSettings:
    # --- моніторинг ---
    poll_interval: float = 180.0          # сек між циклами (2–5 хв)
    poll_jitter: float = 20.0             # випадкове зміщення, щоб не бити по сайтах «годинником»
    max_age_hours: float = 6.0            # старіші за це записи ігноруються
    emit_on_first_run: bool = False       # False: перший запуск лише «запам'ятовує» поточну стрічку
    max_entries_per_feed: int = 60
    max_new_per_source_per_cycle: int = 15  # захист від «потопу» після простою
    # --- мережа ---
    concurrency: int = 8
    per_host_concurrency: int = 2
    per_host_delay: float = 0.7
    request_timeout: float = 20.0
    max_retries: int = 3
    backoff_base: float = 1.5
    max_download_bytes: int = 6_000_000
    user_agent: str = DEFAULT_UA
    # --- збір контенту ---
    min_text_chars: int = 400             # менше — вважаємо «частковим» (is_partial)
    min_partial_chars: int = 80           # менше — взагалі не віддаємо
    deliver_partial: bool = True
    max_images: int = 8
    max_videos: int = 2
    min_image_side: int = 200             # відсікаємо іконки/пікселі, якщо розмір відомий
    # --- дедуплікація ---
    dedup_window_hours: float = 48.0
    dup_candidates_for_judge: int = 3     # скільки найближчих кандидатів показати AI-судді
    uncertain_policy: str = "pass"        # що робити з «сумнівними», якщо судді немає: pass | drop
    # --- збереження ---
    retention_days: int = 14
    # --- відмовостійкість ---
    max_backoff: float = 3600.0           # максимум паузи для «мертвого» джерела
    autodiscovery_every: float = 3600.0
