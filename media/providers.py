"""Медиа-провайдеры: Steam, YouTube, Local, Fallback (спека п. 27-31, 36, 39).

Источник определяет MediaSourcePlanner. Провайдеры ищут только разрешённые
материалы (официальные каналы/страницы), не обходя DRM и платные ограничения.
Кеш полученных ассетов — data/cache/media/<source>/
"""

import hashlib
import json
import logging
import random
import re
import shutil
import time
from pathlib import Path

import httpx

from media.models import GameEntity, MediaAsset, SourcePlan

logger = logging.getLogger("media")

_CACHE_ENABLED = True
_CACHE_DIR = Path("data/cache/media")

# Категории fallback-медиа (спека п. 40)
_FALLBACK_CATEGORIES = ("technology", "gaming", "ai", "business", "science", "generic")

_STEAM_API = "https://api.steampowered.com"
_STEAM_STORE = "https://store.steampowered.com/api"
_YOUTUBE_API = "https://www.googleapis.com/youtube/v3"


def _cache_key(source: str, ident: str) -> str:
    return hashlib.sha256(f"{source}:{ident}".encode()).hexdigest()[:16]


def _cache_load(source: str, key: str) -> list[dict] | None:
    if not _CACHE_ENABLED:
        return None
    path = _CACHE_DIR / source / f"{key}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _cache_save(source: str, key: str, data: list[dict]) -> None:
    if not _CACHE_ENABLED:
        return
    path = _CACHE_DIR / source / f"{key}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _from_dict(d: dict) -> MediaAsset:
    """Восстанавливает MediaAsset из словаря (совместимо с to_dict)."""
    data = dict(d)
    res = data.pop("resolution", None)
    if res:
        try:
            w, h = res.split("x")
            data.setdefault("width", int(w))
            data.setdefault("height", int(h))
        except (ValueError, TypeError):
            pass
    return MediaAsset(**data)


class VideoProvider:
    name = "base"

    def search(self, plan: SourcePlan) -> list[MediaAsset]:
        raise NotImplementedError


