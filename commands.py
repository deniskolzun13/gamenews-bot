"""Управление ботом через личные сообщения: панель кнопок-плиток.

Владелец определяется автоматически: первый, кто напишет боту в личку, —
или через переменную OWNER_CHAT_ID в .env. Любое сообщение владельца
открывает панель управления: публикация сейчас, очередь, последний пост,
удаление, статистика, здоровье, свой пост, помощь. Посты на утверждение
приходят с кнопками «Опубликовать» / «Пропустить».
"""
import asyncio
import logging
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from aiogram import Bot
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)

from owner import load_owner, save_owner, verify_setup_code, generate_setup_code, transfer_ownership, log_auth_attempt, is_owner
from pipeline import NewsPipeline
from storage import Storage
from video_pipeline import VideoPipeline

log = logging.getLogger("commands")

MSK = ZoneInfo("Europe/Moscow")

PANEL = InlineKeyboardMarkup(inline_keyboard=[
    [
        InlineKeyboardButton(text="📥 Парсить новости", callback_data="collect"),
        InlineKeyboardButton(text="🚀 Опубликовать сейчас", callback_data="publish_now"),
    ],
    [
        InlineKeyboardButton(text="🎬 Генератор видео", callback_data="videos"),
        InlineKeyboardButton(text="📋 Очередь постов", callback_data="queue"),
    ],
    [
        InlineKeyboardButton(text="📰 Все новости", callback_data="news"),
        InlineKeyboardButton(text="👁 Последний пост", callback_data="last"),
    ],
    [
        InlineKeyboardButton(text="✍️ Свой пост", callback_data="post"),
        InlineKeyboardButton(text="📊 Статистика", callback_data="stats"),
    ],
    [
        InlineKeyboardButton(text="💚 Здоровье бота", callback_data="health"),
        InlineKeyboardButton(text="❓ Помощь", callback_data="help"),
    ],
])

HELP_TEXT = (
    "Управление ботом — кнопки: напишите любое сообщение, появится панель.\n\n"
    "Команды тоже работают:\n"
    "/collect — собрать новости со всех источников в очередь\n"
    "/publish_now — обработать и опубликовать одну свежую новость\n"
    "/news — список всех новостей с id и статусами\n"
    "/stats — статистика: опубликовано постов, очередь\n"
    "/next — когда следующий пост из очереди\n"
    "/videos — список сгенерированных видео\n"
    "/generate <id> — сгенерировать видео для новости #id\n"
    "/retry <id> — повторить видео для новости #id (если была ошибка)\n"
    "/status — статусы новостей (Telegram + видео)\n"
    "/settings — текущие настройки (видео, TTS, Whisper, очередь)\n"
    "/rewrite <id> — переписать пост с помощью LLM\n"
    "/shorter <id> — сделать пост короче и лаконичнее\n"
    "/funnier <id> — добавить больше геймерского юмора\n"
    "/health — здоровье бота: Ollama, БД, ошибки за сутки\n"
    "/help — список команд\n\n"
    "Посты перед публикацией приходят вам на утверждение с кнопками "
    "«Опубликовать» / «Пропустить»."
)


