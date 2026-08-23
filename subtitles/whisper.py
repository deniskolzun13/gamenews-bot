"""Локальные субтитры через whisper-timestamped.

Создаёт крупные субтитры, разбитые на короткие фразы, синхронные с озвучкой.
Заголовок новости — сверху, фразы — снизу (вертикальное видео 9:16).
"""

import logging
import re
import threading
from pathlib import Path

logger = logging.getLogger("whisper")

_SUBTITLE_FONT = "DejaVu Sans"

VIDEO_THEMES = {
    "cyberpunk": {
        "name": "Cyberpunk Neon",
        "font": "DejaVu Sans",
        "sub_size": 74,
        "head_size": 98,
        "primary": "&H00FFFFFF",
        "outline_color": "&H00D000FF",  # Magenta neon outline
        "back_color": "&H90000000",
        "highlight_color": "&H00FFFF00",  # Cyan neon pop
        "outline": 5,
        "shadow": 2,
    },
    "breaking": {
        "name": "Breaking News",
        "font": "DejaVu Sans",
        "sub_size": 76,
        "head_size": 100,
        "primary": "&H0000FFFF",  # Bright Yellow
        "outline_color": "&H000000FF",  # Vivid Red outline
        "back_color": "&HB0000000",
        "highlight_color": "&H000000FF",  # Red pop
        "outline": 6,
        "shadow": 3,
    },
    "minimal": {
        "name": "Minimal Dark",
        "font": "DejaVu Sans",
        "sub_size": 68,
        "head_size": 92,
        "primary": "&H00FFFFFF",  # Crisp White
        "outline_color": "&H00000000",  # Soft Black
        "back_color": "&H60000000",
        "highlight_color": "&H0000D7FF",  # Gold/Amber
        "outline": 3,
        "shadow": 2,
    },
    "retro": {
        "name": "Retro Arcade",
        "font": "DejaVu Sans",
        "sub_size": 72,
        "head_size": 94,
        "primary": "&H0000FF00",  # Terminal Green
        "outline_color": "&H00002200",  # Dark Green outline
        "back_color": "&HA0000000",
        "highlight_color": "&H0000FFFF",  # Bright Yellow pop
        "outline": 4,
        "shadow": 2,
    },
}

_SUBTITLE_STYLE = (
    "Style: Subtitle,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,"
    "&H96000000,-1,0,0,0,100,100,0,0,1,4,2,2,40,40,120,1"
)

_HEADLINE_STYLE = (
    "Style: Headline,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,"
    "&H96000000,-1,0,0,0,100,100,0,0,1,4,3,5,40,40,300,1"
)

_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{subtitle_style}
{headline_style}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

_MAX_WORDS = 5
_MAX_LINE_DURATION = 2.6
_MIN_LINE_DURATION = 0.8

