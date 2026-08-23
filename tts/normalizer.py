"""Модуль нормализации и расстановки фонетических ударений для TTS.

Преобразует иностранные названия игр, компаний, сокращения и геймерский сленг
в фонетически точный русский текст с правильным ударением.
"""
import re

# Словарь геймерских брендов, студий и платформ
_COMPANIES_AND_PLATFORMS = {
    r"\bPlayStation\s*5\b|\bPS5\b": "Плейст+ейшн пять",
    r"\bPlayStation\s*4\b|\bPS4\b": "Плейст+ейшн четыре",
    r"\bPlayStation\b": "Плейст+ейшн",
    r"\bXbox\s*Series\s*X\b": "Иксб+окс с+ериес икс",
    r"\bXbox\s*Series\s*S\b": "Иксб+окс с+ериес эс",
    r"\bXbox\s*Series\b": "Иксб+окс с+ериес",
    r"\bXbox\s*One\b": "Иксб+окс ван",
    r"\bXbox\b": "Иксб+окс",
    r"\bNintendo\s*Switch\b": "Нинт+ендо Свитч",
    r"\bNintendo\b": "Нинт+ендо",
    r"\bSteam\b": "Стим",
    r"\bEpic\s*Games\s*Store\b|\bEGS\b": "Эпик Геймс Стор",
    r"\bEpic\s*Games\b": "Эпик Геймс",
    r"\bUbisoft\b": "Юбис+офт",
    r"\bRockstar\s*Games\b|\bRockstar\b": "Р+окстар",
    r"\bBethesda\b": "Бет+езда",
    r"\bElectronic\s*Arts\b|\bEA\b": "И-Эй",
    r"\bCD\s*Projekt\s*RED\b|\bCDPR\b": "СД Пр+оджект Ред",
    r"\bInsomniac\s*Games\b|\bInsomniac\b": "Инс+омниак Геймс",
    r"\bCapcom\b": "К+апком",
    r"\bBlizzard\b": "Бл+иззард",
    r"\bActivision\b": "Активижн",
    r"\bValve\b": "Вэлв",
    r"\bSony\b": "С+они",
    r"\bNvidia\b": "Нв+идиа",
    r"\bAMD\b": "А-эм-д+э",
    r"\bGeForce\b": "Джиф+орс",
    r"\bRTX\b": "Р-Т-Икс",
    r"\bGTX\b": "Джи-Т-Икс",
    r"\bUnreal\s*Engine\s*5\b|\bUE5\b": "Анр+иал Энджин пять",
    r"\bUnreal\s*Engine\b": "Анр+иал Энджин",
}

# Словарь названий популярных игр
_GAMES = {
    r"\bMarvel['’]?s\s*Wolverine\b|\bWolverine\b": "Вулвер+ин",
    r"\bMarvel['’]?s\s*Spider-Man\s*2\b": "Сп+айдер-Мэн два",
    r"\bMarvel['’]?s\s*Spider-Man\b|\bSpider-Man\b": "Сп+айдер-Мэн",
    r"\bGTA\s*6\b|\bGTA\s*VI\b": "Гэ-Тэ-А шесть",
    r"\bGTA\s*5\b|\bGTA\s*V\b": "Гэ-Тэ-А пять",
    r"\bGTA\b": "Гэ-Тэ-А",
    r"\bGrand\s*Theft\s*Auto\b": "Гранд Зефт +Ауто",
    r"\bS\.T\.A\.L\.K\.E\.R\.\s*2\b|\bSTALKER\s*2\b|\bStalker\s*2\b": "Ст+алкер два",
    r"\bS\.T\.A\.L\.K\.E\.R\.\b|\bSTALKER\b|\bStalker\b": "Ст+алкер",
    r"\bCyberpunk\s*2077\b": "Сайберп+анк двадцать семьдесят семь",
    r"\bCyberpunk\b": "Сайберп+анк",
    r"\bThe\s*Witcher\s*3\b|\bWitcher\s*3\b": "В+итчер три",
    r"\bThe\s*Witcher\b|\bWitcher\b": "В+итчер",
    r"\bElden\s*Ring\b": "Элден Ринг",
    r"\bDark\s*Souls\b": "Дарк С+оулс",
    r"\bGod\s*of\s*War\b": "Год оф Вор",
    r"\bCall\s*of\s*Duty\b": "Колл оф Дь+юти",
    r"\bBattlefield\b": "Батлф+илд",
    r"\bAssassin['’]?s\s*Creed\b": "Асс+ассинс Крид",
    r"\bHalf-Life\s*3\b": "Хаф-Лайф три",
    r"\bHalf-Life\s*2\b": "Хаф-Лайф два",
    r"\bHalf-Life\b": "Хаф-Лайф",
    r"\bDota\s*2\b": "Д+ота два",
    r"\bDota\b": "Д+ота",
    r"\bCounter-Strike\s*2\b|\bCS2\b|\bCS\s*2\b": "Кс два",
    r"\bCS:GO\b|\bCSGO\b": "Кс го",
    r"\bCounter-Strike\b": "К+аунтер Стр+айк",
    r"\bMinecraft\b": "М+айнкрафт",
    r"\bRoblox\b": "Р+облокс",
    r"\bFortnite\b": "Ф+ортнайт",
    r"\bThe\s*Last\s*of\s*Us\b|\bTLOU\b": "Зе Ласт оф Ас",
    r"\bRed\s*Dead\s*Redemption\s*2\b|\bRDR\s*2\b|\bRDR2\b": "Ред Дед Ред+емпшн два",
    r"\bRed\s*Dead\s*Redemption\b|\bRDR\b": "Ред Дед Ред+емпшн",
    r"\bBaldur['’]?s\s*Gate\s*3\b|\bBG3\b": "Б+алдурс Гейт три",
    r"\bBaldur['’]?s\s*Gate\b": "Б+алдурс Гейт",
}

