"""Определение игровых сущностей и планирование источника медиа (спека п. 32-34).

GameEntityDetector: новость относится к конкретной игре?
MediaSourcePlanner: выбирает предпочтительный источник видеоряда.
"""

import logging

from llm_ollama import OllamaClient
from media.models import GameEntity, SourcePlan

logger = logging.getLogger("media")

_GAME_DETECT_PROMPT = (
    "Определи, относится ли новость к конкретной видеоигре. "
    "Верни строго JSON без пояснений: "
    '{"is_game_news": bool, "game_name": "название игры или пусто", '
    '"publisher": "издатель или пусто", "developer": "разработчик или пусто", '
    '"platform": "платформа или пусто", "preferred_source": "steam" если это игровая '
    'новость, иначе "youtube"}.'
)


class GameEntityDetector:
    """Определяет игру по тексту новости через локальную LLM."""

    def __init__(self, ollama: OllamaClient) -> None:
        self._ollama = ollama

    async def detect(self, title: str, description: str = "") -> GameEntity:
        text = f"Заголовок: {title}\nОписание: {(description or '')[:1200]}"
        try:
            model = await self._ollama.check()
            raw = await self._ollama.generate_json(
                model, text, _GAME_DETECT_PROMPT, temperature=0.0, num_ctx=2048
            )
        except Exception as exc:
            logger.warning("Ошибка детекта игры (%s) — считаю не игровой", exc)
            return GameEntity()

        is_game = bool(raw.get("is_game_news"))
        game_name = str(raw.get("game_name") or "").strip()
        if is_game and not game_name:
            is_game = False
        preferred = "steam" if is_game else "youtube"
        if str(raw.get("preferred_source") or "").strip().lower() == "youtube":
            preferred = "youtube"
        return GameEntity(
            is_game_news=is_game,
            game_name=game_name,
            publisher=str(raw.get("publisher") or "").strip(),
            developer=str(raw.get("developer") or "").strip(),
            platform=str(raw.get("platform") or "").strip(),
            preferred_source=preferred,
        )


class MediaSourcePlanner:
    """Планирует источник видеоряда: steam / youtube / local / fallback."""

    def __init__(self, video_source: str = "auto", steam_enabled: bool = True,
                 youtube_enabled: bool = True) -> None:
        self.video_source = (video_source or "auto").strip().lower()
        self.steam_enabled = steam_enabled
        self.youtube_enabled = youtube_enabled

    def plan(self, news_id: int | None, game: GameEntity | None = None,
             keywords: list[str] | None = None,
             visual_queries: list[str] | None = None) -> SourcePlan:
        keywords = keywords or []
        visual_queries = visual_queries or []
        game = game or GameEntity()

        if self.video_source != "auto":
            # Принудительный источник из конфигурации
            return SourcePlan(
                news_id=news_id, game=game, keywords=keywords,
                visual_queries=visual_queries,
                preferred_source=self.video_source,
                fallback_sources=["local", "fallback"],
            )

        # AUTO стратегия (спека п. 28)
        if game.is_game_news and self.steam_enabled:
            preferred = "steam"
            fallback = ["steamgriddb"] + (["youtube"] if self.youtube_enabled else []) + ["local", "fallback"]
        elif game.is_game_news or (keywords and self.youtube_enabled):
            preferred = "youtube"
            fallback = ["steamgriddb", "local", "fallback"]
        else:
            preferred = "local"
            fallback = ["fallback"]

        return SourcePlan(
            news_id=news_id, game=game, keywords=keywords,
            visual_queries=visual_queries,
            preferred_source=preferred,
            fallback_sources=fallback,
        )


def rank_candidates(assets: list, plan: SourcePlan) -> list:
    """Ранжирует кандидатов по релевантности/официальности/качеству (спека п. 37)."""
    scored = []
    for a in assets:
        score = a.quality
        if a.official:
            score += 2.0
        # Соответствие по игре
        if plan.game and plan.game.game_name:
            g = plan.game.game_name.lower()
            if g in (a.title or "").lower():
                score += 1.5
        # Ориентация: вертикальное видео предпочтительно для Reels/Shorts
        if a.width and a.height and a.height >= a.width:
            score += 0.5
        scored.append((score, a))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [a for _, a in scored]


__all__ = ["GameEntityDetector", "MediaSourcePlanner", "rank_candidates"]