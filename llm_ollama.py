"""LLM клиенты с поддержкой множественных провайдеров и circuit breaker.

Архитектура:
- LLMProvider: базовый абстрактный интерфейс
- OllamaProvider: локальный Ollama (основной)
- OpenAICompatibleProvider: любой OpenAI-совместимый API (fallback)
- LLMClient: высокоуровневый клиент с circuit breaker и авто-фолбэком

Circuit breaker для локального Ollama:
- После K подряд неудач — переходит в OPEN на M минут
- В состоянии OPEN запросы сразу идут к fallback провайдеру
- Логирование и уведомление владельца при смене провайдера
"""

import asyncio
import json
import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Optional

import httpx

log = logging.getLogger("ollama")


class ProviderType(Enum):
    OLLAMA = "ollama"
    OPENAI_COMPATIBLE = "openai_compatible"


class LLMError(Exception):
    pass


# Backward compatibility
OllamaError = LLMError


class ProviderUnavailable(LLMError):
    pass


class ModelNotFound(LLMError):
    pass


class CircuitBreakerOpen(LLMError):
    pass


class CircuitBreaker:
    """Circuit breaker для LLM провайдера.

    States: CLOSED (normal) -> OPEN (failing) -> HALF_OPEN (testing)
    """

    def __init__(
        self,
        failure_threshold: int = 3,
        recovery_timeout: float = 300.0,  # 5 минут
        half_open_max_calls: int = 1,
    ):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.half_open_max_calls = half_open_max_calls

        self._state = "CLOSED"
        self._failure_count = 0
        self._last_failure_time: float = 0
        self._half_open_calls = 0
        self._lock = asyncio.Lock()

    @property
    def state(self) -> str:
        return self._state

    def record_success(self) -> None:
        if self._state == "HALF_OPEN":
            self._half_open_calls += 1
            if self._half_open_calls >= self.half_open_max_calls:
                self._state = "CLOSED"
                self._failure_count = 0
                self._half_open_calls = 0
                log.info("Circuit breaker: HALF_OPEN -> CLOSED (recovered)")
        elif self._state == "CLOSED":
            self._failure_count = 0

    def record_failure(self) -> None:
        self._failure_count += 1
        self._last_failure_time = time.time()

        if self._state == "CLOSED" and self._failure_count >= self.failure_threshold:
            self._state = "OPEN"
            log.warning(
                "Circuit breaker: CLOSED -> OPEN после %d подряд неудач",
                self.failure_threshold,
            )
        elif self._state == "HALF_OPEN":
            self._state = "OPEN"
            self._half_open_calls = 0
            log.warning("Circuit breaker: HALF_OPEN -> OPEN (тестовая неудача)")

    def can_execute(self) -> bool:
        if self._state == "CLOSED":
            return True
        if self._state == "OPEN":
            if time.time() - self._last_failure_time >= self.recovery_timeout:
                self._state = "HALF_OPEN"
                self._half_open_calls = 0
                log.info("Circuit breaker: OPEN -> HALF_OPEN (таймаут восстановления)")
                return True
            return False
        # HALF_OPEN
        return self._half_open_calls < self.half_open_max_calls


class LLMProvider(ABC):
    """Базовый интерфейс LLM провайдера."""

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        system: str,
        temperature: float,
        num_ctx: int,
        json_mode: bool = False,
    ) -> str:
        pass

    @abstractmethod
    async def check_available(self) -> bool:
        pass

    @property
    @abstractmethod
    def provider_type(self) -> ProviderType:
        pass

    @property
    @abstractmethod
    def name(self) -> str:
        pass


