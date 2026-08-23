"""Высокоуровневый генератор озвучки.

Основной провайдер: Yandex SpeechKit (TTS_PROVIDER=yandex).
Локальные fallback: piper -> espeak-ng (TTS_PROVIDER=piper|espeak-ng|auto).

Принцип из спеки: при ошибке Yandex НЕ переключаемся автоматически —
бросаем ошибку, job получает status=failed.
"""

import logging
import shutil
import subprocess
from pathlib import Path

from config import Config
from tts.piper import PiperTTS, PiperError
from tts.yandex import YandexSpeechKitProvider, YandexTTSError

logger = logging.getLogger("tts")


class TTSError(RuntimeError):
    pass


class TTSProvider:
    """Абстракция TTS-провайдера."""

    name = "base"

    def is_available(self) -> bool:
        return True

    def synthesize(self, text: str, output_wav: Path) -> Path:
        raise NotImplementedError


def get_wav_duration(wav_path: Path) -> float:
    """Длительность WAV в секундах через ffprobe."""
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(wav_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    if proc.returncode != 0:
        raise TTSError("ffprobe не смог определить длительность WAV")
    return float(proc.stdout.decode().strip())


def _split_sentences(text: str) -> list[str]:
    """Разбивает текст на предложения (для espeak-ng лимита аргументов)."""
    import re
    parts = re.split(r"(?<=[.!?…])\s+", (text or "").strip())
    return [p for p in parts if p.strip()]


def _synthesize_espeak(text: str, dest: Path, speed: float = 1.0) -> Path:
    """Синтез через espeak-ng в WAV (фолбэк, когда Piper недоступен)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "espeak-ng",
        "-v", "ru",
        "-s", str(max(120, int(160 * speed))),
        "-w", str(dest),
        text,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
        raise TTSError(
            "espeak-ng не смог синтезировать речь: " + (result.stderr or "")[:200]
        )
    return dest


class _PiperProvider(TTSProvider):
    name = "piper"

    def __init__(self, cfg: Config) -> None:
        self.piper = PiperTTS(
            piper_bin=cfg.piper_bin,
            model_path=Path(cfg.piper_model_path),
            config_path=Path(cfg.piper_config_path),
            speed=cfg.tts_speed,
        )

    def is_available(self) -> bool:
        return self.piper.is_available() and self.piper.check_model()

    def synthesize(self, text: str, output_wav: Path) -> Path:
        return self.piper.synthesize(text, output_wav)


class _EspeakProvider(TTSProvider):
    name = "espeak-ng"

    def __init__(self, cfg: Config) -> None:
        self.speed = cfg.tts_speed

    def is_available(self) -> bool:
        return shutil.which("espeak-ng") is not None

    def synthesize(self, text: str, output_wav: Path) -> Path:
        return _synthesize_espeak(text, output_wav, speed=self.speed)


class _YandexProvider(TTSProvider):
    name = "yandex"

    def __init__(self, cfg: Config) -> None:
        self.provider = YandexSpeechKitProvider(
            api_key=cfg.yandex_api_key,
            folder_id=cfg.yandex_folder_id,
            voice=cfg.yandex_tts_voice,
            speed=cfg.yandex_tts_speed,
            format=cfg.yandex_tts_format,
            sample_rate=cfg.yandex_tts_sample_rate,
            emotion=cfg.yandex_tts_emotion,
        )

    def is_available(self) -> bool:
        return self.provider.is_available()

class _EdgeProvider(TTSProvider):
    name = "edge-tts"

    def __init__(self, cfg: Config) -> None:
        self.voice = getattr(cfg, "edge_tts_voice", "ru-RU-DmitryNeural")
        self.speed = cfg.tts_speed

    def is_available(self) -> bool:
        try:
            import edge_tts
            return True
        except ImportError:
            return False

    def synthesize(self, text: str, output_wav: Path) -> Path:
        import asyncio
        import edge_tts

        output_wav = Path(output_wav)
        output_wav.parent.mkdir(parents=True, exist_ok=True)
        mp3_tmp = output_wav.with_suffix(".tmp.mp3")

        rate_str = f"+{int((self.speed - 1.0) * 100)}%" if self.speed >= 1.0 else f"-{int((1.0 - self.speed) * 100)}%"

        async def _run():
            communicate = edge_tts.Communicate(text, self.voice, rate=rate_str)
            await communicate.save(str(mp3_tmp))

        asyncio.run(_run())

        if not mp3_tmp.exists() or mp3_tmp.stat().st_size == 0:
            raise TTSError("edge-tts не сгенерировал аудиофайл")

        proc = subprocess.run(
            ["ffmpeg", "-y", "-i", str(mp3_tmp), "-ar", "48000", "-ac", "1", str(output_wav)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            mp3_tmp.unlink()
        except OSError:
            pass

        if proc.returncode != 0 or not output_wav.exists() or output_wav.stat().st_size == 0:
            raise TTSError("Не удалось конвертировать MP3 edge-tts в WAV")
        return output_wav


class TTSEngine:
    """Генератор озвучки с выбором провайдера через TTS_PROVIDER."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._provider = self._resolve_provider()

    def _resolve_provider(self) -> TTSProvider:
        provider_name = (self.cfg.tts_provider or "auto").strip().lower()
        providers = {
            "edge": _EdgeProvider(self.cfg),
            "edge-tts": _EdgeProvider(self.cfg),
            "edgetts": _EdgeProvider(self.cfg),
            "yandex": _YandexProvider(self.cfg),
            "piper": _PiperProvider(self.cfg),
            "espeak-ng": _EspeakProvider(self.cfg),
        }
        if provider_name == "auto":
            # Приоритет по спеке: yandex -> piper -> espeak-ng
            for name in ("yandex", "piper", "espeak-ng"):
                p = providers[name]
                if p.is_available():
                    logger.info("[TTS] Выбран провайдер: %s", name)
                    return p
            raise TTSError("Нет доступного TTS: ни Yandex, ни Piper, ни espeak-ng.")
        if provider_name in providers:
            p = providers[provider_name]
            if not p.is_available():
                raise TTSError(
                    f"TTS_PROVIDER={provider_name}, но провайдер недоступен. "
                    "Проверьте ключи/настройки."
                )
            logger.info("[TTS] Выбран провайдер: %s", provider_name)
            return p
        raise TTSError(f"Неизвестный TTS_PROVIDER: {provider_name}")

    def is_available(self) -> bool:
        try:
            self._resolve_provider()
            return True
        except TTSError:
            return False

    @property
    def provider_name(self) -> str:
        return self._provider.name

    def generate(self, text: str, out_dir: Path, name: str) -> Path:
        """Создаёт WAV и возвращает путь."""
        text = (text or "").strip()
        if not text:
            raise TTSError("Пустой текст для озвучки")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        wav_path = out_dir / f"{name}.wav"

        from tts.normalizer import normalize_for_tts
        phonetic_text = normalize_for_tts(text, provider=self._provider.name)

        try:
            self._provider.synthesize(phonetic_text, wav_path)
        except (YandexTTSError, PiperError) as exc:
            # Спека: НЕ переключаться автоматически на другой TTS provider
            raise TTSError(str(exc)) from exc

        duration = get_wav_duration(wav_path)
        logger.info("[TTS] %s: OK (%.1f с)", self._provider.name, duration)
        return wav_path


__all__ = ["TTSEngine", "TTSError", "TTSProvider", "get_wav_duration"]