class SteamMediaProvider(VideoProvider):
    """Официальные материалы игры: screenshots, capsule images, movie/trailer."""

    name = "steam"

    def __init__(self, api_key: str = "", base_url: str = None,
                 http_client: httpx.AsyncClient | None = None) -> None:
        self.api_key = api_key
        self.base_url = base_url or _STEAM_STORE
        self._client = http_client or httpx.AsyncClient(timeout=30)

    async def _find_appid(self, game_name: str) -> int | None:
        """Ищет Steam App ID по названию игры.

        Приоритет: store search (без ключа) -> GetAppList (по ключу).
        """
        if not game_name:
            return None
        name_low = game_name.lower()

        # Store search не требует API-ключа
        try:
            resp = await self._client.get(
                f"{self.base_url}/storesearch/",
                params={"term": game_name, "l": "russian", "cc": "ru"},
            )
            resp.raise_for_status()
            for item in resp.json().get("items", []):
                if item.get("type") == "app" and item.get("name", "").lower() == name_low:
                    return int(item["id"])
            for item in resp.json().get("items", []):
                if item.get("type") == "app" and name_low in item.get("name", "").lower():
                    return int(item["id"])
        except (httpx.HTTPError, json.JSONDecodeError, KeyError):
            pass

        # Fallback: GetAppList (нужен ключ)
        if not self.api_key:
            return None
        try:
            url = f"{_STEAM_API}/ISteamApps/GetAppList/v2/?key={self.api_key}"
            resp = await self._client.get(url)
            resp.raise_for_status()
            apps = resp.json().get("applist", {}).get("apps", [])
        except (httpx.HTTPError, json.JSONDecodeError):
            return None
        for app in apps:
            if app.get("name", "").lower() == name_low:
                return int(app["appid"])
        for app in apps:
            if name_low in app.get("name", "").lower():
                return int(app["appid"])
        return None

    async def _fetch_appdetails(self, appid: int) -> dict | None:
        url = f"{self.base_url}/appdetails?appids={appid}&l=russian"
        try:
            resp = await self._client.get(url)
            resp.raise_for_status()
            data = resp.json().get(str(appid), {})
            if data.get("success"):
                return data["data"]
        except (httpx.HTTPError, json.JSONDecodeError):
            pass
        return None

    async def search(self, plan: SourcePlan) -> list[MediaAsset]:
        game = plan.game
        if not game or not game.is_game_news or not game.game_name:
            return []
        appid = game.steam_app_id or await self._find_appid(game.game_name)
        if not appid:
            return []
        game.steam_app_id = appid

        cache = _cache_load(self.name, f"app_{appid}")
        if cache is not None:
            return [_from_dict(c) for c in cache]

        details = await self._fetch_appdetails(appid)
        if not details:
            return []

        assets: list[MediaAsset] = []
        name = details.get("name", game.game_name)
        publisher = (details.get("publishers") or [""])[0]
        official = True

        # Capsule image
        header = details.get("header_image")
        if header:
            assets.append(MediaAsset(
                asset_id=f"steam_capsule_{appid}",
                news_id=plan.news_id,
                source=self.name, source_type="image",
                source_url=header, title=name, publisher=publisher,
                channel_name="Steam", width=460, height=215,
                official=official, quality=0.9,
            ))

        # Screenshots
        for i, shot in enumerate(details.get("screenshots", [])[:5]):
            img = shot.get("path_full")
            if not img:
                continue
            assets.append(MediaAsset(
                asset_id=f"steam_shot_{appid}_{i}",
                news_id=plan.news_id,
                source=self.name, source_type="image",
                source_url=img, title=f"{name} — скриншот {i + 1}",
                publisher=publisher, channel_name="Steam",
                width=shot.get("width", 1920), height=shot.get("height", 1080),
                official=official, quality=0.85 - i * 0.05,
            ))

        # Movie/trailer metadata (новый формат: dash_h264 / hls_h264 / dash_av1)
        for i, mov in enumerate(details.get("movies", [])[:3]):
            mp4 = (
                mov.get("hls_h264")
                or mov.get("dash_h264")
                or mov.get("dash_av1")
            )
            if not mp4:
                continue
            assets.append(MediaAsset(
                asset_id=f"steam_movie_{appid}_{i}",
                news_id=plan.news_id,
                source=self.name, source_type="video",
                source_url=mp4, title=mov.get("name", f"{name} — трейлер {i + 1}"),
                publisher=publisher, channel_name="Steam",
                official=official, quality=1.0,
            ))

        _cache_save(self.name, f"app_{appid}", [a.to_dict() for a in assets])
        return assets

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()