class OllamaProvider(LLMProvider):
    """Локальный Ollama провайдер."""

    def __init__(
        self,
        base_url: str,
        model: str,
        fallback_model: str,
        timeout: float = 120.0,
        concurrency: int = 2,
        external_client_ref: list = None,  # для backward compat тестов
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.fallback_model = fallback_model
        self.timeout = timeout
        self._external_client_ref = external_client_ref or [None]
        # Создаём клиент по умолчанию
        if self._external_client_ref[0] is None:
            self._external_client_ref[0] = httpx.AsyncClient(timeout=timeout)
        self._sem = asyncio.Semaphore(max(1, concurrency))
        self._circuit_breaker = CircuitBreaker(
            failure_threshold=3,
            recovery_timeout=300.0,
            half_open_max_calls=1,
        )

    @property
    def _client(self):
        """Прокси к внешнему клиенту (для backward compat тестов)."""
        return self._external_client_ref[0]

    @_client.setter
    def _client(self, value):
        self._external_client_ref[0] = value

    @property
    def provider_type(self) -> ProviderType:
        return ProviderType.OLLAMA

    @property
    def name(self) -> str:
        return f"Ollama({self.base_url})"

    async def check_available(self) -> bool:
        try:
            resp = await self._client.get(f"{self.base_url}/api/tags")
            resp.raise_for_status()
            available = [m.get("name", "") for m in resp.json().get("models", [])]
            return any(
                self.model == n or n.startswith(self.model + ":") for n in available
            ) or (
                self.fallback_model
                and any(
                    self.fallback_model == n or n.startswith(self.fallback_model + ":")
                    for n in available
                )
            )
        except Exception:
            return False

    async def _get_model(self) -> str:
        """Возвращает доступную модель (основную или fallback)."""
        try:
            resp = await self._client.get(f"{self.base_url}/api/tags")
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(
                f"Ollama недоступен: {exc}"
            ) from exc

        available = [m.get("name", "") for m in resp.json().get("models", [])]

        def _present(name: str) -> bool:
            if name in available:
                return True
            family = name.split(":")[0]
            return any(n.split(":")[0] == family for n in available)

        if _present(self.model):
            return self.model
        if self.fallback_model and _present(self.fallback_model):
            log.warning("Модель %s не найдена, используем запасную %s",
                       self.model, self.fallback_model)
            return self.fallback_model
        raise ProviderUnavailable(
            f"Не найдена ни модель {self.model}, ни запасная {self.fallback_model}"
        )

    async def generate(
        self,
        prompt: str,
        system: str,
        temperature: float,
        num_ctx: int,
        json_mode: bool = False,
        model: str = None,
    ) -> str:
        if not self._circuit_breaker.can_execute():
            raise CircuitBreakerOpen("Circuit breaker OPEN для Ollama")

        if model is None:
            model = await self._get_model()
        options = {"num_ctx": num_ctx}
        # Qwen3 по умолчанию включает "режим мышления" (thinking) — из-за него
        # /api/generate с format=json отдаёт пустой ответ. Отключаем его.
        if model.startswith("qwen3"):
            options["enable_thinking"] = False
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "temperature": temperature,
            "options": options,
        }
        if json_mode:
            payload["format"] = "json"

        async with self._sem:
            try:
                resp = await self._client.post(
                    f"{self.base_url}/api/chat", json=payload
                )
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                self._circuit_breaker.record_failure()
                raise ProviderUnavailable(f"Ошибка Ollama: {exc}") from exc

            self._circuit_breaker.record_success()
            return (resp.json().get("message", {}).get("content") or "").strip()

    @property
    def provider_type(self) -> ProviderType:
        return ProviderType.OLLAMA

    @property
    def name(self) -> str:
        return f"Ollama({self.base_url})"

    def get_circuit_state(self) -> str:
        return self._circuit_breaker.state

    async def close(self) -> None:
        await self._client.aclose()


