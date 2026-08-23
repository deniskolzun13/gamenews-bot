"""Модели данных для медиа-ассетов (спека п. 31, 38).

Каждый выбранный asset хранит полную metadata: источник, URL, права,
тайтл, длительность, разрешение, локальный путь.
"""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class MediaAsset:
    asset_id: str
    news_id: Optional[int] = None
    scene_id: Optional[int] = None
    source: str = ""          # youtube | steam | local | fallback
    source_type: str = "video"  # video | image
    source_url: str = ""
    title: str = ""
    publisher: str = ""        # author/channel/studio
    channel_name: str = ""
    duration: float = 0.0
    width: int = 0
    height: int = 0
    local_path: str = ""
    retrieved_at: str = ""
    license: str = ""
    official: bool = False
    quality: float = 0.0       # рейтинг кандидата (п. 37)
    keywords: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "asset_id": self.asset_id,
            "news_id": self.news_id,
            "scene_id": self.scene_id,
            "source": self.source,
            "source_type": self.source_type,
            "source_url": self.source_url,
            "title": self.title,
            "publisher": self.publisher,
            "channel_name": self.channel_name,
            "duration": self.duration,
            "resolution": f"{self.width}x{self.height}",
            "local_path": self.local_path,
            "retrieved_at": self.retrieved_at,
            "license": self.license,
            "official": self.official,
            "quality": self.quality,
            "keywords": self.keywords,
        }


@dataclass
class GameEntity:
    is_game_news: bool = False
    game_name: str = ""
    publisher: str = ""
    developer: str = ""
    platform: str = ""
    steam_app_id: Optional[int] = None
    preferred_source: str = "local"


@dataclass
class SourcePlan:
    news_id: Optional[int] = None
    preferred_source: str = "local"
    fallback_sources: list[str] = field(default_factory=lambda: ["local"])
    game: Optional[GameEntity] = None
    keywords: list[str] = field(default_factory=list)
    visual_queries: list[str] = field(default_factory=list)


__all__ = ["MediaAsset", "GameEntity", "SourcePlan"]