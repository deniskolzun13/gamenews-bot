"""Генератор вирусных тегов для TikTok, YouTube Shorts и Reels."""
import re

_BASE_TAGS = [
    "#игры", "#новостиигр", "#гейминг", "#игровыеновости",
    "#игрынапк", "#tiktokgaming", "#gaming", "#fyp", "#рек", "#рекомендации"
]

_GAME_PATTERNS = {
    r"wolverine|росомах": ["#wolverine", "#marvel", "#insomniac"],
    r"spider-?man|человек-?паук": ["#spiderman", "#marvel"],
    r"gta|гта": ["#gta6", "#gta", "#rockstargames"],
    r"stalker|сталкер": ["#stalker2", "#сталкер2", "#gsc"],
    r"witcher|ведьмак": ["#witcher", "#ведьмак", "#cdprojektred"],
    r"cyberpunk|киберпанк": ["#cyberpunk2077", "#киберпанк"],
    r"playstation|ps5|ps4|сони": ["#ps5", "#playstation"],
    r"xbox|иксбокс": ["#xbox", "#xboxseries"],
    r"steam|стим": ["#steam", "#pcgaming"],
    r"dota|дота": ["#dota2", "#дота2"],
    r"cs2|cs:go|кс\s*2|кс\s*го": ["#cs2", "#csgo"],
    r"minecraft|майнкрафт": ["#minecraft", "#майнкрафт"],
    r"roblox|роблокс": ["#roblox", "#роблокс"],
    r"fortnite|фортнайт": ["#fortnite", "#фортнайт"],
    r"half-?life": ["#halflife", "#valve"],
    r"elden\s*ring": ["#eldenring", "#fromsoftware"],
    r"assassin": ["#assassinscreed", "#ubisoft"],
    r"resident\s*evil": ["#residentevil", "#capcom"],
    r"silent\s*hill": ["#silenthill", "#konami"],
    r"fallout": ["#fallout", "#bethesda"],
    r"skyrim|elder\s*scrolls": ["#skyrim", "#tes"],
}


def generate_tiktok_tags(title: str, script: str = "") -> str:
    """Формирует строку вирусных хештегов для TikTok / Shorts."""
    content = f"{title or ''} {script or ''}".lower()
    specific_tags: list[str] = []

    for pattern, tags in _GAME_PATTERNS.items():
        if re.search(pattern, content, re.IGNORECASE):
            for t in tags:
                if t not in specific_tags:
                    specific_tags.append(t)

    all_tags = list(specific_tags)
    for bt in _BASE_TAGS:
        if bt not in all_tags:
            all_tags.append(bt)

    return " ".join(all_tags[:14])


def format_video_caption(title: str, script: str = "", drive_url: str | None = None, news_id: int | None = None) -> str:
    """Форматирует подпись под готовым видео с тегами для кликабельного копирования."""
    tags = generate_tiktok_tags(title, script)
    prefix = f"🎬 <b>AI-видео #{news_id}</b>\n" if news_id else "🎬 <b>AI-видео</b>\n"
    lines = [
        f"{prefix}«{title}»",
    ]
    if drive_url:
        lines.append(f"🔗 <a href='{drive_url}'>Скачать с Google Drive</a>")

    lines.append("")
    lines.append("🔥 <b>Теги для TikTok / Shorts:</b>")
    lines.append(f"<code>{tags}</code>")
    return "\n".join(lines)