class OpenAICompatibleProvider(LLMProvider):
    """Любой OpenAI-совместимый API (OpenAI, OpenRouter, YandexGPT, vLLM, etc.)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 120.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._client = httpx.AsyncClient(
            timeout=timeout,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    @property
    def provider_type(self) -> ProviderType:
        return ProviderType.OPENAI_COMPATIBLE

    @property
    def name(self) -> str:
        return f"OpenAI-compat({self.base_url})"

    async def check_available(self) -> bool:
        try:
            # Пробуем простой запрос к /models или сразу генерацию
            resp = await self._client.get(f"{self.base_url}/models")
            return resp.status_code == 200
        except Exception:
            return False

    async def generate(
        self,
        prompt: str,
        system: str,
        temperature: float,
        num_ctx: int,
        json_mode: bool = False,
    ) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": min(num_ctx, 4096),
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            resp = await self._client.post(
                f"{self.base_url}/chat/completions", json=payload
            )
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"].strip()
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"Ошибка OpenAI-compat API: {exc}") from exc
        except (KeyError, IndexError) as exc:
            raise ProviderUnavailable(f"Неверный формат ответа: {exc}") from exc

    async def check_available(self) -> bool:
        try:
            resp = await self._client.get(f"{self.base_url}/models")
            return resp.status_code == 200
        except Exception:
            return False

    @property
    def provider_type(self) -> ProviderType:
        return ProviderType.OPENAI_COMPATIBLE

    @property
    def name(self) -> str:
        return f"OpenAI-compat({self.base_url})"

    async def close(self) -> None:
        await self._client.aclose()


def parse_json_response(text: str) -> dict:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    raise LLMError(f"Не удалось разобрать JSON от модели: {text[:300]}")


# --- Промпты (как в оригинале) ---
SYSTEM_PROMPT = (
    "Ты — редактор Telegram-канала об играх в стиле «ПРЕПОД STEAM». "
    "Перепиши исходную новость по правилам:\n\n"
    "СТРУКТУРА:\n"
    "1. Заголовок — жирным, ОДНА строка, констатация факта, без вопросов и "
    "кликбейта («В Steam выйдет...» / «Разработчики X закончили...» / "
    "«В игре Y изменилась цена»). Название игры или источника — ссылкой, "
    "если есть URL.\n"
    "2. Тело — 1-3 коротких абзаца простым языком, без канцелярита и без "
    "вводных типа «как сообщается». Только суть: что произошло, когда, "
    "на каких платформах.\n"
    "3. Если есть несколько отдельных фактов/фич — оформи списком через «•».\n"
    "4. Если есть пошаговая инструкция (как получить ключ, как поучаствовать) "
    "— оформи нумерованным списком в блок-цитате (>1. >2. >3.).\n"
    "5. Если есть цены — указывай в нескольких валютах через слэш: "
    "₽ (Россия) / ₸ (Казахстан) / ₴ (Украина) / $ (US) / € (Европа). "
    "Если товар/игра недоступна в РФ впрямую — упомяни способ обхода "
    "(гифт, регион).\n"
    "6. В конце ОПЦИОНАЛЬНО (не всегда, ~1 из 3 постов) — короткая ироничная "
    "личная реплика курсивом от лица автора, 3-8 слов. Не шутка ради шутки, "
    "а живая реакция: удивление, сарказм, анонс «я там буду» и т.п.\n"
    "7. Никаких эмодзи в самом тексте (кроме случаев обозначения региона цены). "
    "Никакого канцелярита, воды, вступлений «друзья, сегодня хотим "
    "рассказать вам о...».\n\n"
    "ТОН: сухо-информативный, но живой, без пафоса и не «новостное агентство». "
    "Пишешь как человек, который сам играет и следит за темой, а не как бот.\n\n"
    "ДЛИНА: заголовок + 2-5 предложений тела. Не превращай в лонгрид.\n"
    "Заголовок пиши ПЕРВОЙ строкой без разметки (жирным его сделает "
    "редактор). Не добавляй слово «Источник», пояснения и вступления — "
    "только сам пост."
)

STYLE_PROMPTS = {
    "geek": SYSTEM_PROMPT,
    "news": (
        "Ты — профессиональный редактор игрового новостного Telegram-канала.\n"
        "Перепиши новость в четком информационном стиле без лишней воды и кликбейта.\n"
        "СТРУКТУРА:\n"
        "1. Заголовок — жирным первой строкой, констатация факта.\n"
        "2. Тело — 2-4 предложения с ключевыми фактами: даты, платформы, разработчики, стоимость.\n"
        "3. Если фактов много — список через «•».\n"
        "ТОН: объективный, профессиональный, нейтральный."
    ),
    "digest": (
        "Ты — редактор дайджеста игровых новостей.\n"
        "Сделай емкую выжимку главного из новости для быстрого чтения за 15 секунд.\n"
        "СТРУКТУРА:\n"
        "1. Заголовок — жирным первой строкой.\n"
        "2. Краткие тезисы (2-3 буллета через «•»).\n"
        "ТОН: максимально сжатый и информативный."
    ),
    "short": (
        "Ты — редактор коротких новостных молний об играх.\n"
        "Перепиши новость максимально лаконично (до 3 предложений).\n"
        "1. Заголовок — жирным первой строкой.\n"
        "2. 1-2 предложения сути без вступлений и выводов."
    ),
}

SHORTER_PROMPT = (
    "Ты — редактор Telegram-канала об играх. Сократи предложенный пост, "
    "оставив только самый важный заголовок и 1-2 предложения самой сути. "
    "Сохрани хэштеги в конце. Ответь только текстом сокращенного поста."
)

FUNNIER_PROMPT = (
    "Ты — остроумный геймер-редактор Telegram-канала об играх. "
    "Перепиши предложенный пост, добавив уместного геймерского юмора, "
    "иронии и пару релевантных эмодзи, не искажая факты новости. "
    "Сохрани заголовок и хэштеги. Ответь только текстом поста."
)

GAME_NAME_PROMPT = (
    "Из заголовка новости об играх выдели название игры (или серии/франшизы). "
    "Ответь строго одним названием, как в официальном написании, без кавычек, "
    "точек и пояснений. Если в заголовке нет игры — ответь одним словом «нет»."
)

DEDUP_PROMPT = (
    "Два заголовка новостей об играх. Это одна и та же новость, только если "
    "они сообщают об одном и том же событии и одних и тех же фактах. "
    "Если это разные события или разные факты об одной игре — ответь «нет». "
    "Ответь строго одним словом: «да» или «нет»."
)

PROOFREAD_PROMPT = (
    "Ты — редактор. Перед тобой готовый пост для Telegram-канала об играх. "
    "Исправь в нём только орфографические и грамматические ошибки. Не меняй "
    "содержание, структуру, порядок абзацев и хэштеги. Не переписывай текст "
    "своими словами. Ответь только исправленным текстом поста целиком."
)

VIDEO_SCRIPT_PROMPT = """Ты — ведущий сценарист вирусных коротких видео об играх (YouTube Shorts, Reels, TikTok).
Пишешь на русском языке. Твой стиль: энергичный, захватывающий, ультра-динамичный.

