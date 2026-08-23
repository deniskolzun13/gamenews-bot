import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_SOURCES = ("stopgame", "igromania", "dtf", "3dnews", "vgtimes", "ign", "pcgamer")

BASE_DIR = Path(__file__).resolve().parent


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        raise SystemExit(f"Ошибка конфигурации: {name} должен быть целым числом, получено: {raw!r}")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        raise SystemExit(f"Ошибка конфигурации: {name} должен быть числом, получено: {raw!r}")


def _env_hours(name: str, default: list[int]) -> list[int]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return [int(hour.strip()) for hour in raw.split(",")]
    except ValueError:
        raise SystemExit(f"Ошибка конфигурации: {name} должен быть списком целых часов через запятую.")


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    return [item.strip() for item in raw.split(",") if item.strip()]


def find_font() -> str:
    """Возвращает путь к шрифту с кириллицей для заголовка видео."""
    custom = os.getenv("FONT_PATH", "").strip()
    if custom and Path(custom).exists():
        return custom
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    return ""


@dataclass
class Config:
    # --- Telegram ---
    telegram_token: str
    channel_id: str
    max_caption_length: int = 1024
    approve_posts: bool = False
    owner_setup_code: str | None = None
    post_style: str = "geek"  # geek | news | digest | short

    # --- Расписание ---
    poll_interval_minutes: int = 30
    min_post_delay_minutes: int = 0
    max_post_delay_minutes: int = 30
    quiet_start_hour: int = 22
    quiet_end_hour: int = 8
    timezone: str = "Europe/Moscow"
    peak_hours: list[int] = field(default_factory=lambda: list(range(8, 22)))
    queue_capacity: int = 15
    news_freshness_hours: int = 36
    review_times: list[int] = field(default_factory=lambda: [8, 15])
    review_window_hours: int = 7
    review_enabled: bool = True
    game_repeat_hours: int = 24

    # --- Источники ---
    enabled_sources: list[str] = field(default_factory=lambda: list(DEFAULT_SOURCES))
    max_items_per_source: int = 2
    max_item_age_hours: int = 48
    http_timeout: float = 20.0

    # --- Ollama ---
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1:8b"
    ollama_fallback_model: str = "mistral"
    ollama_concurrency: int = 2
    ollama_timeout: float = 120.0
    min_news_score: int = 7

    # --- Фото ---
    min_image_width: int = 1024
    pixabay_api_key: str | None = None
    steamgriddb_api_key: str | None = None

    # --- Посты с видео из статей (старое поведение) ---
    max_video_size_mb: int = 50
    enable_video_posts: bool = False
    ytdlp_enabled: bool = True
    ytdlp_max_mb: int = 150
    ytdlp_height: int = 720
    ytdlp_timeout: int = 300

    # --- Генерация видео (ai-news-video + workspace) ---
    video_enabled: bool = True
    video_width: int = 1080
    video_height: int = 1920
    video_fps: int = 30
    min_video_duration: int = 20
    max_video_duration: int = 45
    video_encoder: str = "auto"  # auto | libx264 | libopenh264 | h264_nvenc | h264_vaapi | h264_qsv
    video_padding: str = "blur"  # blur | crop
    video_transition_type: str = "crossfade"
    video_transition_duration: float = 0.5
    video_bitrate_k: int = 4000
    max_video_photos: int = 5
    video_work_concurrency: int = 1
    render_timeout_seconds: int = 600

    # --- TTS ---
    tts_provider: str = "yandex"  # yandex | piper | espeak-ng | auto
    tts_engine: str = "piper"  # piper | espeak-ng | auto (local fallback, legacy)
    tts_voice: str = "ru_RU-irina-medium"
    tts_speed: float = 1.0
    piper_bin: str = "piper"

    # --- Yandex SpeechKit TTS ---
    yandex_api_key: str = ""
    yandex_folder_id: str = ""
    yandex_tts_voice: str = "alena"
    yandex_tts_speed: float = 1.0
    yandex_tts_format: str = "oggopus"
    yandex_tts_sample_rate: int = 48000
    yandex_tts_emotion: str = ""

    # --- Edge TTS (нейросетевые голоса) ---
    edge_tts_voice: str = "ru-RU-DmitryNeural"

    # --- Whisper и Субтитры ---
    whisper_model: str = "small"
    whisper_device: str = "cpu"  # auto | cpu | cuda
    whisper_timeout_seconds: int = 300
    subtitle_style_mode: str = "highlight"  # highlight | classic
    subtitle_highlight_color: str = "&H0000FFFF"  # Желтый акцент
    video_theme: str = "cyberpunk"  # cyberpunk | breaking | minimal | retro

    # --- Фоновая музыка (BGM) ---
    video_music_enabled: bool = True
    video_music_volume: float = 0.15
    video_music_dir: str = "assets/music"

    # --- Ken Burns (Pan & Zoom), SFX и Голосовой мастеринг ---
    video_zoompan_enabled: bool = True
    video_zoom_speed: float = 0.0012
    video_sfx_enabled: bool = True
    video_sfx_volume: float = 0.25
    video_sfx_dir: str = "assets/sfx"
    video_voice_mastering: bool = True

    # --- Гибридная медиа-архитектура ---
    ai_mode: str = "hybrid"  # hybrid
    local_llm_provider: str = "ollama"
    video_source: str = "auto"  # auto | youtube | steam | local
    youtube_enabled: bool = True
    steam_enabled: bool = True
    youtube_api_key: str = ""
    steam_api_key: str = ""
    local_media_dir: str = "data/media"
    fallback_media_dir: str = "data/media/fallback"
    media_cache_enabled: bool = True
    media_cache_dir: str = "data/cache/media"
    image_pan_zoom_enabled: bool = True
    intro_enabled: bool = True
    outro_enabled: bool = True
    transitions_enabled: bool = True
    max_news_per_batch: int = 20
    job_concurrency: int = 1
    render_concurrency: int = 1

    # --- Google Drive ---
    upload_to_drive: bool = False
    drive_folder_id: str = ""
    drive_credentials_file: str = "credentials.json"
    drive_token_file: str = "token.json"

    # --- Пути ---
    db_path: str = "data/published.db"
    log_dir: str = "logs"
    output_dir: str = "output"
    videos_dir: str = "output/videos"
    backgrounds_dir: str = "assets/backgrounds"
    piper_dir: str = "assets/piper"
    work_dir: str = "work"

    dry_run: bool = False

    @property
    def piper_model_path(self) -> str:
        return str(BASE_DIR / self.piper_dir / f"{self.tts_voice}.onnx")

    @property
    def piper_config_path(self) -> str:
        return str(BASE_DIR / self.piper_dir / f"{self.tts_voice}.onnx.json")