class YouTubeVideoProvider(VideoProvider):
    """Поиск официальных видео через YouTube Data API v3."""

    name = "youtube"

    def __init__(self, api_key: str = "", http_client: httpx.AsyncClient | None = None) -> None:
        self.api_key = api_key
        self._client = http_client or httpx.AsyncClient(timeout=30)

    _BAD_TITLE_MARKERS = (
        "reaction", "react", "facecam", "stream", "streamer", "walkthrough",
        "longplay", "podcast", "обзор", "реакция", "стрим", "летсплей",
        "прохождение", "серия", "эпизод", "vtuber", "cam", "cutscenes"
    )

    _OFFICIAL_CHANNELS = (
        "playstation", "xbox", "ign", "gamespot", "gameplay", "rockstar",
        "ubisoft", "bethesda", "nintendo", "bandai namco", "ea", "electronic arts",
        "cd projekt", "insomniac", "capcom", "blizzard", "valve", "focus entertainment",
        "devolver digital", "square enix", "sega", "konami", "gematsu"
    )

    async def _search(self, query: str, max_results: int = 5) -> list[MediaAsset]:
        if not self.api_key:
            return []
        params = {
            "part": "snippet", "q": query, "type": "video",
            "videoDefinition": "high", "videoDimension": "2d",
            "maxResults": max_results, "key": self.api_key,
        }
        try:
            resp = await self._client.get(f"{_YOUTUBE_API}/search", params=params)
            resp.raise_for_status()
            items = resp.json().get("items", [])
        except (httpx.HTTPError, json.JSONDecodeError):
            return []
        assets = []
        for it in items:
            sn = it.get("snippet", {})
            vid = it.get("id", {}).get("videoId", "")
            if not vid:
                continue
            title = sn.get("title", "")
            title_low = title.lower()

            # Фильтр мусора: отсекаем летсплеи, стримы и веб-камеры
            if any(bad in title_low for bad in self._BAD_TITLE_MARKERS):
                continue

            official = self._is_official_channel(sn.get("channelTitle", ""), query)
            quality_score = 1.0 if official else (0.85 if "4k" in title_low or "trailer" in title_low else 0.7)

            assets.append(MediaAsset(
                asset_id=f"yt_{vid}",
                source=self.name, source_type="video",
                source_url=f"https://www.youtube.com/watch?v={vid}",
                title=title,
                publisher=sn.get("channelTitle", ""),
                channel_name=sn.get("channelTitle", ""),
                retrieved_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
                official=official,
                quality=quality_score,
                keywords=query.split(),
            ))
        return assets

    @classmethod
    def _is_official_channel(cls, channel: str, query: str) -> bool:
        """Эвристика: официальный канал разработчика/игры или авторитетное медиа."""
        channel_low = channel.lower()
        if any(brand in channel_low for brand in cls._OFFICIAL_CHANNELS):
            return True
        query_low = query.lower()
        words = re.split(r"[^a-zа-я0-9]+", query_low)
        for w in words:
            if w and len(w) > 2 and w in channel_low:
                return True
        return any(marker in channel_low for marker in (
            "official", "developer", "publisher", "studio", "games", "software"
        ))

    async def search(self, plan: SourcePlan) -> list[MediaAsset]:
        """Строит умные поисковые запросы (4K 60FPS / No HUD / Cinematic)."""
        game = plan.game
        queries = list(plan.visual_queries)
        if game and game.game_name:
            queries.insert(0, f"{game.game_name} official 4k gameplay trailer")
            queries.insert(1, f"{game.game_name} 4k 60fps no commentary gameplay")
            queries.insert(2, f"{game.game_name} reveal trailer")
        if plan.keywords:
            queries.append(" ".join(plan.keywords[:4]) + " gameplay 4k")

        seen: set[str] = set()
        results: list[MediaAsset] = []
        for q in queries[:4]:
            cache = _cache_load(self.name, _cache_key("query", q))
            items = [_from_dict(c) for c in cache] if cache is not None else await self._search(q)
            if cache is None:
                _cache_save(self.name, _cache_key("query", q), [a.to_dict() for a in items])
            for a in items:
                if a.asset_id in seen:
                    continue
                seen.add(a.asset_id)
                a.news_id = plan.news_id
                results.append(a)
        return results

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()


class SteamGridDBMediaProvider(VideoProvider):
    """Поиск официальных вертикальных 600x900 HD-постеров через SteamGridDB API."""

    name = "steamgriddb"

    def __init__(self, api_key: str = "", http_client: httpx.AsyncClient | None = None) -> None:
        self.api_key = api_key
        self._client = http_client or httpx.AsyncClient(timeout=20)

    async def search(self, plan: SourcePlan) -> list[MediaAsset]:
        game = plan.game
        if not self.api_key or not game or not game.game_name:
            return []

        game_name = game.game_name
        cache = _cache_load(self.name, _cache_key("sgdb", game_name))
        if cache is not None:
            return [_from_dict(c) for c in cache]

        headers = {"Authorization": f"Bearer {self.api_key}"}
        assets: list[MediaAsset] = []
        try:
            import urllib.parse
            url_search = f"https://www.steamgriddb.com/api/v2/search/autocomplete/{urllib.parse.quote(game_name)}"
            resp = await self._client.get(url_search, headers=headers)
            if resp.status_code == 200:
                data = resp.json().get("data", [])
                if data:
                    game_id = data[0].get("id")
                    url_grids = f"https://www.steamgriddb.com/api/v2/grids/game/{game_id}?dimensions=600x900,920x430"
                    resp_grids = await self._client.get(url_grids, headers=headers)
                    if resp_grids.status_code == 200:
                        grids = resp_grids.json().get("data", [])
                        for i, g in enumerate(grids[:3]):
                            img_url = g.get("url")
                            if img_url:
                                assets.append(MediaAsset(
                                    asset_id=f"sgdb_{game_id}_{i}",
                                    news_id=plan.news_id,
                                    source=self.name, source_type="image",
                                    source_url=img_url,
                                    title=f"{game_name} — постер {i+1}",
                                    publisher="SteamGridDB",
                                    width=g.get("width", 600),
                                    height=g.get("height", 900),
                                    official=True, quality=0.95 - i * 0.05,
                                ))
        except Exception as exc:
            logger.warning("SteamGridDB ошибка поиска: %s", exc)

        _cache_save(self.name, _cache_key("sgdb", game_name), [a.to_dict() for a in assets])
        return assets

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()