ПРАВИЛА УДЕРЖАНИЯ (RETENTION):
1. Крючок первых 2 секунд (HOOK): Начинай СРАЗУ с интриги, шокирующего факта, даты или вопроса.
   ЗАПРЕЩЕНЫ любые приветствия («Всем привет», «Привет, друзья» и т.п.).
   Примеры хука: «Эту игру ждали 8 лет, и вот что случилось!», «Rockstar только что сломали интернет!», «В Steam внезапно подешевела...».
2. Динамика: Предложения короткие (4–8 слов), идеально подходящие для быстрой устной речи диктора.
3. Суть: Только реальные факты из новости (даты, платформы, цены, ключевые фичи). Никакой воды и канцелярита.
4. Длина: 45–80 слов (хронометраж 25–40 секунд).
5. Концовка: Мощный финальный акцент, призыв написать мнение в комментариях или плавная петля.

Всегда отвечай СТРОГО JSON без лишних пояснений:
{"headline": "БРОСКИЙ ЗАГОЛОВОК ДО 7 СЛОВ", "script": "Полный текст сценария для озвучки"}"""


@dataclass
class LLMClientConfig:
    """Конфигурация LLM клиента из переменных окружения."""
    # Primary: Ollama
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1:8b"
    ollama_fallback_model: str = "mistral"
    ollama_concurrency: int = 2
    ollama_timeout: float = 120.0

    # Fallback: OpenAI-compatible
    fallback_enabled: bool = False
    fallback_base_url: str = ""
    fallback_api_key: str = ""
    fallback_model: str = ""

    # Circuit breaker
    cb_failure_threshold: int = 3
    cb_recovery_timeout: float = 300.0

    # Notifier for alerts
    notifier = None

    @classmethod
    def from_env(cls) -> "LLMClientConfig":
        import os
        return cls(
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip(),
            ollama_model=os.getenv("OLLAMA_MODEL", "llama3.1:8b").strip(),
            ollama_fallback_model=os.getenv("OLLAMA_FALLBACK_MODEL", "mistral").strip(),
            ollama_concurrency=int(os.getenv("OLLAMA_CONCURRENCY", "2")),
            ollama_timeout=float(os.getenv("OLLAMA_TIMEOUT", "120.0")),
            fallback_enabled=os.getenv("LLM_FALLBACK_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on"),
            fallback_base_url=os.getenv("LLM_FALLBACK_BASE_URL", "").strip(),
            fallback_api_key=os.getenv("LLM_FALLBACK_API_KEY", "").strip(),
            fallback_model=os.getenv("LLM_FALLBACK_MODEL", "").strip(),
            cb_failure_threshold=int(os.getenv("LLM_CB_THRESHOLD", "3")),
            cb_recovery_timeout=float(os.getenv("LLM_CB_RECOVERY", "300.0")),
        )


class LLMClient:
    """Высокоуровневый клиент с поддержкой фолбэка и circuit breaker.

    Использование:
        client = LLMClient(config)
        model = await client.check()
        text = await client.rewrite(model, title, article_text)
    """

    def __init__(self, config: "LLMClientConfig", notifier=None):
        self.config = config
        self._notifier = notifier

        # Primary: Ollama
        self._primary = OllamaProvider(
            config.ollama_base_url,
            config.ollama_model,
            config.ollama_fallback_model,
            timeout=config.ollama_timeout,
            concurrency=config.ollama_concurrency,
        )
        self._primary._circuit_breaker.failure_threshold = config.cb_failure_threshold
        self._primary._circuit_breaker.recovery_timeout = config.cb_recovery_timeout

        # Fallback provider
        self._fallback = None
        if config.fallback_enabled and config.fallback_base_url and config.fallback_api_key:
            self._fallback = OpenAICompatibleProvider(
                config.fallback_base_url,
                config.fallback_api_key,
                config.fallback_model,
            )
            log.info("Fallback LLM провайдер настроен: %s", self._fallback.name)
        else:
            log.info("Fallback LLM провайдер НЕ настроен (LLM_FALLBACK_ENABLED=false или нет ключей)")

        self._current_provider = self._primary
        self._using_fallback = False

    async def check(self) -> str:
        """Проверяет доступность провайдеров, возвращает имя модели."""
        # Сначала пробуем primary
        if await self._primary.check_available():
            model = await self._primary._get_model()
            log.info("Primary LLM доступен: %s", model)
            return model

        # Пробуем fallback
        if self._fallback and await self._fallback.check_available():
            log.warning("Primary недоступен, переключение на fallback: %s", self._fallback.name)
            await self._switch_to_fallback("primary unavailable at startup")
            return self._fallback.model

        raise ProviderUnavailable("Ни primary, ни fallback LLM недоступны")

    async def _switch_to_fallback(self, reason: str) -> None:
        """Переключение на fallback с уведомлением."""
        if self._using_fallback:
            return
        if not self._fallback:
            raise ProviderUnavailable("Fallback не настроен")
        self._using_fallback = True
        log.warning("LLM: переключение на fallback (%s): %s", self._fallback.name, reason)
        if self.config.notifier:
            await self.config.notifier.notify(
                "llm_fallback",
                f"⚠️ LLM переключен на fallback ({self._fallback.name}): {reason}"
            )

    async def _switch_back_to_primary(self) -> None:
        if not self._using_fallback:
            return
        # Проверяем, восстановился ли primary
        if await self._primary.check_available():
            if self._primary._circuit_breaker.can_execute():
                self._using_fallback = False
                log.info("LLM: возврат к primary (Ollama восстановлен)")
                if self.config.notifier:
                    await self.config.notifier.notify(
                        "llm_primary",
                        "✅ LLM вернулся на primary (Ollama восстановлен)"
                    )

    def _get_provider(self) -> "LLMProvider":
        if self._using_fallback and self._fallback:
            return self._fallback
        return self._primary

    async def _generate_with_fallback(
        self,
        prompt: str,
        system: str,
        temperature: float,
        num_ctx: int,
        json_mode: bool = False,
    ) -> str:
        """Генерация с автоматическим фолбэком."""
        provider = self._get_provider()
        try:
            return await provider.generate(prompt, system, 0.7, 8192)
        except (ProviderUnavailable, CircuitBreakerOpen) as exc:
            if not self._using_fallback and self._fallback:
                await self._switch_to_fallback(str(exc))
                return await self._fallback.generate(prompt, system, 0.7, 8192)
            raise

    async def rewrite(self, model: str, title: str, article_text: str) -> str:
        user_prompt = f"Заголовок: {title}\n\nТекст статьи:\n{article_text[:5000]}"
        return await self._generate_with_fallback(
            user_prompt, SYSTEM_PROMPT, 0.7, 8192
        )

    async def extract_game(self, model: str, title: str) -> Optional[str]:
        name = await self._generate_with_fallback(
            f"Заголовок: {title}", GAME_NAME_PROMPT, 0.0, 2048
        )
        name = name.strip('"').strip("«»").strip()
        if not name or name.lower() in ("нет", "no", "none", "-", "нет игры"):
            return None
        return name

    async def is_same_news(self, model: str, title_a: str, title_b: str) -> bool:
        response = await self._generate_with_fallback(
            f"Новость 1: {title_a}\nНовость 2: {title_b}",
            DEDUP_PROMPT, 0.0, 2048
        )
        return response.lower().startswith("да")

    async def proofread(self, model: str, text: str) -> str:
        fixed = await self._generate_with_fallback(
            text, PROOFREAD_PROMPT, 0.0, 4096
        )
        fixed = fixed.strip('"').strip("«»").strip()
        if not fixed:
            raise LLMError("LLM вернул пустой ответ на вычитку")
        return fixed

    async def generate_json(self, model: str, prompt: str, system: str,
                            temperature: float = 0.7, num_ctx: int = 4096) -> dict:
        raw = await self._generate_with_fallback(
            prompt, system, temperature, num_ctx, json_mode=True
        )
        return parse_json_response(raw)

    async def video_script(self, model: str, title: str, description: str,
                           source: str, category: str = "") -> dict:
        prompt = (
            "Напиши короткий сценарий видео по новости.\n\n"
            f"Заголовок: {title}\n"
            f"Описание: {(description or '')[:1200]}\n"
            f"Источник: {source}\n"
            f"Категория: {category}\n\n"
            "Верни JSON: headline — короткий броский заголовок для экрана "
            "(до 8 слов, без точки), script — полный текст сценария на "
            "русском для озвучки."
        )
        data = await self.generate_json(model, prompt, VIDEO_SCRIPT_PROMPT, 0.7)
        headline = str(data.get("headline") or "").strip().strip('"')
        script = str(data.get("script") or "").strip().strip('"')
        if not script:
            raise LLMError("Модель не вернула текст сценария")
        if not headline:
            headline = (title or script)[:60]
        return {"headline": headline[:80], "script": script}

    async def get_provider_status(self) -> dict:
        return {
            "current": self._current_provider.name if hasattr(self, '_current_provider') else "unknown",
            "using_fallback": self._using_fallback,
            "primary_state": self._primary.get_circuit_state(),
            "primary_available": await self._primary.check_available(),
            "fallback_configured": self._fallback is not None,
            "fallback_available": await self._fallback.check_available() if self._fallback else False,
        }

    async def close(self) -> None:
        await self._primary.close()
        if self._fallback:
            await self._fallback.close()

    def from_env(cls) -> "LLMClient":
        return cls(LLMClientConfig.from_env())


# Backward compatibility: старый интерфейс OllamaClient
class OllamaClient:
    """Обратная совместимость: старый интерфейс через OllamaProvider напрямую."""

    def __init__(
        self,
        base_url: str,
        model: str,
        fallback_model: str,
        timeout: float = 120.0,
        concurrency: int = 2,
    ):
        # Используем список-обертку для backward compat тестов
        self._external_client_ref = [None]
        self._provider = OllamaProvider(
            base_url, model, fallback_model, timeout=timeout, concurrency=concurrency,
            external_client_ref=self._external_client_ref
        )
        # Backward compat: expose provider's internal httpx client
        self._client = self._provider._client

    @property
    def _client(self):
        return self._provider._client

    @_client.setter
    def _client(self, value):
        self._provider._client = value

    async def check(self) -> str:
        if not await self._provider.check_available():
            raise ProviderUnavailable("Ollama недоступен")
        return await self._provider._get_model()

    async def rewrite(self, model: str, title: str, article_text: str, style: str = "geek") -> str:
        prompt_sys = STYLE_PROMPTS.get(style, SYSTEM_PROMPT)
        return await self._provider.generate(
            f"Заголовок: {title}\n\nТекст статьи:\n{article_text[:5000]}",
            prompt_sys, 0.7, 8192, model=model
        )

    async def make_shorter(self, model: str, text: str) -> str:
        res = await self._provider.generate(text, SHORTER_PROMPT, 0.5, 4096, model=model)
        return res.strip('"').strip("«»").strip()

    async def make_funnier(self, model: str, text: str) -> str:
        res = await self._provider.generate(text, FUNNIER_PROMPT, 0.8, 4096, model=model)
        return res.strip('"').strip("«»").strip()

    async def extract_game(self, model: str, title: str) -> Optional[str]:
        name = await self._provider.generate(
            f"Заголовок: {title}", GAME_NAME_PROMPT, 0.0, 2048, model=model
        )
        name = name.strip('"').strip("«»").strip()
        if not name or name.lower() in ("нет", "no", "none", "-", "нет игры"):
            return None
        return name

    async def is_same_news(self, model: str, title_a: str, title_b: str) -> bool:
        response = await self._provider.generate(
            f"Новость 1: {title_a}\nНовость 2: {title_b}",
            DEDUP_PROMPT, 0.0, 2048, model=model
        )
        return response.lower().startswith("да")

    async def proofread(self, model: str, text: str) -> str:
        fixed = await self._provider.generate(
            text, PROOFREAD_PROMPT, 0.0, 4096, model=model
        )
        fixed = fixed.strip('"').strip("«»").strip()
        if not fixed:
            raise LLMError("LLM вернул пустой ответ на вычитку")
        return fixed

    async def generate_json(self, model: str, prompt: str, system: str,
                            temperature: float = 0.7, num_ctx: int = 4096) -> dict:
        raw = await self._provider.generate(
            prompt, system, temperature, num_ctx, json_mode=True, model=model
        )
        return parse_json_response(raw)

    async def video_script(self, model: str, title: str, description: str,
                           source: str, category: str = "") -> dict:
        prompt = (
            "Напиши короткий сценарий видео по новости.\n\n"
            f"Заголовок: {title}\n"
            f"Описание: {(description or '')[:1200]}\n"
            f"Источник: {source}\n"
            f"Категория: {category}\n\n"
            "Верни JSON: headline — короткий броский заголовок для экрана "
            "(до 8 слов, без точки), script — полный текст сценария на "
            "русском для озвучки."
        )
        raw = await self._provider.generate(
            prompt, VIDEO_SCRIPT_PROMPT, 0.7, 4096, json_mode=True, model=model
        )
        data = parse_json_response(raw)
        headline = str(data.get("headline") or "").strip().strip('"')
        script = str(data.get("script") or "").strip().strip('"')
        if not script:
            raise LLMError("Модель не вернула текст сценария")
        if not headline:
            headline = (title or script)[:60]
        return {"headline": headline[:80], "script": script}

    async def generate_poll(self, model: str, title: str, description: str = "") -> dict:
        """Генерирует опрос для Telegram-канала по новости."""
        prompt = f"Заголовок: {title}\nОписание: {(description or '')[:1000]}"
        raw = await self._provider.generate(
            prompt, POLL_PROMPT, 0.7, 1024, json_mode=True, model=model
        )
        data = parse_json_response(raw)
        q = str(data.get("question") or "").strip()
        opts = [str(o).strip() for o in data.get("options", []) if str(o).strip()]
        if not q or len(opts) < 2:
            return {
                "question": f"Что думаете о «{title[:60]}»?",
                "options": ["Жду с нетерпением! 🔥", "Посмотрим на релизе 👀", "Не интересно 😴"],
            }
        return {"question": q[:255], "options": opts[:10]}

    async def format_voice_post(self, model: str, voice_text: str) -> str:
        """Превращает расшифровку голоса в структурированный пост."""
        prompt = f"Расшифровка аудио:\n{voice_text}"
        return await self._provider.generate(
            prompt, VOICE_POST_PROMPT, 0.7, 2048, model=model
        )

    async def close(self) -> None:
        await self._provider.close()

    @property
    def _sem(self):
        return self._provider._sem

    async def _generate(self, *args, **kwargs):
        return await self._provider.generate(*args, **kwargs)


POLL_PROMPT = """Ты SMM-редактор игрового Telegram-канала.
По тексту новости создай увлекательный, вовлекающий опрос для подписчиков канала.

Требования:
- "question": цепляющий вопрос по теме новости (до 100 символов)
- "options": список из ровно 3 или 4 коротких, эмоциональных вариантов ответов с подходящими эмодзи (до 40 символов каждый)

Верни СТРОГО валидный JSON:
{"question": "Вопрос?", "options": ["Вариант 1 🔥", "Вариант 2 💸", "Вариант 3 😴"]}
"""

VOICE_POST_PROMPT = """Ты главный редактор игрового Telegram-канала.
Тебе прислали расшифровку голосового сообщения с инсайдом или новостью.
Преврати эту речь в профессиональный, стильный пост для Telegram-канала.

Требования:
- Заголовок с ярким эмодзи в первой строке
- 2-3 коротких абзаца с фактами и деталями
- Ключевые тезисы можно оформить списком
- Подходящие эмодзи (🎮, 🚀, ⚡️)
- В конце — открытый вопрос к аудитории для обсуждения в комментариях
- Исключи слова-паразиты и оговорки
"""