def load_config(dry_run: bool = False) -> Config:
    load_dotenv()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    channel_id = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()

    if not dry_run:
        if not token:
            raise SystemExit(
                "TELEGRAM_BOT_TOKEN не задан. "
                "Получите токен у @BotFather и укажите его в файле .env "
                "(см. .env.example)."
            )
        if not channel_id:
            raise SystemExit(
                "TELEGRAM_CHANNEL_ID не задан. Укажите @имя_канала или числовой id "
                "(-100...) в файле .env."
            )

    sources_raw = os.getenv("ENABLED_SOURCES", "").strip()
    if sources_raw:
        sources = [s.strip().lower() for s in sources_raw.split(",") if s.strip()]
    else:
        sources = list(DEFAULT_SOURCES)

    cfg = Config(
        telegram_token=token,
        channel_id=channel_id,
        max_caption_length=_env_int("MAX_CAPTION_LENGTH", 1024),
        approve_posts=_env_bool("APPROVE_POSTS", False),
        owner_setup_code=os.getenv("OWNER_SETUP_CODE", "").strip() or None,
        post_style=os.getenv("POST_STYLE", "geek").strip().lower(),
        poll_interval_minutes=_env_int("POLL_INTERVAL_MINUTES", 30),
        min_post_delay_minutes=_env_int("MIN_POST_DELAY_MINUTES", 0),
        max_post_delay_minutes=_env_int("MAX_POST_DELAY_MINUTES", 30),
        quiet_start_hour=_env_int("QUIET_START_HOUR", 22),
        quiet_end_hour=_env_int("QUIET_END_HOUR", 8),
        timezone=os.getenv("TIMEZONE", "Europe/Moscow").strip(),
        peak_hours=_env_hours("PEAK_HOURS", list(range(8, 22))),
        queue_capacity=_env_int("QUEUE_CAPACITY", 15),
        news_freshness_hours=_env_int("NEWS_FRESHNESS_HOURS", 36),
        review_times=_env_hours("REVIEW_TIMES", [8, 15]),
        review_window_hours=_env_int("REVIEW_WINDOW_HOURS", 7),
        review_enabled=_env_bool("REVIEW_ENABLED", True),
        game_repeat_hours=_env_int("GAME_REPEAT_HOURS", 24),
        enabled_sources=sources,
        max_items_per_source=_env_int("MAX_ITEMS_PER_SOURCE", 2),
        max_item_age_hours=_env_int("MAX_ITEM_AGE_HOURS", 48),
        http_timeout=_env_float("HTTP_TIMEOUT", 20.0),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip(),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.1:8b").strip(),
        ollama_fallback_model=os.getenv("OLLAMA_FALLBACK_MODEL", "mistral").strip(),
        ollama_concurrency=_env_int("OLLAMA_CONCURRENCY", 2),
        ollama_timeout=_env_float("OLLAMA_TIMEOUT", 120.0),
        min_news_score=_env_int("MIN_NEWS_SCORE", 7),
        min_image_width=_env_int("MIN_IMAGE_WIDTH", 1024),
        pixabay_api_key=os.getenv("PIXABAY_API_KEY", "").strip() or None,
        steamgriddb_api_key=os.getenv("STEAMGRIDDB_API_KEY", "").strip() or None,
        max_video_size_mb=_env_int("MAX_VIDEO_SIZE_MB", 50),
        enable_video_posts=_env_bool("ENABLE_VIDEO_POSTS", False),
        ytdlp_enabled=_env_bool("YTDLP_ENABLED", True),
        ytdlp_max_mb=_env_int("YTDLP_MAX_MB", 150),
        ytdlp_height=_env_int("YTDLP_HEIGHT", 720),
        ytdlp_timeout=_env_int("YTDLP_TIMEOUT", 300),
        video_enabled=_env_bool("VIDEO_ENABLED", True),
        video_width=_env_int("VIDEO_WIDTH", 1080),
        video_height=_env_int("VIDEO_HEIGHT", 1920),
        video_fps=_env_int("VIDEO_FPS", 30),
        min_video_duration=_env_int("MIN_VIDEO_DURATION", 20),
        max_video_duration=_env_int("MAX_VIDEO_DURATION", 45),
        video_encoder=os.getenv("VIDEO_ENCODER", "auto").strip(),
        video_padding=os.getenv("VIDEO_PADDING", "blur").strip().lower(),
        video_transition_type=os.getenv("VIDEO_TRANSITION_TYPE", "crossfade").strip().lower(),
        video_transition_duration=_env_float("VIDEO_TRANSITION_DURATION", 0.5),
        video_bitrate_k=_env_int("VIDEO_BITRATE_K", 4000),
        max_video_photos=_env_int("MAX_VIDEO_PHOTOS", 5),
        video_work_concurrency=_env_int("VIDEO_WORK_CONCURRENCY", 1),
        render_timeout_seconds=_env_int("RENDER_TIMEOUT_SECONDS", 600),
        tts_engine=os.getenv("TTS_ENGINE", "piper").strip().lower(),
        tts_voice=os.getenv("TTS_VOICE", "ru_RU-irina-medium").strip(),
        tts_speed=_env_float("TTS_SPEED", 1.0),
        piper_bin=os.getenv("PIPER_BIN", "piper").strip(),
        tts_provider=os.getenv("TTS_PROVIDER", "yandex").strip().lower(),
        yandex_api_key=os.getenv("YANDEX_API_KEY", "").strip(),
        yandex_folder_id=os.getenv("YANDEX_FOLDER_ID", "").strip(),
        yandex_tts_voice=os.getenv("YANDEX_TTS_VOICE", "alena").strip(),
        yandex_tts_speed=_env_float("YANDEX_TTS_SPEED", 1.0),
        yandex_tts_format=os.getenv("YANDEX_TTS_FORMAT", "oggopus").strip().lower(),
        yandex_tts_sample_rate=_env_int("YANDEX_TTS_SAMPLE_RATE", 48000),
        yandex_tts_emotion=os.getenv("YANDEX_TTS_EMOTION", "").strip(),
        edge_tts_voice=os.getenv("EDGE_TTS_VOICE", "ru-RU-DmitryNeural").strip(),
        whisper_model=os.getenv("WHISPER_MODEL", "small").strip(),
        whisper_device=os.getenv("WHISPER_DEVICE", "cpu").strip().lower(),
        whisper_timeout_seconds=_env_int("WHISPER_TIMEOUT_SECONDS", 300),
        subtitle_style_mode=os.getenv("SUBTITLE_STYLE_MODE", "highlight").strip().lower(),
        subtitle_highlight_color=os.getenv("SUBTITLE_HIGHLIGHT_COLOR", "&H0000FFFF").strip(),
        video_theme=os.getenv("VIDEO_THEME", "cyberpunk").strip().lower(),
        video_music_enabled=_env_bool("VIDEO_MUSIC_ENABLED", True),
        video_music_volume=_env_float("VIDEO_MUSIC_VOLUME", 0.15),
        video_music_dir=os.getenv("VIDEO_MUSIC_DIR", "assets/music").strip(),
        video_zoompan_enabled=_env_bool("VIDEO_ZOOMPAN_ENABLED", True),
        video_zoom_speed=_env_float("VIDEO_ZOOM_SPEED", 0.0012),
        video_sfx_enabled=_env_bool("VIDEO_SFX_ENABLED", True),
        video_sfx_volume=_env_float("VIDEO_SFX_VOLUME", 0.25),
        video_sfx_dir=os.getenv("VIDEO_SFX_DIR", "assets/sfx").strip(),
        video_voice_mastering=_env_bool("VIDEO_VOICE_MASTERING", True),
        ai_mode=os.getenv("AI_MODE", "hybrid").strip().lower(),
        local_llm_provider=os.getenv("LOCAL_LLM_PROVIDER", "ollama").strip().lower(),
        video_source=os.getenv("VIDEO_SOURCE", "auto").strip().lower(),
        youtube_enabled=_env_bool("YOUTUBE_ENABLED", True),
        steam_enabled=_env_bool("STEAM_ENABLED", True),
        youtube_api_key=os.getenv("YOUTUBE_API_KEY", "").strip(),
        steam_api_key=os.getenv("STEAM_API_KEY", "").strip(),
        local_media_dir=os.getenv("LOCAL_MEDIA_DIR", "data/media").strip(),
        fallback_media_dir=os.getenv("FALLBACK_MEDIA_DIR", "data/media/fallback").strip(),
        media_cache_enabled=_env_bool("MEDIA_CACHE_ENABLED", True),
        media_cache_dir=os.getenv("MEDIA_CACHE_DIR", "data/cache/media").strip(),
        image_pan_zoom_enabled=_env_bool("IMAGE_PAN_ZOOM_ENABLED", True),
        intro_enabled=_env_bool("INTRO_ENABLED", True),
        outro_enabled=_env_bool("OUTRO_ENABLED", True),
        transitions_enabled=_env_bool("TRANSITIONS_ENABLED", True),
        max_news_per_batch=_env_int("MAX_NEWS_PER_BATCH", 20),
        job_concurrency=_env_int("JOB_CONCURRENCY", 1),
        render_concurrency=_env_int("RENDER_CONCURRENCY", 1),
        upload_to_drive=_env_bool("UPLOAD_TO_DRIVE", False),
        drive_folder_id=os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip(),
        drive_credentials_file=os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json").strip(),
        drive_token_file=os.getenv("GOOGLE_TOKEN_FILE", "token.json").strip(),
        db_path=os.getenv("DB_PATH", "data/published.db").strip(),
        log_dir=os.getenv("LOG_DIR", "logs").strip(),
        output_dir=os.getenv("OUTPUT_DIR", "output").strip(),
        videos_dir=os.getenv("VIDEOS_DIR", "output/videos").strip(),
        backgrounds_dir=os.getenv("BACKGROUNDS_DIR", "assets/backgrounds").strip(),
        piper_dir=os.getenv("PIPER_DIR", "assets/piper").strip(),
        work_dir=os.getenv("WORK_DIR", "work").strip(),
        dry_run=dry_run,
    )
    _validate(cfg)
    return cfg