def _fmt(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(MSK).strftime("%d.%m %H:%M")
    except ValueError:
        return iso


class CommandLoop:
    def __init__(self, cfg, pipeline: NewsPipeline, video_pipeline: VideoPipeline | None = None):
        self._cfg = cfg
        self._pipeline = pipeline
        self._video_pipeline = video_pipeline
        self._storage = Storage(cfg.db_path)
        self._bot = Bot(token=cfg.telegram_token)
        self._owner_id = load_owner(cfg.db_path)
        self._awaiting_post = False
        self._awaiting_review_text = None
        self._pending_polls: dict[int, dict] = {}
        self._pending_voice_post: str | None = None

    async def run(self) -> None:
        offset = 0
        while True:
            try:
                updates = await self._bot.get_updates(
                    offset=offset, timeout=25,
                    allowed_updates=["message", "callback_query"],
                )
                for upd in updates:
                    offset = upd.update_id + 1
                    if upd.callback_query:
                        await self._handle_callback(upd.callback_query)
                    else:
                        await self._handle(upd)
            except Exception:
                log.exception("Ошибка цикла команд")
            await asyncio.sleep(1)

    async def _handle(self, upd: Update) -> None:
        msg = upd.message
        if not msg or msg.chat.type != "private":
            return
        if msg.voice:
            if self._owner_id and msg.chat.id == self._owner_id:
                await self._handle_voice(msg)
            return
        if not msg.text:
            return
        if self._owner_id is None:
            # Попытка верификации через код настройки
            parts = msg.text.strip().split()
            if len(parts) == 2 and parts[0] == "/start":
                input_code = parts[1]
                if verify_setup_code(self._cfg.db_path, input_code):
                    self._owner_id = msg.chat.id
                    save_owner(self._cfg.db_path, msg.chat.id)
                    log_auth_attempt(msg.chat.id, True, "setup_code")
                    await self._send(msg.chat.id, "Ты теперь владелец бота.")
                    await self._send(msg.chat.id, "Управление ботом:", keyboard=PANEL)
                    return
                else:
                    log_auth_attempt(msg.chat.id, False, "invalid_setup_code")
            # Старый способ через OWNER_SETUP_CODE (для совместимости)
            setup_code = self._cfg.owner_setup_code
            if setup_code and msg.text.strip() == f"/start {setup_code}":
                self._owner_id = msg.chat.id
                save_owner(self._cfg.db_path, msg.chat.id)
                log_auth_attempt(msg.chat.id, True, "legacy_setup_code")
                await self._send(msg.chat.id, "Ты теперь владелец бота.")
                await self._send(msg.chat.id, "Управление ботом:", keyboard=PANEL)
                return
            await self._send(
                msg.chat.id,
                "Владелец ещё не настроен. Укажите OWNER_CHAT_ID или "
                "OWNER_SETUP_CODE и отправьте /start <код>.",
            )
            return
        if msg.chat.id != self._owner_id:
            return

        if self._awaiting_post:
            self._awaiting_post = False
            ok = await self._pipeline.publish_text_post(msg.text)
            await self._send(
                msg.chat.id,
                "Опубликовано в канал." if ok else "Не удалось опубликовать — проверьте журнал.",
            )
            return

        if self._awaiting_review_text:
            queue_id = self._awaiting_review_text
            self._awaiting_review_text = False
            ok = await self._pipeline.review_update_text(queue_id, msg.text)
            await self._send(
                msg.chat.id,
                f"✅ Текст поста #{queue_id} обновлён." if ok else "❌ Ошибка обновления текста.",
            )
            await self._send_review_batch(msg.chat.id)
            return

        parts = msg.text.strip().split()
        if not parts:
            await self._send(msg.chat.id, "Управление ботом:", keyboard=PANEL)
            return
        cmd = parts[0].lower()
        if cmd == "/collect":
            reply = await self._cmd_collect()
            await self._send(msg.chat.id, reply)
        elif cmd == "/news":
            await self._send(msg.chat.id, await self._cmd_news())
        elif cmd == "/publish_now":
            reply = await self._cmd_publish_now()
            await self._send(msg.chat.id, reply)
        elif cmd == "/stats":
            await self._send(msg.chat.id, await self._cmd_stats())
        elif cmd == "/next":
            await self._send(msg.chat.id, await self._cmd_next())
        elif cmd == "/health":
            await self._send(msg.chat.id, await self._cmd_health())
        elif cmd == "/videos":
            await self._send_videos_menu(msg.chat.id)
        elif cmd == "/generate":
            await self._send(msg.chat.id, await self._cmd_generate(parts))
        elif cmd == "/retry":
            await self._send(msg.chat.id, await self._cmd_retry(parts))
        elif cmd == "/status":
            await self._send(msg.chat.id, await self._cmd_status())
        elif cmd == "/settings":
            await self._send(msg.chat.id, await self._cmd_settings())
        elif cmd == "/rewrite":
            await self._send(msg.chat.id, await self._cmd_ai_edit(parts, "rewrite"))
        elif cmd == "/shorter":
            await self._send(msg.chat.id, await self._cmd_ai_edit(parts, "shorter"))
        elif cmd == "/funnier":
            await self._send(msg.chat.id, await self._cmd_ai_edit(parts, "funnier"))
        elif cmd == "/transfer_ownership":
            await self._send(msg.chat.id, await self._cmd_transfer_ownership(parts))
        elif cmd in ("/help", "/start"):
            await self._send(msg.chat.id, HELP_TEXT)
            await self._send(msg.chat.id, "Управление ботом:", keyboard=PANEL)
        elif cmd.startswith("/"):
            await self._send(msg.chat.id, "Неизвестная команда. /help — список.")
        else:
            await self._send(msg.chat.id, "Управление ботом:", keyboard=PANEL)

    async def _handle_callback(self, cb: CallbackQuery) -> None:
        if cb.from_user.id != self._owner_id:
            await self._bot.answer_callback_query(cb.id, text="Нет доступа")
            return

        # Удаляем сообщение с меню или постом после нажатия на кнопку для чистоты чата
        if cb.message:
            try:
                await self._bot.delete_message(
                    chat_id=cb.message.chat.id,
                    message_id=cb.message.message_id,
                )
            except Exception:
                pass

        data = cb.data or ""
        try:
            if data.startswith("pub:"):
                ok = await self._pipeline.publish_approved(int(data.split(":", 1)[1]))
                await self._bot.answer_callback_query(
                    cb.id, text="Опубликован" if ok else "Пост уже обработан"
                )
            elif data.startswith("skip:"):
                ok = self._pipeline.skip_approved(int(data.split(":", 1)[1]))
                await self._bot.answer_callback_query(
                    cb.id, text="Пропущен" if ok else "Пост уже обработан"
                )
            elif data == "collect":
                await self._bot.answer_callback_query(cb.id, text="Сбор новостей запущен…")
                reply = await self._cmd_collect()
                await self._send(cb.message.chat.id, reply)
            elif data == "publish_now":
                await self._bot.answer_callback_query(cb.id)
                await self._send(cb.message.chat.id, await self._cmd_publish_now())
            elif data == "post":
                await self._bot.answer_callback_query(cb.id)
                self._awaiting_post = True
                await self._send(cb.message.chat.id, "Пришли текст поста — опубликую в канал.")
            elif data == "queue":
                await self._bot.answer_callback_query(cb.id)
                await self._send_queue(cb.message.chat.id)
            elif data.startswith("qpub:"):
                ok = await self._pipeline.publish_approved(int(data.split(":", 1)[1]))
                await self._bot.answer_callback_query(cb.id, text="Опубликован" if ok else "Пост недоступен")
            elif data.startswith("qdelay:"):
                ok = self._pipeline.postpone_queue_item(int(data.split(":", 1)[1]))
                await self._bot.answer_callback_query(cb.id, text="Перенесён на час" if ok else "Пост недоступен")
            elif data.startswith("qdrop:"):
                ok = self._pipeline.skip_approved(int(data.split(":", 1)[1]))
                await self._bot.answer_callback_query(cb.id, text="Удалён" if ok else "Пост недоступен")
            elif data == "news":
                await self._bot.answer_callback_query(cb.id)
                await self._send(cb.message.chat.id, await self._cmd_news())
            elif data == "last":
                await self._bot.answer_callback_query(cb.id)
                await self._send(cb.message.chat.id, self._cmd_last())
            elif data == "delete_last":
                await self._bot.answer_callback_query(cb.id)
                await self._send(cb.message.chat.id, await self._cmd_delete_last())
            elif data == "stats":
                await self._bot.answer_callback_query(cb.id)
                await self._send(cb.message.chat.id, await self._cmd_stats())
            elif data == "health":
                await self._bot.answer_callback_query(cb.id)
                await self._send(cb.message.chat.id, await self._cmd_health())
            elif data == "videos":
                await self._bot.answer_callback_query(cb.id)
                await self._send_videos_menu(cb.message.chat.id)
            elif data == "vtheme_menu":
                await self._bot.answer_callback_query(cb.id)
                await self._send_theme_menu(cb.message.chat.id)
            elif data.startswith("vset_theme:"):
                theme_name = data.split(":", 1)[1]
                self._cfg.video_theme = theme_name
                await self._bot.answer_callback_query(cb.id, text=f"🎨 Стиль видео: {theme_name.capitalize()}")
                await self._send_videos_menu(cb.message.chat.id)
            elif data.startswith("vpub:"):
                nid = int(data.split(":", 1)[1])
                await self._bot.answer_callback_query(cb.id, text="🚀 Публикация в канал...")
                await self._handle_video_publish_to_channel(cb.message.chat.id, nid)
            elif data.startswith("vpoll:"):
                nid = int(data.split(":", 1)[1])
                await self._bot.answer_callback_query(cb.id, text="📊 Создание опроса...")
                await self._handle_poll_generation(cb.message.chat.id, nid)
            elif data.startswith("vpubpoll:"):
                nid = int(data.split(":", 1)[1])
                await self._bot.answer_callback_query(cb.id, text="🚀 Отправка опроса в канал...")
                await self._handle_poll_publish(cb.message.chat.id, nid)
            elif data == "pub_voice_post":
                await self._bot.answer_callback_query(cb.id, text="🚀 Публикация поста...")
                await self._handle_publish_voice_post(cb.message.chat.id)
            elif data.startswith("vgen:"):
                nid = int(data.split(":", 1)[1])
                await self._bot.answer_callback_query(cb.id, text=f"⏳ Запуск генерации видео #{nid}...")
                await self._handle_generate_video(cb.message.chat.id, nid)
            elif data.startswith("vplay:"):
                nid = int(data.split(":", 1)[1])
                await self._bot.answer_callback_query(cb.id, text=f"Отправка видео #{nid}...")
                await self._handle_play_video(cb.message.chat.id, nid)
            elif data == "vgen_all":
                await self._bot.answer_callback_query(cb.id, text="Запуск генерации очереди...")
                await self._handle_generate_all(cb.message.chat.id)
            elif data.startswith("vnoop:"):
                await self._bot.answer_callback_query(cb.id, text="Видео сейчас рендерится...")
            elif data == "help":
                await self._bot.answer_callback_query(cb.id)
                await self._send(cb.message.chat.id, HELP_TEXT)
            elif data.startswith("rapprove:"):
                await self._handle_review_approve(cb, int(data.split(":", 1)[1]))
            elif data.startswith("rreject:"):
                await self._handle_review_reject(cb, int(data.split(":", 1)[1]))
            elif data.startswith("redit:"):
                await self._handle_review_edit(cb, int(data.split(":", 1)[1]))
            elif data.startswith("rrmphoto:"):
                await self._handle_review_remove_photo(cb, int(data.split(":", 1)[1]))
            elif data == "rdone":
                await self._handle_review_done(cb)
            else:
                await self._bot.answer_callback_query(cb.id)
        except Exception:
            log.exception("Ошибка обработки кнопки %s", data)

    async def _send(self, chat_id: int, text: str,
                    keyboard: InlineKeyboardMarkup | None = None) -> None:
        try:
            await self._bot.send_message(chat_id=chat_id, text=text, reply_markup=keyboard)
        except Exception:
            log.exception("Не удалось ответить в чат %s", chat_id)

    async def _cmd_collect(self) -> str:
        """Парсит новости со всех источников и ставит их в очередь."""
        try:
            results = await self._pipeline.process_all()
        except Exception as exc:
            log.exception("collect по команде")
            return f"Ошибка сбора: {exc}"
        lines = ["Сбор новостей завершён:"]
        total_found = total_queued = total_errors = 0
        for name, (found, queued, errors) in results.items():
            lines.append(f"  {name}: найдено {found}, в очередь {queued}, ошибок {errors}")
            total_found += found
            total_queued += queued
            total_errors += errors
        lines.append(f"Итого: найдено {total_found}, в очередь {total_queued}, ошибок {total_errors}")
        return "\n".join(lines)

    async def _cmd_news(self) -> str:
        """Список всех новостей с их id и статусами."""
        rows = self._storage.list_news(limit=100)
        if not rows:
            return "Новостей пока нет. Нажмите «Парсить новости» для сбора."
        statuses = {
            "new": "новая", "processing": "обработка", "telegram_ready": "ждёт публикации",
            "telegram_published": "опубликована", "completed": "готова", "rejected": "отклонена",
            "failed": "ошибка",
        }
        lines = [f"Новости ({len(rows)}):"]
        for r in rows:
            status = statuses.get(r["status"], r["status"])
            created = _fmt(r["created_at"]) if r["created_at"] else "—"
            title = (r["title"] or "")[:55]
            lines.append(f"#{r['id']} [{status}] {created} МСК — {title}")
        return "\n".join(lines)

    async def _cmd_publish_now(self) -> str:
        try:
            ok = await self._pipeline.publish_one_now()
        except Exception as exc:
            log.exception("publish_now по команде")
            return f"Ошибка: {exc}"
        if not ok:
            return "Свежих новостей нет — все уже опубликованы."
        await self._pipeline.publish_due(force=True)
        return "Готово: новость обработана и опубликована в канал."

    async def _cmd_stats(self) -> str:
        s = self._pipeline.stats()
        activity = self._pipeline.activity_stats()
        lines = [f"Опубликовано постов: {s['published']}"]
        lines.append(f"За сутки: {activity['day']}; за 7 дней: {activity['week']}")
        if activity["sources"]:
            lines.append("Источники за неделю: " + ", ".join(f"{name} — {count}" for name, count in activity["sources"]))
        if s["last_published_at"]:
            lines.append(f"Последний: {_fmt(s['last_published_at'])} МСК")
        if s["queued"]:
            lines.append(f"В очереди: {s['queued']} — следующий {_fmt(s['next_publish_at'])} МСК")
        else:
            lines.append("Очередь пуста")
        return "\n".join(lines)

    async def _cmd_next(self) -> str:
        s = self._pipeline.stats()
        if not s["queued"]:
            return "Очередь пуста — следующий пост появится после ближайшего сбора новостей."
        return f"В очереди {s['queued']} пост(ов). Следующий — {_fmt(s['next_publish_at'])} МСК."

    async def _cmd_ai_edit(self, parts: list[str], mode: str) -> str:
        if len(parts) < 2 or not parts[1].isdigit():
            return f"Использование: /{mode} <id поста в очереди>"
        qid = int(parts[1])
        row = self._storage._conn.execute(
            "SELECT id, title, text, url FROM post_queue WHERE id = ?", (qid,)
        ).fetchone()
        if not row:
            return f"Пост #{qid} в очереди не найден."
        try:
            model = await self._pipeline._ollama.check()
            if mode == "shorter":
                new_text = await self._pipeline._ollama.make_shorter(model, row["text"])
            elif mode == "funnier":
                new_text = await self._pipeline._ollama.make_funnier(model, row["text"])
            else:
                new_text = await self._pipeline._ollama.rewrite(
                    model, row["title"], row["text"],
                    style=getattr(self._cfg, "post_style", "geek"),
                )
            self._storage._conn.execute(
                "UPDATE post_queue SET text = ? WHERE id = ?", (new_text, qid)
            )
            self._storage._conn.commit()
            return f"✅ Пост #{qid} обновлён ({mode}):\n\n{new_text}"
        except Exception as exc:
            log.exception("Ошибка AI-редактирования")
            return f"❌ Ошибка: {exc}"

    async def _send_videos_menu(self, chat_id: int) -> None:
        """Интерактивное меню видео с кнопками генерации и скачивания."""
        rows = self._storage.news_available_for_video(limit=8)
        curr_theme = getattr(self._cfg, "video_theme", "cyberpunk")
        theme_names = {"cyberpunk": "🔴 Cyberpunk", "breaking": "⚡️ Breaking", "minimal": "⚫️ Minimal", "retro": "🎮 Retro"}
        theme_label = theme_names.get(curr_theme, curr_theme.capitalize())

        if not rows:
            await self._send(
                chat_id,
                "📭 Новостей пока нет. Нажмите «Парсить новости» в главном меню, чтобы собрать свежие новости для генерации видео.",
                keyboard=PANEL,
            )
            return

        lines = [
            f"🎬 <b>Генератор AI-видео (Shorts / Reels / TikTok)</b> | Стиль: <b>{theme_label}</b>\n",
            "Нажмите на кнопку новости, чтобы сгенерировать или посмотреть видео в 1 клик:\n",
        ]
        buttons_matrix = []

        for r in rows:
            nid = r["id"]
            title = (r["title"] or "Без названия")[:38]
            v_stat = r["video_status"]

            if v_stat in ("video_ready", "video_published"):
                status_icon = "✅"
                btn_text = f"▶️ #{nid} {title}"
                cb_data = f"vplay:{nid}"
            elif v_stat == "video_processing":
                status_icon = "⏳"
                btn_text = f"⏳ #{nid} (рендерится...)"
                cb_data = f"vnoop:{nid}"
            elif v_stat == "failed":
                status_icon = "❌"
                btn_text = f"🔁 #{nid} {title}"
                cb_data = f"vgen:{nid}"
            else:
                status_icon = "⚪️"
                btn_text = f"🎬 #{nid} {title}"
                cb_data = f"vgen:{nid}"

            lines.append(f"{status_icon} <b>#{nid}</b> {title}")
            buttons_matrix.append([InlineKeyboardButton(text=btn_text, callback_data=cb_data)])

        buttons_matrix.append([
            InlineKeyboardButton(text=f"🎨 Стиль: {theme_label}", callback_data="vtheme_menu"),
            InlineKeyboardButton(text="⚡️ Сгенерировать все", callback_data="vgen_all"),
        ])
        buttons_matrix.append([
            InlineKeyboardButton(text="🔄 Обновить список", callback_data="videos"),
            InlineKeyboardButton(text="« Главное меню", callback_data="help"),
        ])

        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons_matrix)
        await self._send(chat_id, "\n".join(lines), keyboard=keyboard)

    async def _handle_generate_video(self, chat_id: int, news_id: int) -> None:
        if self._video_pipeline is None:
            await self._send(chat_id, "❌ Видео отключено (VIDEO_ENABLED=false).")
            return
        news = self._storage.get_news(news_id)
        title = news.get("title") if news else f"#{news_id}"
        await self._send(
            chat_id,
            f"🎬 <b>Запущена генерация видео для #{news_id}:</b>\n«{title}»\n\n"
            "⏳ <i>Этапы: 1) Сценарий хука ➔ 2) Озвучка TTS ➔ 3) Караоке субтитры ➔ 4) Рендер с музыкой...</i>"
        )
        try:
            res = await self._video_pipeline.generate_one(news_id)
            if res.get("ready"):
                from video.generator import format_tiktok_caption
                mp4 = res.get("mp4")
                caption = format_tiktok_caption(news or {}, headline=res.get("headline", ""), drive_url=res.get("drive_url", ""))
                actions_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [
                        InlineKeyboardButton(text="📢 В канал", callback_data=f"vpub:{news_id}"),
                        InlineKeyboardButton(text="📊 Опрос", callback_data=f"vpoll:{news_id}"),
                    ],
                    [
                        InlineKeyboardButton(text="« Меню видео", callback_data="videos"),
                    ],
                ])
                if mp4 and os.path.exists(mp4):
                    try:
                        from aiogram.types import BufferedInputFile
                        with open(mp4, "rb") as f:
                            file_bytes = f.read()
                        video_file = BufferedInputFile(file_bytes, filename=f"video_{news_id}.mp4")
                        await self._bot.send_video(
                            chat_id=chat_id,
                            video=video_file,
                            caption=caption,
                            parse_mode="HTML",
                            reply_markup=actions_kb,
                        )
                    except Exception:
                        log.exception("Не удалось отправить MP4 в чат")
                        await self._send(chat_id, f"{caption}\n📁 Файл: <code>{mp4}</code>", keyboard=actions_kb)
                else:
                    await self._send(chat_id, f"{caption}\n📁 Файл: <code>{mp4}</code>", keyboard=actions_kb)
            else:
                err = res.get("error", "Неизвестная ошибка")
                retry_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text=f"🔁 Повторить #{news_id}", callback_data=f"vgen:{news_id}")],
                    [InlineKeyboardButton(text="« Меню видео", callback_data="videos")],
                ])
                await self._send(chat_id, f"❌ <b>Ошибка генерации для #{news_id}:</b>\n{err}", keyboard=retry_kb)
        except Exception as exc:
            log.exception("Ошибка при генерации видео")
            await self._send(chat_id, f"❌ <b>Сбой генерации:</b> {exc}")

    async def _handle_play_video(self, chat_id: int, news_id: int) -> None:
        news = self._storage.get_news(news_id)
        if not news:
            await self._send(chat_id, f"Новость #{news_id} не найдена.")
            return
        mp4 = news.get("video_path")
        if mp4 and os.path.exists(mp4):
            try:
                from aiogram.types import BufferedInputFile
                from video.generator import format_tiktok_caption
                with open(mp4, "rb") as f:
                    file_bytes = f.read()
                video_file = BufferedInputFile(file_bytes, filename=f"video_{news_id}.mp4")
                caption = format_tiktok_caption(news, headline=news.get("video_headline", ""), drive_url=news.get("google_drive_url", ""))
                actions_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [
                        InlineKeyboardButton(text="📢 В канал", callback_data=f"vpub:{news_id}"),
                        InlineKeyboardButton(text="📊 Опрос", callback_data=f"vpoll:{news_id}"),
                    ],
                    [
                        InlineKeyboardButton(text="« Меню видео", callback_data="videos"),
                    ],
                ])
                await self._bot.send_video(
                    chat_id=chat_id,
                    video=video_file,
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=actions_kb,
                )
            except Exception as exc:
                log.exception("Не удалось отправить существующий MP4")
                await self._send(chat_id, f"📁 Файл видео: <code>{mp4}</code>")
        else:
            await self._send(chat_id, f"⚠️ Видео-файл для #{news_id} не найден на диске. Нажмите сгенерировать заново:",
                             InlineKeyboardMarkup(inline_keyboard=[
                                 [InlineKeyboardButton(text=f"🎬 Сгенерировать #{news_id}", callback_data=f"vgen:{news_id}")],
                             ]))

    async def _send_theme_menu(self, chat_id: int) -> None:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="🔴 Cyberpunk Neon", callback_data="vset_theme:cyberpunk"),
                InlineKeyboardButton(text="⚡️ Breaking News", callback_data="vset_theme:breaking"),
            ],
            [
                InlineKeyboardButton(text="⚫️ Minimal Dark", callback_data="vset_theme:minimal"),
                InlineKeyboardButton(text="🎮 Retro Arcade", callback_data="vset_theme:retro"),
            ],
            [
                InlineKeyboardButton(text="« Назад в видео", callback_data="videos"),
            ],
        ])
        await self._send(
            chat_id,
            "🎨 <b>Выберите визуальную тему оформления видео:</b>\n\n"
            "• 🔴 <b>Cyberpunk Neon</b> — Неоновые субтитры (Magenta + Cyan), динамичные переходы\n"
            "• ⚡️ <b>Breaking News</b> — Красные/желтые субтитры «СРОЧНО», максимальный контраст\n"
            "• ⚫️ <b>Minimal Dark</b> — Строгий киношный стиль, мягкие шрифты\n"
            "• 🎮 <b>Retro Arcade</b> — Аркадный матричный стиль",
            keyboard=kb,
        )

    async def _handle_video_publish_to_channel(self, chat_id: int, news_id: int) -> None:
        news = self._storage.get_news(news_id)
        mp4 = news.get("video_path") if news else None
        if not mp4 or not os.path.exists(mp4):
            await self._send(chat_id, f"❌ Видео для #{news_id} не найдено на диске.")
            return
        channel_id = self._cfg.telegram_channel_id
        if not channel_id:
            await self._send(chat_id, "❌ Не указан TELEGRAM_CHANNEL_ID в .env.")
            return
        from video.generator import format_tiktok_caption
        caption = format_tiktok_caption(news, headline=news.get("video_headline", ""))
        try:
            from aiogram.types import BufferedInputFile
            with open(mp4, "rb") as f:
                video_bytes = f.read()
            video_file = BufferedInputFile(video_bytes, filename=f"video_{news_id}.mp4")
            await self._bot.send_video(
                chat_id=channel_id,
                video=video_file,
                caption=caption,
                parse_mode="HTML",
            )
            await self._send(chat_id, f"✅ Видео #{news_id} успешно опубликовано в канал {channel_id}!")
        except Exception as exc:
            log.exception("Не удалось опубликовать видео в канал")
            await self._send(chat_id, f"❌ Ошибка публикации видео в канал: {exc}")

    async def _handle_poll_generation(self, chat_id: int, news_id: int) -> None:
        news = self._storage.get_news(news_id)
        if not news:
            await self._send(chat_id, f"Новость #{news_id} не найдена.")
            return
        await self._send(chat_id, f"⏳ <i>Нейросеть генерирует интерактивный опрос для #{news_id}...</i>")
        try:
            model = await self._pipeline._ollama.check()
            poll_data = await self._pipeline._ollama.generate_poll(
                model, news.get("title", ""), news.get("description", "")
            )
            self._pending_polls[news_id] = poll_data
            q = poll_data.get("question", "")
            opts = poll_data.get("options", [])
            channel_id = self._cfg.telegram_channel_id
            poll_kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"📢 Опубликовать в {channel_id}", callback_data=f"vpubpoll:{news_id}")],
                [InlineKeyboardButton(text="« Меню видео", callback_data="videos")],
            ])
            opts_text = "\n".join(f"• {o}" for o in opts)
            await self._send(
                chat_id,
                f"📊 <b>Предпросмотр опроса:</b>\n\n<b>{q}</b>\n\n{opts_text}",
                keyboard=poll_kb,
            )
        except Exception as exc:
            log.exception("Ошибка генерации опроса")
            await self._send(chat_id, f"❌ Ошибка генерации опроса: {exc}")

    async def _handle_poll_publish(self, chat_id: int, news_id: int) -> None:
        poll_data = self._pending_polls.get(news_id)
        if not poll_data:
            await self._send(chat_id, f"❌ Данные опроса #{news_id} не найдены.")
            return
        channel_id = self._cfg.telegram_channel_id
        if not channel_id:
            await self._send(chat_id, "❌ Не указан TELEGRAM_CHANNEL_ID в .env.")
            return
        try:
            await self._bot.send_poll(
                chat_id=channel_id,
                question=poll_data["question"],
                options=poll_data["options"],
                is_anonymous=True,
            )
            await self._send(chat_id, f"✅ Опрос успешно опубликован в канал {channel_id}!")
        except Exception as exc:
            log.exception("Ошибка отправки опроса")
            await self._send(chat_id, f"❌ Не удалось отправить опрос: {exc}")

    async def _handle_voice(self, msg) -> None:
        await self._send(msg.chat.id, "🎙 <i>Слушаю и распознаю голосовое сообщение...</i>")
        try:
            file = await self._bot.get_file(msg.voice.file_id)
            import tempfile
            with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tf:
                voice_path = tf.name
            await self._bot.download_file(file.file_path, voice_path)

            wav_path = voice_path + ".wav"
            subprocess.run(["ffmpeg", "-y", "-i", voice_path, "-ar", "16000", "-ac", "1", wav_path], capture_output=True)

            from subtitles.whisper import WhisperSubtitles
            whisper = WhisperSubtitles(model_size=self._cfg.whisper_model, device=self._cfg.whisper_device)
            words = await asyncio.to_thread(whisper.get_words, Path(wav_path))
            text = " ".join(w["text"] for w in words).strip()

            try:
                os.unlink(voice_path)
                os.unlink(wav_path)
            except OSError:
                pass

            if not text:
                await self._send(msg.chat.id, "❌ Не удалось распознать речь в голосовом сообщении.")
                return

            model = await self._pipeline._ollama.check()
            formatted_post = await self._pipeline._ollama.format_voice_post(model, text)
            self._pending_voice_post = formatted_post
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🚀 Опубликовать в канал", callback_data="pub_voice_post")],
                [InlineKeyboardButton(text="« Отмена", callback_data="help")],
            ])
            await self._send(
                msg.chat.id,
                f"🎙 <b>Распознано и оформлено нейросетью:</b>\n\n{formatted_post}",
                keyboard=kb,
            )
        except Exception as exc:
            log.exception("Ошибка обработки голосового")
            await self._send(msg.chat.id, f"❌ Ошибка обработки голосового: {exc}")

    async def _handle_publish_voice_post(self, chat_id: int) -> None:
        if not self._pending_voice_post:
            await self._send(chat_id, "❌ Нет подготовленного голосового поста.")
            return
        ok = await self._pipeline.publish_text_post(self._pending_voice_post)
        if ok:
            self._pending_voice_post = None
            await self._send(chat_id, "✅ Голосовой пост опубликован в канал!")
        else:
            await self._send(chat_id, "❌ Не удалось опубликовать пост в канал.")

    async def _handle_generate_all(self, chat_id: int) -> None:
        if self._video_pipeline is None:
            await self._send(chat_id, "❌ Видео отключено (VIDEO_ENABLED=false).")
            return
        await self._send(chat_id, "⚡️ Запущена фоновая обработка ожидающих видео...")
        try:
            results = await self._video_pipeline.process_pending(limit=5)
            if not results:
                await self._send(chat_id, "📭 Нет новостей, ожидающих генерации видео.")
                return
            ready = sum(1 for r in results if r.get("ready"))
            await self._send(chat_id, f"✅ Обработка завершена: создано {ready} из {len(results)} видео.")
            await self._send_videos_menu(chat_id)
        except Exception as exc:
            log.exception("Ошибка массовой генерации видео")
            await self._send(chat_id, f"❌ Ошибка генерации: {exc}")

    async def _cmd_videos(self) -> str:
        rows = self._storage.list_videos(limit=20)
        if not rows:
            return "Сгенерированных видео пока нет. Видео создаётся автоматически после публикации новости."
        lines = [f"Видео ({len(rows)}):"]
        for r in rows:
            status = r["video_status"]
            created = _fmt(r["video_created_at"]) if r["video_created_at"] else "—"
            title = (r["title"] or "")[:60]
            line = f"#{r['id']} [{status}] {created} МСК — {title}"
            if r["video_error"]:
                line += f"\n    ошибка: {r['video_error'][:100]}"
            lines.append(line)
        return "\n".join(lines)

    async def _cmd_generate(self, parts: list[str]) -> str:
        if self._video_pipeline is None:
            return "Видео отключено (VIDEO_ENABLED=false или dry-run)."
        if len(parts) < 2 or not parts[1].isdigit():
            return "Использование: /generate <id новости>"
        news_id = int(parts[1])
        res = await self._video_pipeline.generate_one(news_id)
        if res.get("ready"):
            msg = f"✅ Видео для новости #{news_id} готово:\n{res.get('mp4', '')}"
            if res.get("drive_url"):
                msg += f"\n🔗 {res['drive_url']}"
            return msg
        return f"❌ Ошибка генерации для #{news_id}:\n{res.get('error', 'неизвестно')}"

    async def _cmd_retry(self, parts: list[str]) -> str:
        if len(parts) < 2 or not parts[1].isdigit():
            return "Использование: /retry <id новости>"
        news_id = int(parts[1])
        if not self._storage.retry_video(news_id):
            return f"Новость #{news_id} не найдена."
        return f"Новость #{news_id} возвращена в видео-очередь. Обработка — в ближайшем цикле."

    async def _cmd_status(self) -> str:
        stats = self._storage.news_stats()
        s = self._pipeline.stats()
        lines = ["Статусы новостей:"]
        labels = {
            "new": "новые", "processing": "обработка", "telegram_ready": "ждёт публикации",
            "telegram_published": "опубликованы (TG)", "completed": "готовы полностью",
            "rejected": "отклонены", "failed": "ошибки",
        }
        for status, label in labels.items():
            count = stats["status"].get(status, 0)
            if count:
                lines.append(f"  {label}: {count}")
        vlabels = {
            "none": "без видео", "pending": "ждут видео", "video_processing": "видео в работе",
            "video_ready": "видео готово", "video_published": "видео загружено", "failed": "ошибка видео",
        }
        lines.append("Видео:")
        for status, label in vlabels.items():
            count = stats["video_status"].get(status, 0)
            if count:
                lines.append(f"  {label}: {count}")
        lines.append(f"В очереди публикации: {s['queued']}")
        return "\n".join(lines)

    async def _cmd_settings(self) -> str:
        cfg = self._cfg
        lines = [
            "Настройки:",
            f"Видео: {'включено' if cfg.video_enabled else 'выключено'} "
            f"({cfg.video_width}x{cfg.video_height}, {cfg.video_fps} fps, "
            f"{cfg.min_video_duration}–{cfg.max_video_duration} с, encoder={cfg.video_encoder})",
            f"TTS: {cfg.tts_engine}, голос: {cfg.tts_voice}, скорость: {cfg.tts_speed}",
            f"Whisper: модель {cfg.whisper_model}, device={cfg.whisper_device}",
            f"Ollama: {cfg.ollama_base_url} (модель {cfg.ollama_model}, "
            f"fallback {cfg.ollama_fallback_model}, concurrency={cfg.ollama_concurrency})",
            f"Google Drive: {'включён' if cfg.upload_to_drive else 'выключен'}",
            f"Очередь: до {cfg.queue_capacity} постов, свежесть {cfg.news_freshness_hours} ч",
            f"Тихие часы: {cfg.quiet_start_hour}:00–{cfg.quiet_end_hour}:00",
            f"Сбор: каждые {cfg.poll_interval_minutes} мин",
        ]
        return "\n".join(lines)

    async def _cmd_transfer_ownership(self, parts: list[str]) -> str:
        """Смена владельца: /transfer_ownership <chat_id>."""
        if len(parts) < 2 or not parts[1].isdigit():
            return "Использование: /transfer_ownership <chat_id>"
        new_owner_id = int(parts[1])
        if new_owner_id == self._owner_id:
            return "Вы уже владелец."
        ok = transfer_ownership(self._cfg.db_path, self._owner_id, new_owner_id)
        if ok:
            self._owner_id = new_owner_id
            log_auth_attempt(new_owner_id, True, "ownership_transfer")
            return f"✅ Владелец изменён на {new_owner_id}."
        return "❌ Ошибка: вы не являетесь текущим владельцем."

    async def _send_queue(self, chat_id: int) -> None:
        rows = self._pipeline.queue_items()
        if not rows:
            await self._send(chat_id, "Очередь пуста.")
            return
        lines = ["Ближайшие посты:"]
        buttons = []
        for row in rows:
            lines.append(f"#{row['id']} — {_fmt(row['publish_at'])} МСК\n{row['title'][:70]}")
            buttons.append([
                InlineKeyboardButton(text="Опубликовать", callback_data=f"qpub:{row['id']}"),
                InlineKeyboardButton(text="+1 час", callback_data=f"qdelay:{row['id']}"),
                InlineKeyboardButton(text="Удалить", callback_data=f"qdrop:{row['id']}"),
            ])
        await self._send(chat_id, "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons))

    def _cmd_last(self) -> str:
        last = self._pipeline.last_post()
        if not last:
            return "Пока ничего не опубликовано."
        return f"Последний пост: {last[0][:80]}\n{_fmt(last[1])} МСК"

    async def _cmd_delete_last(self) -> str:
        ids = self._pipeline.last_messages()
        if not ids:
            return "Нет постов для удаления."
        removed = 0
        for mid in ids:
            try:
                await self._bot.delete_message(
                    chat_id=self._cfg.channel_id, message_id=mid
                )
                removed += 1
            except Exception:
                log.warning("Не удалось удалить сообщение %s из канала", mid)
        self._pipeline.drop_messages(ids)
        return f"Удалено сообщений: {removed}."

    async def _cmd_health(self) -> str:
        lines = ["Ollama: ", "БД: ", "Ошибки: "]
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{self._cfg.ollama_base_url}/api/tags")
                resp.raise_for_status()
                models = [m.get("name", "") for m in resp.json().get("models", [])]
                lines[0] += "OK (" + ", ".join(models[:3]) + ")"
        except Exception as exc:
            lines[0] += f"недоступен ({type(exc).__name__})"
        db_path = os.path.abspath(self._cfg.db_path)
        try:
            size_mb = os.path.getsize(db_path) / (1024 * 1024)
        except OSError:
            size_mb = 0
        s = self._pipeline.stats()
        lines[1] += f"{size_mb:.1f} МБ, опубликовано {s['published']}, в очереди {s['queued']}"
        errors = self._errors_last_day()
        lines[2] += f"{errors} за сутки"
        return "\n".join(lines)

    def _errors_last_day(self) -> int:
        try:
            with open(os.path.join(self._cfg.log_dir, "bot.log")) as f:
                lines = f.readlines()
        except OSError:
            return 0
        cutoff = datetime.now().astimezone().timestamp() - 24 * 3600
        count = 0
        for line in lines[-5000:]:
            if "[ERROR]" not in line:
                continue
            try:
                ts = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").astimezone().timestamp()
            except ValueError:
                continue
            if ts >= cutoff:
                count += 1
        return count

    def _format_review_post(self, row: dict) -> tuple[str, InlineKeyboardMarkup]:
        """Форматирует пост для ревью с кнопками действий."""
        text = row["text"]
        preview = text[:300] + ("..." if len(text) > 300 else "")
        has_photo = bool(row["photos"])
        has_video = bool(row["video"])
        lines = [
            f"📋 <b>Пост #{row['id']}</b> — {_fmt(row['publish_at'])} МСК",
            f"{preview}",
            f"📸 Фото: {'есть' if has_photo else 'нет'} | 🎬 Видео: {'есть' if has_video else 'нет'}",
        ]
        buttons = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Одобрить", callback_data=f"rapprove:{row['id']}"),
                InlineKeyboardButton(text="❌ Отклонить", callback_data=f"rreject:{row['id']}"),
            ],
            [
                InlineKeyboardButton(text="✏️ Редактировать текст", callback_data=f"redit:{row['id']}"),
                InlineKeyboardButton(text="🗑 Убрать фото", callback_data=f"rrmphoto:{row['id']}"),
            ],
        ])
        return "\n".join(lines), buttons

    async def _handle_review_approve(self, cb: CallbackQuery, queue_id: int) -> None:
        ok = await self._pipeline.review_approve(queue_id)
        await self._bot.answer_callback_query(cb.id, text="✅ Одобрено" if ok else "Ошибка")
        if ok:
            await self._send_review_batch(cb.message.chat.id)

    async def _handle_review_reject(self, cb: CallbackQuery, queue_id: int) -> None:
        ok = await self._pipeline.review_reject(queue_id)
        await self._bot.answer_callback_query(cb.id, text="❌ Отклонено" if ok else "Ошибка")
        if ok:
            await self._send_review_batch(cb.message.chat.id)

    async def _handle_review_edit(self, cb: CallbackQuery, queue_id: int) -> None:
        self._awaiting_review_text = queue_id
        await self._bot.answer_callback_query(cb.id)
        await self._send(cb.message.chat.id, f"✏️ Пришли новый текст для поста #{queue_id}:")

    async def _handle_review_remove_photo(self, cb: CallbackQuery, queue_id: int) -> None:
        ok = await self._pipeline.review_remove_photo(queue_id)
        await self._bot.answer_callback_query(cb.id, text="🗑 Фото удалено" if ok else "Ошибка")
        if ok:
            await self._send_review_batch(cb.message.chat.id)

    async def _handle_review_done(self, cb: CallbackQuery) -> None:
        await self._bot.answer_callback_query(cb.id, text="Ревью завершено")
        await self._send(cb.message.chat.id, "✅ Ревью завершено. Одобренные посты будут опубликованы в своё время.", keyboard=PANEL)

    async def _send_review_batch(self, chat_id: int) -> None:
        posts = self._pipeline.review_get_posts()
        if not posts:
            await self._send(chat_id, "📭 Нет постов на ревью.", keyboard=PANEL)
            return
        await self._send(chat_id, f"📋 <b>Ревью постов</b> — {len(posts)} шт. на ближайшие 7 часов:")
        for row in posts:
            text, buttons = self._format_review_post(row)
            await self._send(chat_id, text, buttons)
        await self._send(chat_id, "Когда закончите — нажмите «Завершить ревью».", InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Завершить ревью", callback_data="rdone")]
        ]))

    async def close(self) -> None:
        self._storage.close()
        await self._bot.session.close()
