"""Независимый конвейер генерации видео для опубликованных новостей.

Цепочка: новость (news_id) → Ollama (сценарий+заголовок) → TTS (WAV) →
Whisper (субтитры) → FFmpeg (MP4 из фото/фона) → QC (ffprobe) →
локальное хранение → опционально Google Drive.

Очередь независима от Telegram: сбой видео НЕ ломает публикацию поста
(статусы video_status/status). Повтор генерации — через /retry.
"""

import asyncio
import logging
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psutil

log = logging.getLogger("video")

from config import Config
from google_drive.uploader import DriveUploader
from llm_ollama import OllamaClient, OllamaError
from media.models import GameEntity, SourcePlan
from media.planner import GameEntityDetector, MediaSourcePlanner, rank_candidates
from media.providers import build_providers
from subtitles.whisper import WhisperTranscriber
from tts.generator import TTSEngine, get_wav_duration
from video.generator import VideoGenerator, VideoError

log = logging.getLogger("video")


class VideoPipelineError(RuntimeError):
    pass


class ResourceLimitExceeded(VideoPipelineError):
    """Превышены лимиты ресурсов (CPU/RAM) для безопасного рендера."""
    pass


class VideoPipeline:
    def __init__(self, cfg: Config, notifier=None) -> None:
        self._cfg = cfg
        self._notifier = notifier
        self._ollama = OllamaClient(
            cfg.ollama_base_url, cfg.ollama_model, cfg.ollama_fallback_model,
            concurrency=cfg.ollama_concurrency,
        )
        self._tts = TTSEngine(cfg)
        self._whisper = WhisperTranscriber(
            cfg.whisper_model, cfg.whisper_device, cfg.whisper_timeout_seconds
        )
        self._video = VideoGenerator(cfg)
        self._uploader: DriveUploader | None = None
        if cfg.upload_to_drive:
            self._uploader = DriveUploader(
                Path(cfg.drive_credentials_file),
                Path(cfg.drive_token_file),
                cfg.drive_folder_id,
            )
            if not self._uploader.is_configured():
                log.warning("[DRIVE] credentials.json не найден — загрузка на Drive пропущена")
                self._uploader = None

        # Ресурсные лимиты
        self._max_cpu_percent = getattr(cfg, "video_max_cpu_percent", 85)
        self._max_memory_percent = getattr(cfg, "video_max_memory_percent", 85)
        self._min_free_memory_mb = getattr(cfg, "video_min_free_memory_mb", 1024)

        # Адаптивные таймауты (секунды)
        self._timeouts = {
            "script": getattr(cfg, "video_timeout_script", 240),
            "tts": getattr(cfg, "video_timeout_tts", 180),
            "whisper": getattr(cfg, "video_timeout_whisper", 300),
            "ffmpeg": getattr(cfg, "video_timeout_ffmpeg", 600),
            "drive": getattr(cfg, "video_timeout_drive", 120),
        }

        # Метрики производительности
        self._metrics = {
            "total_runs": 0,
            "successful_runs": 0,
            "failed_runs": 0,
            "total_duration": 0.0,
            "stage_durations": {
                "script": [],
                "tts": [],
                "whisper": [],
                "ffmpeg": [],
                "drive": [],
            },
        }

    def _check_resources(self) -> None:
        """Проверяет доступные ресурсы перед запуском тяжёлого рендера."""
        cpu = psutil.cpu_percent(interval=0.5)
        mem = psutil.virtual_memory()
        free_mb = mem.available / (1024 * 1024)

        if cpu > self._max_cpu_percent:
            raise ResourceLimitExceeded(
                f"CPU {cpu:.1f}% > лимита {self._max_cpu_percent}%"
            )
        if mem.percent > self._max_memory_percent:
            raise ResourceLimitExceeded(
                f"RAM {mem.percent:.1f}% > лимита {self._max_memory_percent}%"
            )
        if free_mb < self._min_free_memory_mb:
            raise ResourceLimitExceeded(
                f"Свободно RAM {free_mb:.0f} МБ < минимума {self._min_free_memory_mb} МБ"
            )

        log.debug("[VIDEO] Ресурсы OK: CPU %.1f%%, RAM %.1f%%, свободно %.0f МБ",
                  cpu, mem.percent, free_mb)

    async def _run_with_timeout(self, coro, timeout: float, stage: str):
        """Запускает корутину с таймаутом и замером времени."""
        start = time.monotonic()
        try:
            result = await asyncio.wait_for(coro, timeout=timeout)
            elapsed = time.monotonic() - start
            self._metrics["stage_durations"][stage].append(elapsed)
            log.debug("[VIDEO] Этап %s завершён за %.1fс", stage, elapsed)
            return result
        except asyncio.TimeoutError:
            elapsed = time.monotonic() - start
            self._metrics["stage_durations"][stage].append(elapsed)
            raise VideoPipelineError(f"Таймаут этапа {stage} ({timeout}с)") from None

    async def _generate_script(self, news: dict, model: str) -> dict:
        """Сценарий и заголовок через LLM (JSON) с повторными попытками."""
        last_err: Exception | None = None
        for attempt in range(1, 4):
            try:
                return await self._ollama.video_script(
                    model,
                    news.get("title") or "",
                    news.get("description") or "",
                    news.get("source") or "",
                    news.get("category") or "",
                )
            except OllamaError as exc:
                last_err = exc
                log.warning("[VIDEO] Сценарий #%s: попытка %d/3 не удалась (%s)",
                            news.get("id"), attempt, exc)
                await asyncio.sleep(3 * attempt)
        raise VideoPipelineError(
            f"Генерация сценария не удалась: {last_err}"
        ) from last_err

    def _write_photos(self, news: dict, work_dir: Path) -> list[Path]:
        """Сохраняет фото новости (bytes) во временные файлы для FFmpeg."""
        photo_bytes = news.get("photos") or []
        paths: list[Path] = []
        for i, data in enumerate(photo_bytes[: self._cfg.max_video_photos]):
            if not data:
                continue
            p = work_dir / f"photo_{i}.jpg"
            p.write_bytes(data)
            paths.append(p)
        return paths

    async def _detect_game(self, news: dict) -> GameEntity:
        """Определяет игру по новости через локальную LLM."""
        try:
            detector = GameEntityDetector(self._ollama)
            return await detector.detect(
                news.get("title") or "", news.get("description") or ""
            )
        except Exception:
            log.warning("[MEDIA] Ошибка детекта игры — пропускаю", exc_info=True)
            return GameEntity()

    async def _select_media(self, news: dict, work_dir: Path) -> tuple[list[Path], list[Path]]:
        """Выбирает и скачивает медиа-ассеты (Steam/YouTube/Local/Fallback).

        Возвращает (image_paths, video_paths) — локальные пути для видеоряда.
        """
        media_dir = work_dir / "media"
        media_dir.mkdir(parents=True, exist_ok=True)

        game = await self._detect_game(news)
        planner = MediaSourcePlanner(
            self._cfg.video_source,
            steam_enabled=self._cfg.steam_enabled,
            youtube_enabled=self._cfg.youtube_enabled,
        )
        plan = planner.plan(news.get("id"), game=game)

        providers = build_providers(self._cfg)
        assets = []
        try:
            # Приоритет источника из плана
            primary = providers.get(plan.preferred_source)
            if primary:
                assets += await primary.search(plan)
            # Видео ищем также у остальных провайдеров (видеоряд приоритетнее)
            for name in plan.fallback_sources:
                p = providers.get(name)
                if p and name != plan.preferred_source:
                    assets += await p.search(plan)
        except Exception:
            log.warning("[MEDIA] Ошибка поиска медиа", exc_info=True)
        finally:
            for p in providers.values():
                if hasattr(p, "close"):
                    try:
                        await p.close()
                    except Exception:
                        pass

        ranked = rank_candidates(assets, plan)
        # Видео Steam приоритетнее YouTube (официальные трейлеры).
        # Для видеоряда нужны ТОЛЬКО видео-ассеты.
        ranked_video = [a for a in ranked if a.source_type == "video"]
        ranked_video.sort(key=lambda a: (
            a.source != "steam",
            -a.quality,
        ))
        log.info("[MEDIA] Источник=%s, видеокандидатов=%d",
                 plan.preferred_source, len(ranked_video))

        video_paths: list[Path] = []
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            for a in ranked_video:
                if video_paths:
                    break
                if a.source == "youtube":
                    vp = await self._download_youtube_video(a.source_url, media_dir)
                else:
                    vp = await self._download_stream_video(a.source_url, a.asset_id, media_dir)
                if vp:
                    video_paths.append(vp)
        if video_paths:
            log.info("[MEDIA] Скачано видео: %d", len(video_paths))
        return [], video_paths

    async def _download_youtube_video(self, url: str, media_dir: Path) -> Path | None:
        """Скачивает YouTube-видео через yt-dlp (720p, лимит размера и времени)."""
        import os
        import sys
        import tempfile

        max_bytes = self._cfg.ytdlp_max_mb * 1024 * 1024
        fd, out_path = tempfile.mkstemp(suffix=".mp4")
        os.close(fd)
        os.unlink(out_path)  # mkstemp создаёт пустой файл — yt-dlp примет его за скачанный
        try:
            cmd = [
                sys.executable, "-m", "yt_dlp",
                "--no-playlist",
                "--extractor-args", "youtube:player_client=android",
                "-f", (
                    f"bestvideo[height<={self._cfg.ytdlp_height}][ext=mp4]"
                    f"+bestaudio[ext=m4a]/18/best[height<={self._cfg.ytdlp_height}]/best"
                ),
                "--max-filesize", f"{self._cfg.ytdlp_max_mb}M",
                "--merge-output-format", "mp4",
                "-o", out_path,
                url,
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(proc.wait(), timeout=self._cfg.ytdlp_timeout)
            except asyncio.TimeoutError:
                proc.kill()
                log.warning("yt-dlp не уложился в %d с для %s", self._cfg.ytdlp_timeout, url)
                return None
            if proc.returncode != 0:
                log.warning("yt-dlp завершился с кодом %d для %s", proc.returncode, url)
                return None
            src = Path(out_path)
            if not src.exists() or src.stat().st_size == 0:
                return None
            dest = media_dir / f"youtube_video.mp4"
            import shutil

            shutil.move(str(src), str(dest))
            return dest
        finally:
            Path(out_path).unlink(missing_ok=True)

    async def _download_stream_video(
        self, url: str, asset_id: str, media_dir: Path
    ) -> Path | None:
        """Скачивает видео: m3u8/mpd через ffmpeg, прямой mp4 — через httpx."""
        if url.startswith("/") or url.startswith("file://") or "://" not in url:
            src = Path(url.replace("file://", ""))
            if src.exists():
                dest = media_dir / f"{asset_id}.mp4"
                import shutil

                shutil.copy2(src, dest)
                return dest
            return None
        dest = media_dir / f"{asset_id}.mp4"
        try:
            if ".m3u8" in url or ".mpd" in url:
                cmd = [
                    "ffmpeg", "-y", "-i", url,
                    "-c", "copy", "-bsf:a", "aac_adtstoasc",
                    str(dest),
                ]
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    await asyncio.wait_for(proc.wait(), timeout=180)
                except asyncio.TimeoutError:
                    proc.kill()
                    log.warning("[MEDIA] ffmpeg не уложился в 180 с для %s", url)
                    return None
                if proc.returncode != 0:
                    log.warning("[MEDIA] ffmpeg код %d для %s", proc.returncode, url)
                    return None
            else:
                async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:
                    async with client.stream("GET", url) as resp:
                        resp.raise_for_status()
                        with open(dest, "wb") as f:
                            async for chunk in resp.aiter_bytes():
                                f.write(chunk)
            if dest.exists() and dest.stat().st_size > 0:
                return dest
        except Exception:
            log.warning("[MEDIA] Не удалось скачать видео: %s", url, exc_info=True)
        return None

    async def process_news(self, news: dict, model: str,
                           photos: list[bytes] | None = None) -> dict:
        """Полный цикл генерации одного видео. Возвращает dict с результатом."""
        news_id = news.get("id")
        title = (news.get("title") or "Без названия")[:70]
        result = {"news_id": news_id, "title": title, "ready": False,
                  "steps": {}, "error": None, "mp4": None, "drive_url": None}

        # Проверка ресурсов перед стартом
        try:
            self._check_resources()
        except ResourceLimitExceeded as exc:
            result["error"] = f"Ресурсы: {exc}"
            log.warning("[VIDEO] #%d пропущено: %s", news_id, exc)
            return result

        work_dir = (
            Path(self._cfg.videos_dir)
            / datetime.now().strftime("%Y-%m-%d")
            / f"news_{news_id}"
        )
        work_dir.mkdir(parents=True, exist_ok=True)
        name = "video"

        try:
            # 1. Сценарий
            generated = await self._run_with_timeout(
                self._generate_script(news, model),
                self._timeouts["script"],
                "script",
            )
            result["script"] = generated["script"]
            result["headline"] = generated["headline"]
            result["steps"]["Сценарий"] = "OK"

            # 2. Озвучка
            wav = await self._run_with_timeout(
                asyncio.to_thread(self._tts.generate, generated["script"], work_dir, "video"),
                self._timeouts["tts"],
                "tts",
            )
            duration = get_wav_duration(wav)
            result["steps"]["TTS"] = "OK"

            # 3. Субтитры
            ass = await self._run_with_timeout(
                asyncio.to_thread(
                    self._whisper.make_subtitles, wav, generated["headline"],
                    duration, work_dir, "video",
                    style_mode=getattr(self._cfg, "subtitle_style_mode", "highlight"),
                    highlight_color=getattr(self._cfg, "subtitle_highlight_color", "&H0000FFFF"),
                    theme=getattr(self._cfg, "video_theme", "cyberpunk"),
                ),
                self._timeouts["whisper"],
                "whisper",
            )
            result["steps"]["Whisper"] = "OK"

            # 4. Видео (видеоряд из Steam/YouTube/Local media или фото новости)
            mp4 = work_dir / f"video.mp4"
            _, media_video_paths = await self._select_media(news, work_dir)
            photo_paths = []
            if not media_video_paths:
                photo_paths = self._write_photos(news, work_dir)

            if media_video_paths:
                result["steps"]["Медиа"] = f"OK ({len(media_video_paths)} видео)"
            elif photo_paths:
                result["steps"]["Медиа"] = f"OK ({len(photo_paths)} фото)"
            else:
                result["steps"]["Медиа"] = "фон"

            await self._run_with_timeout(
                asyncio.to_thread(
                    self._video.generate,
                    wav, ass, mp4,
                    photo_paths,
                    media_video_paths or None,
                ),
                self._timeouts["ffmpeg"],
                "ffmpeg",
            )
            result["steps"]["FFmpeg"] = "OK"
            result["mp4"] = str(mp4)

            # 5. Google Drive
            if self._uploader is not None:
                try:
                    date_str = datetime.now().strftime("%Y-%m-%d")
                    file_id = await self._run_with_timeout(
                        asyncio.to_thread(self._uploader.upload_auto, mp4, date_str),
                        self._timeouts["drive"],
                        "drive",
                    )
                    result["drive_url"] = self._uploader.make_shareable(file_id)
                    result["steps"]["Google Drive"] = "OK"
                except Exception as exc:
                    log.warning("[DRIVE] Ошибка загрузки: %s", exc)
                    result["steps"]["Google Drive"] = "ОШИБКА"
            else:
                result["steps"]["Google Drive"] = "ПРОПУЩЕН"

            result["ready"] = True
            log.info("[VIDEO] #%d «%s» — готово", news_id, title)
            return result
        except (VideoError, VideoPipelineError, ResourceLimitExceeded, Exception) as exc:
            result["error"] = str(exc)
            log.error("[VIDEO] #%d «%s» — ошибка: %s", news_id, title, exc)
            return result

    async def process_pending(self, limit: int = 3) -> list[dict]:
        """Обрабатывает видео-очередь: новости с video_status none/pending/failed."""
        if not self._cfg.video_enabled:
            log.info("[VIDEO] VIDEO_ENABLED=false — видео-очередь не обрабатывается")
            return []
        from storage import Storage

        storage = Storage(self._cfg.db_path)
        model = await self._ollama.check()
        results = []
        try:
            for row in storage.video_pending(limit):
                news = dict(row)
                news_id = news["id"]
                storage.set_video_status(news_id, "video_processing")
                news["photos"] = self._load_photos(storage, news)
                res = await self.process_news(news, model)
                if res["ready"]:
                    self._metrics["total_runs"] += 1
                    self._metrics["successful_runs"] += 1
                    storage.mark_video_ready(
                        news_id, res["mp4"], self._mp4_duration(res["mp4"]),
                        res.get("script", ""), res.get("headline", ""),
                    )
                    storage.mark_video_published(news_id, res.get("drive_url"))
                    if news.get("status") == "telegram_published":
                        storage.set_news_status(news_id, "completed")
                    if self._notifier:
                        from video.generator import format_tiktok_caption
                        await self._notifier.send_video_file(
                            res["mp4"],
                            format_tiktok_caption(news, headline=res.get("headline", ""), drive_url=res.get("drive_url", ""))
                        )
                else:
                    self._metrics["total_runs"] += 1
                    self._metrics["failed_runs"] += 1
                    storage.mark_video_failed(news_id, res["error"] or "неизвестная ошибка")
                results.append(res)
        finally:
            storage.close()
        return results

    async def generate_one(self, news_id: int, notify_owner: bool = False) -> dict:
        """Ручная генерация видео для конкретной новости (/generate, --generate-video)."""
        from storage import Storage

        storage = Storage(self._cfg.db_path)
        try:
            news = storage.get_news(news_id)
            if news is None:
                return {"error": f"Новость #{news_id} не найдена", "ready": False}
            model = await self._ollama.check()
            storage.set_video_status(news_id, "video_processing")
            news["photos"] = self._load_photos(storage, news)
            res = await self.process_news(news, model)
            if res["ready"]:
                self._metrics["total_runs"] += 1
                self._metrics["successful_runs"] += 1
                storage.mark_video_ready(
                    news_id, res["mp4"], self._mp4_duration(res["mp4"]),
                    res.get("script", ""), res.get("headline", ""),
                )
                storage.mark_video_published(news_id, res.get("drive_url"))
                if news.get("status") == "telegram_published":
                    storage.set_news_status(news_id, "completed")
                if notify_owner and self._notifier:
                    from video.generator import format_tiktok_caption
                    await self._notifier.send_video_file(
                        res["mp4"],
                        format_tiktok_caption(news, headline=res.get("headline", ""), drive_url=res.get("drive_url", ""))
                    )
            else:
                self._metrics["total_runs"] += 1
                self._metrics["failed_runs"] += 1
                storage.mark_video_failed(news_id, res["error"] or "неизвестная ошибка")
            return res
        finally:
            storage.close()

    @staticmethod
    def _load_photos(storage, news: dict) -> list[bytes]:
        """Фото новости для видео-фона: из news.photos, затем из post_queue."""
        photos = storage.load_news_photos(news)
        if photos:
            return photos
        row = storage.get_item_by_url(news.get("url") or "")
        if row is None:
            return []
        return row.get("photos") or []

    @staticmethod
    def _mp4_duration(mp4: str) -> float:
        import subprocess

        try:
            proc = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "csv=p=0", mp4],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
            )
            return float(proc.stdout.decode().strip() or 0)
        except Exception:
            return 0.0

    def get_metrics(self) -> dict:
        """Возвращает метрики производительности видео-пайплайна."""
        m = self._metrics.copy()
        for stage, durations in m["stage_durations"].items():
            if durations:
                m[f"avg_{stage}_duration"] = sum(durations) / len(durations)
                m[f"max_{stage}_duration"] = max(durations)
        if m["total_runs"] > 0:
            m["success_rate"] = m["successful_runs"] / m["total_runs"]
        else:
            m["success_rate"] = 0.0
        return m

    async def close(self) -> None:
        await self._ollama.close()


__all__ = ["VideoPipeline", "VideoPipelineError", "ResourceLimitExceeded"]