def _validate(cfg: Config) -> None:
    if cfg.max_post_delay_minutes < cfg.min_post_delay_minutes:
        raise SystemExit(
            "Ошибка конфигурации: MAX_POST_DELAY_MINUTES не может быть "
            f"меньше MIN_POST_DELAY_MINUTES ({cfg.max_post_delay_minutes} < "
            f"{cfg.min_post_delay_minutes})."
        )
    if cfg.min_post_delay_minutes < 0:
        raise SystemExit("Ошибка конфигурации: MIN_POST_DELAY_MINUTES не может быть отрицательным.")
    if cfg.max_items_per_source < 1:
        raise SystemExit("Ошибка конфигурации: MAX_ITEMS_PER_SOURCE должен быть не меньше 1.")
    if cfg.max_item_age_hours < 0:
        raise SystemExit("Ошибка конфигурации: MAX_ITEM_AGE_HOURS не может быть отрицательным.")
    if cfg.news_freshness_hours <= 0:
        raise SystemExit("Ошибка конфигурации: NEWS_FRESHNESS_HOURS должен быть больше нуля.")
    if cfg.queue_capacity < 1:
        raise SystemExit("Ошибка конфигурации: QUEUE_CAPACITY должен быть не меньше 1.")
    if not 0 < cfg.http_timeout:
        raise SystemExit("Ошибка конфигурации: HTTP_TIMEOUT должен быть больше нуля.")
    if cfg.tts_speed <= 0:
        raise SystemExit("Ошибка конфигурации: TTS_SPEED должен быть больше нуля.")
    if cfg.video_width < 100 or cfg.video_height < 100:
        raise SystemExit("Ошибка конфигурации: VIDEO_WIDTH/VIDEO_HEIGHT слишком малы.")
    if cfg.video_fps <= 0 or cfg.video_fps > 60:
        raise SystemExit("Ошибка конфигурации: VIDEO_FPS должен быть от 1 до 60.")
    if cfg.video_transition_duration < 0:
        raise SystemExit("Ошибка конфигурации: VIDEO_TRANSITION_DURATION не может быть отрицательным.")
    if not all(0 <= hour <= 23 for hour in (cfg.quiet_start_hour, cfg.quiet_end_hour)):
        raise SystemExit("Ошибка конфигурации: QUIET_START_HOUR и QUIET_END_HOUR должны быть от 0 до 23.")
    if not all(0 <= hour <= 23 for hour in cfg.peak_hours):
        raise SystemExit("Ошибка конфигурации: часы в PEAK_HOURS должны быть от 0 до 23.")
    if cfg.review_enabled:
        if not cfg.review_times:
            raise SystemExit("Ошибка конфигурации: REVIEW_TIMES не может быть пустым при REVIEW_ENABLED=true.")
        if not all(0 <= hour <= 23 for hour in cfg.review_times):
            raise SystemExit("Ошибка конфигурации: часы в REVIEW_TIMES должны быть от 0 до 23.")
        if cfg.review_window_hours < 1:
            raise SystemExit("Ошибка конфигурации: REVIEW_WINDOW_HOURS должен быть не меньше 1.")

    # --- Проверка credentials при старте ---
    _validate_credentials(cfg)