class LocalVideoProvider(VideoProvider):
    """Локальные видео-материалы из LOCAL_MEDIA_DIR (спека п. 40)."""

    name = "local"

    def __init__(self, media_dir: str = "data/media") -> None:
        self.media_dir = Path(media_dir)

    def _iter_files(self, category: str | None = None):
        base = self.media_dir
        if category:
            base = base / category
        return sorted(p for p in base.rglob("*")
                      if p.suffix.lower() in (".mp4", ".webm", ".mov", ".mkv"))

    async def search(self, plan: SourcePlan) -> list[MediaAsset]:
        assets = []
        for i, p in enumerate(self._iter_files()):
            assets.append(MediaAsset(
                asset_id=f"local_{i}",
                news_id=plan.news_id,
                source=self.name, source_type="video",
                source_url=str(p), title=p.stem,
                local_path=str(p), official=False, quality=0.5,
                keywords=[p.stem],
            ))
        return assets


class FallbackVideoProvider(VideoProvider):
    """Фолбэк-медиа по категориям (спека п. 40)."""

    name = "fallback"

    def __init__(self, fallback_dir: str = "data/media/fallback") -> None:
        self.fallback_dir = Path(fallback_dir)

    async def search(self, plan: SourcePlan) -> list[MediaAsset]:
        category = self._pick_category(plan)
        base = self.fallback_dir / category
        files = sorted(p for p in base.rglob("*")
                       if p.suffix.lower() in (".mp4", ".webm", ".mov", ".mkv"))
        assets = []
        for i, p in enumerate(files):
            assets.append(MediaAsset(
                asset_id=f"fallback_{category}_{i}",
                news_id=plan.news_id,
                source=self.name, source_type="video",
                source_url=str(p), title=p.stem,
                local_path=str(p), official=False, quality=0.4,
                keywords=[category],
            ))
        return assets

    @staticmethod
    def _pick_category(plan: SourcePlan) -> str:
        text = " ".join(plan.keywords) + " " + ((plan.game.game_name or "") if plan.game else "")
        text_low = text.lower()
        for cat in _FALLBACK_CATEGORIES:
            if cat in text_low:
                return cat
        return "gaming"


def build_providers(cfg) -> dict[str, VideoProvider]:
    """Собирает доступные провайдеры по конфигурации."""
    providers: dict[str, VideoProvider] = {}
    if cfg.steam_enabled:
        providers["steam"] = SteamMediaProvider(api_key=cfg.steam_api_key)
    if getattr(cfg, "steamgriddb_api_key", None):
        providers["steamgriddb"] = SteamGridDBMediaProvider(api_key=cfg.steamgriddb_api_key)
    if cfg.youtube_enabled and cfg.youtube_api_key:
        providers["youtube"] = YouTubeVideoProvider(api_key=cfg.youtube_api_key)
    providers["local"] = LocalVideoProvider(cfg.local_media_dir)
    providers["fallback"] = FallbackVideoProvider(cfg.fallback_media_dir)
    return providers


__all__ = [
    "VideoProvider", "SteamMediaProvider", "YouTubeVideoProvider",
    "LocalVideoProvider", "FallbackVideoProvider", "build_providers",
]