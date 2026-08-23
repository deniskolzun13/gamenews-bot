"""Yandex SpeechKit v3 TTS через REST API (синтез в OggOpus/MP3/WAV).

Документация: https://yandex.cloud/ru/docs/speechkit/tts/rest
Endpoint: https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize (v1, ogg)
или v3: https://tts.api.cloud.yandex.net/tts/v3
"""

import logging
import subprocess
import time
from pathlib import Path

import httpx

logger = logging.getLogger("tts")

_TTS_V3_URL = "https://tts.api.cloud.yandex.net/tts/v3/utteranceSynthesis"
_TTS_V1_URL = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
_AUTH_URL = "https://iam.api.cloud.yandex.net/iam/v1/tokens"

# Голоса, у которых эмоциональная окраска не поддерживается
_NO_EMOTION_VOICES = {"oksana", "jane", "omazh", "zahar", "ermil"}

# Требования: максимум 5000 символов за запрос
_MAX_CHARS = 5000


class YandexTTSError(RuntimeError):
    pass


class YandexSpeechKitProvider:
    """Озвучка через Yandex SpeechKit. Не переключается на другой provider."""

    def __init__(self, api_key: str, folder_id: str, voice: str = "alena",
                 speed: float = 1.0, format: str = "oggopus",
                 sample_rate: int = 48000, emotion: str = "") -> None:
        self.api_key = api_key
        self.folder_id = folder_id
        self.voice = voice
        self.speed = speed
        self.format = format
        self.sample_rate = sample_rate
        self.emotion = emotion
        self._iam_token: str | None = None
        self._iam_expires_at: float = 0

    def _get_iam_token(self) -> str:
        """Возвращает заголовок авторизации.

        API-ключ используется напрямую (Authorization: Api-Key <ключ>).
        OAuth-токен (если указан в YANDEX_API_KEY в формате oauth://...) —
        обменивается на IAM-токен.
        """
        if self.api_key.startswith("oauth://"):
            oauth = self.api_key[len("oauth://"):]
            if self._iam_token and time.time() < self._iam_expires_at - 300:
                return self._iam_token
            resp = httpx.post(
                _AUTH_URL,
                json={"yandexPassportOauthToken": oauth},
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
            self._iam_token = data.get("iamToken", "")
            self._iam_expires_at = time.time() + float(data.get("expiresAt", 0) or 0)
            if not self._iam_token:
                raise YandexTTSError("Yandex IAM вернул пустой токен")
            return self._iam_token
        return self.api_key

    def is_available(self) -> bool:
        return bool(self.api_key and self.folder_id)

    def _request_audio(self, text: str, out_path: Path) -> None:
        """Синтез через REST. Возвращает бинарный аудиофайл (oggopus)."""
        if len(text) > _MAX_CHARS:
            text = text[:_MAX_CHARS]
        if self.api_key.startswith("oauth://"):
            auth = f"Bearer {self._get_iam_token()}"
        else:
            auth = f"Api-Key {self.api_key}"
        headers = {"Authorization": auth}
        # v1: form-параметры, ответ — бинарный аудиофайл
        params = {
            "text": text,
            "format": self.format,
            "lang": "ru-RU",
            "folderId": self.folder_id,
            "sampleRateHertz": str(self.sample_rate),
            "speed": str(self.speed),
            "voice": self.voice,
        }
        if self.emotion and self.voice.lower() not in _NO_EMOTION_VOICES:
            params["emotion"] = self.emotion

        with httpx.stream(
            "POST", _TTS_V1_URL, params=params, headers=headers, timeout=120
        ) as resp:
            resp.raise_for_status()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "wb") as f:
                for chunk in resp.iter_bytes():
                    f.write(chunk)

    @staticmethod
    def _to_wav(src: Path, dst: Path) -> None:
        """Приводит OggOpus к WAV через FFmpeg (единый формат для пайплайна)."""
        proc = subprocess.run(
            ["ffmpeg", "-y", "-i", str(src), "-ar", "48000", "-ac", "1",
             "-c:a", "pcm_s16le", str(dst)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
        )
        if proc.returncode != 0:
            raise YandexTTSError(
                "FFmpeg не смог конвертировать аудио Yandex: "
                + (proc.stderr.decode("utf-8", errors="replace")[-300:])
            )

    def synthesize(self, text: str, output_wav: Path) -> Path:
        """Озвучивает текст в WAV (моно 48000 Гц) и возвращает путь."""
        text = (text or "").strip()
        if not text:
            raise YandexTTSError("Пустой текст для озвучки")
        if not self.is_available():
            raise YandexTTSError(
                "Не удалось создать озвучку через Yandex SpeechKit: "
                "не заданы YANDEX_API_KEY / YANDEX_FOLDER_ID."
            )
        output_wav = Path(output_wav)
        output_wav.parent.mkdir(parents=True, exist_ok=True)

        raw = output_wav.with_suffix("." + (self.format or "oggopus"))
        try:
            self._request_audio(text, raw)
        except (httpx.HTTPError, httpx.TimeoutException) as exc:
            raise YandexTTSError(
                f"Не удалось создать озвучку через Yandex SpeechKit: {exc}"
            ) from exc
        if not raw.exists() or raw.stat().st_size == 0:
            raise YandexTTSError(
                "Не удалось создать озвучку через Yandex SpeechKit: "
                "пустой ответ от сервиса."
            )

        self._to_wav(raw, output_wav)
        return output_wav


__all__ = ["YandexSpeechKitProvider", "YandexTTSError"]