# Терминология и аббревиатуры
_TERMS = {
    r"\bDLC\b|\bdlc\b": "ди-эл-с+и",
    r"\bFPS\b|\bfps\b": "кадров в секунду",
    r"\bRPG\b|\brpg\b": "эр-пэ-гэ",
    r"\bMMORPG\b": "эм-эм-о-эр-пэ-гэ",
    r"\bMMO\b": "эм-эм-о",
    r"\bPvP\b": "пвп",
    r"\bPvE\b": "пве",
    r"\bNPC\b": "нпс",
    r"\bPC\b": "ПК",
    r"\bVR\b": "ви-ар",
    r"\bAI\b": "ИИ",
    r"\bEarly\s*Access\b": "ранний доступ",
    r"\bBattle\s*Pass\b": "боевой пропуск",
    r"\bGame\s*Pass\b": "Гейм Пасс",
    r"\bRemake\b": "рим+ейк",
    r"\bRemaster\b": "рем+астер",
}

# Числа, сокращения и валюты
_SYMBOLS_AND_UNITS = {
    r"(\d+)\s*₽|(\d+)\s*руб\.?": r"\1\2 рублей",
    r"(\d+)\s*\$|(\d+)\s*USD": r"\1\2 долларов",
    r"(\d+)\s*€|(\d+)\s*EUR": r"\1\2 евро",
    r"(\d+)\s*₸|(\d+)\s*KZT": r"\1\2 тенге",
    r"(\d+)\s*₴|(\d+)\s*UAH": r"\1\2 гривен",
    r"\bмлн\.?\b": "миллионов",
    r"\bтыс\.?\b": "тысяч",
    r"\bмлрд\.?\b": "миллиардов",
    r"2026\s*год[а-я]*": "две тысячи двадцать шестом году",
    r"2025\s*год[а-я]*": "две тысячи двадцать пятом году",
    r"2024\s*год[а-я]*": "две тысячи двадцать четвёртом году",
}


def normalize_for_tts(text: str, provider: str = "edge") -> str:
    """Нормализует текст для TTS, расставляя ударения и фонетическую транскрипцию."""
    if not text:
        return ""

    res = text

    # 1. Применяем замены игровых названий
    for pattern, repl in _GAMES.items():
        res = re.sub(pattern, repl, res, flags=re.IGNORECASE)

    # 2. Применяем замены брендов и платформ
    for pattern, repl in _COMPANIES_AND_PLATFORMS.items():
        res = re.sub(pattern, repl, res, flags=re.IGNORECASE)

    # 3. Применяем термины и аббревиатуры
    for pattern, repl in _TERMS.items():
        res = re.sub(pattern, repl, res)

    # 4. Применяем единицы измерения, валюты и числа
    for pattern, repl in _SYMBOLS_AND_UNITS.items():
        res = re.sub(pattern, repl, res, flags=re.IGNORECASE)

    # 5. Для Edge-TTS знак '+' ударения не обязателен, удаляем его для гладкости
    if "edge" in provider.lower():
        res = res.replace("+", "")

    return res