def _validate_credentials(cfg: Config) -> None:
    """Проверяет наличие и валидность credentials при старте (не в dry-run)."""
    import logging
    from pathlib import Path

    log = logging.getLogger("config")

    # Google Drive
    if cfg.upload_to_drive and not cfg.dry_run:
        creds_path = Path(cfg.drive_credentials_file)
        if not creds_path.exists():
            raise SystemExit(
                "Ошибка конфигурации: UPLOAD_TO_DRIVE=true, но не найден "
                f"файл credentials.json ({creds_path}). Положите него в корень проекта "
                "или укажите путь в GOOGLE_CREDENTIALS_FILE. Подробности — в README."
            )
        # Проверяем, что это валидный JSON
        try:
            import json
            json.loads(creds_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise SystemExit(
                f"Ошибка конфигурации: credentials.json невалиден: {exc}"
            )

    # Yandex SpeechKit TTS (основной провайдер по спеке)
    if cfg.video_enabled and cfg.tts_provider == "yandex" and not cfg.dry_run:
        if not cfg.yandex_api_key:
            raise SystemExit(
                "Ошибка конфигурации: TTS_PROVIDER=yandex, но YANDEX_API_KEY не задан. "
                "Получите API-ключ в console.yandex.cloud (SpeechKit)."
            )
        if not cfg.yandex_folder_id:
            raise SystemExit(
                "Ошибка конфигурации: TTS_PROVIDER=yandex, но YANDEX_FOLDER_ID не задан. "
                "Укажите Folder ID из console.yandex.cloud."
            )

    # Piper TTS модель (только если используется локальный Piper)
    if cfg.video_enabled and cfg.tts_provider in ("piper", "auto") and not cfg.dry_run:
        model_path = Path(cfg.piper_model_path)
        config_path = Path(cfg.piper_config_path)
        if not model_path.exists():
            raise SystemExit(
                f"Ошибка конфигурации: модель Piper не найдена: {model_path}. "
                "Скачайте ru_RU-irina-medium.onnx в assets/piper/ (см. README)."
            )
        if not config_path.exists():
            log.warning("Конфиг Piper не найден: %s (используются дефолтные настройки)", config_path)

    # API ключи (предупреждения, не фатальные ошибки)
    if cfg.video_enabled and not cfg.dry_run:
        if cfg.pixabay_api_key is None:
            log.warning("PIXABAY_API_KEY не задан — поиск фото через Pixabay отключен")
        if cfg.steamgriddb_api_key is None:
            log.warning("STEAMGRIDDB_API_KEY не задан — поиск обложек SteamGridDB отключен")

    # LLM fallback
    if cfg.video_enabled and not cfg.dry_run:
        fallback_enabled = os.getenv("LLM_FALLBACK_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
        if fallback_enabled:
            if not os.getenv("LLM_FALLBACK_BASE_URL", "").strip():
                log.warning("LLM_FALLBACK_ENABLED=true, но LLM_FALLBACK_BASE_URL не задан")
            if not os.getenv("LLM_FALLBACK_API_KEY", "").strip():
                log.warning("LLM_FALLBACK_ENABLED=true, но LLM_FALLBACK_API_KEY не задан")
            if not os.getenv("LLM_FALLBACK_MODEL", "").strip():
                log.warning("LLM_FALLBACK_ENABLED=true, но LLM_FALLBACK_MODEL не задан")