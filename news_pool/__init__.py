"""news_pool — єдиний RSS-агрегатор новин із повним текстом, медіа та крос-джерельною дедуплікацією."""
from .dedup import DuplicateJudge, build_judge_prompt, make_llm_judge, parse_verdict
from .models import Article, MediaItem
from .service import NewsPool
from .settings import PoolSettings
from .sources import FeedSpec, Source, SOURCES, SOURCES_BY_ID, default_sources

__all__ = [
    "NewsPool", "PoolSettings", "Article", "MediaItem", "Source", "FeedSpec", "SOURCES",
    "SOURCES_BY_ID", "default_sources", "DuplicateJudge", "make_llm_judge",
    "build_judge_prompt", "parse_verdict",
]
__version__ = "1.0.0"
