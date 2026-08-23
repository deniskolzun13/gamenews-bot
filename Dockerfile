FROM python:3.12-slim

# Установка системных зависимостей для сборки видео, TTS и субтитров
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    espeak-ng \
    fonts-dejavu-core \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Установка Python-зависимостей
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Копирование исходного кода
COPY . .

# Создание необходимых рабочих директорий
RUN mkdir -p data logs output/videos assets/music assets/piper assets/backgrounds

# Запуск бота
CMD ["python", "bot.py"]