_WHISPER_MODEL = None
_MODEL_LOCK = threading.Lock()


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    centi = int(round(seconds * 100))
    h, rem = divmod(centi, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def _word_text(word) -> str:
    if isinstance(word, dict):
        return re.sub(r"^\s+|\s+$", "", word.get("text", ""))
    return re.sub(r"^\s+|\s+$", "", getattr(word, "text", ""))


def _w_start(word) -> float:
    return word["start"] if isinstance(word, dict) else word.start


def _w_end(word) -> float:
    return word["end"] if isinstance(word, dict) else word.end


def _group_words(words, max_words=_MAX_WORDS,
                 max_duration=_MAX_LINE_DURATION,
                 min_duration=_MIN_LINE_DURATION):
    """Группирует слова в короткие строки субтитров."""
    lines = []
    current = []
    start = None
    for word in words:
        if not current:
            current = [word]
            start = _w_start(word)
            continue
        span = _w_end(word) - start
        if len(current) >= max_words or (
            span > max_duration and _w_end(word) - start >= min_duration
        ):
            lines.append((start, _w_end(current[-1]), current))
            current = [word]
            start = _w_start(word)
        else:
            current.append(word)
    if current:
        lines.append((start, _w_end(current[-1]), current))
    return lines


def _merge_short_lines(lines, min_gap=0.25, max_words=_MAX_WORDS * 2):
    """Объединяет слишком короткие/близкие строки."""
    if len(lines) < 2:
        return lines
    merged = [list(lines[0])]
    for line in lines[1:]:
        prev_start, prev_end, prev_words = merged[-1]
        start, end, words = line
        prev_words = list(prev_words)
        if (len(prev_words) < 2 and (start - prev_end) < min_gap) or (
            len(prev_words) + len(words) <= max_words and (start - prev_end) < 0.12
        ):
            prev_words.extend(words)
            merged[-1] = (prev_start, max(prev_end, end), prev_words)
        else:
            merged.append([start, end, list(words)])
    return merged


class WhisperTranscriber:
    """Транскрипция WAV через faster-whisper (CTranslate2, слов с таймкодами)."""

    def __init__(self, model_size: str = "small", device: str = "cpu",
                 timeout: int = 300) -> None:
        self.model_size = model_size
        self.device = device
        self.timeout = timeout

    def _load_model(self):
        global _WHISPER_MODEL
        if _WHISPER_MODEL is not None:
            return _WHISPER_MODEL
        with _MODEL_LOCK:
            if _WHISPER_MODEL is None:
                from faster_whisper import WhisperModel

                logger.info("[WHISPER] Загрузка модели: %s (device=%s)",
                            self.model_size, self.device)
                _WHISPER_MODEL = WhisperModel(
                    self.model_size, device=self.device,
                    compute_type="int8", cpu_threads=4,
                )
        return _WHISPER_MODEL

    def get_words(self, audio_path: Path):
        """Возвращает список слов с таймкодами из WAV."""
        model = self._load_model()
        segments, info = model.transcribe(
            str(audio_path), language="ru", word_timestamps=True,
            vad_filter=True,
        )
        words = []
        for segment in segments:
            for word in segment.words:
                text = re.sub(r"^\s+|\s+$", "", word.word)
                if not text:
                    continue
                words.append(
                    {
                        "text": text,
                        "start": float(word.start),
                        "end": float(word.end),
                    }
                )
        return words

    def make_subtitles(self, audio_path: Path, headline: str,
                       total_duration: float, out_dir: Path,
                       name: str,
                       style_mode: str = "highlight",
                       highlight_color: str = "&H0000FFFF",
                       theme: str = "cyberpunk") -> Path:
        """Создаёт ASS-субтитры (заголовок сверху + фразы снизу).

        Поддерживает темы (cyberpunk, breaking, minimal, retro) и режимы подсветки.
        """
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ass_path = out_dir / f"{name}.ass"
        srt_path = out_dir / f"{name}.srt"

        theme_cfg = VIDEO_THEMES.get((theme or "cyberpunk").lower(), VIDEO_THEMES["cyberpunk"])
        active_hl = theme_cfg["highlight_color"] if highlight_color == "&H0000FFFF" else highlight_color

        try:
            words = self.get_words(audio_path)
        except Exception as exc:
            logger.warning("[WHISPER] Ошибка транскрипции (%s) — субтитры пустые", exc)
            words = []

        if not words:
            logger.warning("[WHISPER] Whisper не распознал речь — субтитры будут пустыми")
            lines = []
        else:
            grouped = _group_words(words)
            lines = _merge_short_lines(grouped)

        body = self._ass_body(
            lines, headline, total_duration,
            style_mode=style_mode, highlight_color=active_hl,
        )

        sub_style = (
            f"Style: Subtitle,{theme_cfg['font']},{theme_cfg['sub_size']},{theme_cfg['primary']},"
            f"&H000000FF,{theme_cfg['outline_color']},{theme_cfg['back_color']},-1,0,0,0,"
            f"100,100,0,0,1,{theme_cfg['outline']},{theme_cfg['shadow']},2,40,40,120,1"
        )
        head_style = (
            f"Style: Headline,{theme_cfg['font']},{theme_cfg['head_size']},{theme_cfg['primary']},"
            f"&H000000FF,{theme_cfg['outline_color']},{theme_cfg['back_color']},-1,0,0,0,"
            f"100,100,0,0,1,{theme_cfg['outline']},{theme_cfg['shadow']},5,40,40,300,1"
        )

        header = _ASS_HEADER.format(
            subtitle_style=sub_style,
            headline_style=head_style,
        )
        ass_path.write_text(header + body, encoding="utf-8")
        srt_path.write_text(self._srt_body(lines), encoding="utf-8")
        logger.info("[WHISPER] Субтитры (%s, тема=%s): OK (%d фраз)", style_mode, theme, len(lines))
        return ass_path

    def _ass_body(self, lines, headline: str, total_duration: float,
                  style_mode: str = "highlight",
                  highlight_color: str = "&H0000FFFF") -> str:
        events = []
        # Заголовок в начале видео
        hl_start = 0.0
        hl_end = min(5.0, total_duration * 0.4)
        if headline:
            hl_text = self._wrap_headline(headline)
            events.append(
                f"Dialogue: 0,{_ass_time(hl_start)},{_ass_time(hl_end)},"
                f"Headline,,0,0,0,,{hl_text}\n"
            )

        for line_start, line_end, words in lines:
            if not words:
                continue
            if style_mode == "highlight" and len(words) > 1:
                for i, active_word in enumerate(words):
                    w_start = line_start if i == 0 else _w_start(active_word)
                    w_end = line_end if i == len(words) - 1 else _w_start(words[i + 1])
                    if w_end <= w_start:
                        w_end = max(_w_end(active_word), w_start + 0.1)

                    formatted_words = []
                    for j, w in enumerate(words):
                        w_txt = self._escape(_word_text(w))
                        if j == i:
                            formatted_words.append(
                                f"{{\\c{highlight_color}\\b1\\t(0,70,\\fscx112\\fscy112)\\t(70,140,\\fscx100\\fscy100)}}{w_txt}{{\\c&H00FFFFFF&\\b0}}"
                            )
                        else:
                            formatted_words.append(w_txt)
                    text = " ".join(formatted_words)
                    events.append(
                        f"Dialogue: 0,{_ass_time(w_start)},{_ass_time(w_end)},"
                        f"Subtitle,,0,0,0,,{text}\n"
                    )
            else:
                text = " ".join(_word_text(w) for w in words)
                if not text:
                    continue
                events.append(
                    f"Dialogue: 0,{_ass_time(line_start)},{_ass_time(line_end)},"
                    f"Subtitle,,0,0,0,,{self._escape(text)}\n"
                )
        return "".join(events)

    def _srt_body(self, lines) -> str:
        def srt_time(seconds: float) -> str:
            seconds = max(0.0, seconds)
            ms = int(round((seconds - int(seconds)) * 1000))
            h, rem = divmod(int(seconds), 3600)
            m, s = divmod(rem, 60)
            return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

        blocks = []
        for index, (start, end, words) in enumerate(lines, start=1):
            text = " ".join(_word_text(w) for w in words)
            if not text:
                continue
            blocks.append(
                f"{index}\n{srt_time(start)} --> {srt_time(end)}\n{text}\n"
            )
        return "\n".join(blocks)

    @staticmethod
    def _escape(text: str) -> str:
        return text.replace("\n", r"\N")

    @staticmethod
    def _wrap_headline(headline: str) -> str:
        """Разбивает заголовок на строки ~16 символов для крупного шрифта."""
        headline = headline.strip().rstrip(".!")
        chars = list(headline)
        lines = []
        current = ""
        for ch in chars:
            current += ch
            if len(current) >= 16 and ch == " ":
                lines.append(current.strip())
                current = ""
        if current.strip():
            lines.append(current.strip())
        if not lines:
            lines = [headline]
        return r"\N".join(lines)[:200]


__all__ = ["WhisperTranscriber"]