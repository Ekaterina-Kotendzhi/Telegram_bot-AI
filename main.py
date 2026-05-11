"""
Telegram-бот: aiogram 3.x + ProxyAPI (чат и генерация изображений).
Секции: логирование → загрузка промптов → LLM/картинки → обработчики → main.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx
from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from openai import APIError, AsyncOpenAI

import config
from bot_logging import setup_logging
from economics import (
    extract_chat_usage,
    extract_image_usage,
    format_usage_billing,
    get_usd_rub_rate,
    usd_cost_chat,
    usd_cost_image,
)
from memory import MemoryStore


# -----------------------------------------------------------------------------
# Логирование (уровень и файлы — в setup_logging / config)
# -----------------------------------------------------------------------------
log = logging.getLogger("tgbot")


def format_proxy_api_error(exc: APIError) -> str:
    """Краткое сообщение пользователю по ошибке ProxyAPI/OpenAI SDK (без HTML)."""

    code = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    detail = ""
    if isinstance(body, dict):
        raw = body.get("detail") or body.get("message") or body.get("error")
        if raw is not None:
            detail = str(raw)

    if code == 401:
        lines = [
            "Ошибка 401: ключ API не принят (Invalid API Key).",
            "",
            "Что сделать:",
            "1) Откройте личный кабинет ProxyAPI и скопируйте актуальный API-ключ.",
            "2) Вставьте его в .env как PROXY_API_KEY — без кавычек и без пробелов в конце строки.",
            "3) Сохраните файл и перезапустите бота (остановите python main.py и запустите снова).",
            "",
            "Проверьте also PROXY_API_BASE_URL (для ProxyAPI обычно https://openai.api.proxyapi.ru/v1 ).",
        ]
        if detail:
            lines.append(f"Ответ сервера: {detail}")
        return "\n".join(lines)

    if code == 429:
        return (
            "Слишком много запросов (429). Подождите немного и повторите, либо проверьте лимиты в кабинете."
        )

    if code == 400:
        hint = (
            f" Неверный запрос: {detail}" if detail else ""
        )
        return (
            "Ошибка 400 — неверные параметры (имя модели, размер и т.д.)."
            f"{hint}\n"
            "Для ProxyAPI в имени модели часто нужен префикс вида openai/gpt-… или openai/gpt-image-1-mini."
        )

    if code in (402, 403):
        return f"Доступ отклонён или недостаточно средств (код {code}).{(' ' + detail) if detail else ''}"

    base = str(exc)
    if detail and detail not in base:
        return f"Ошибка API ({code}): {base}\nПодробнее: {detail}"
    return f"Ошибка API ({code}): {base}"


# -----------------------------------------------------------------------------
# Конфиг / загрузка prompts.json
# -----------------------------------------------------------------------------
@dataclass(frozen=True)
class PromptEntry:
    key: str
    name: str
    description: str
    system_prompt: str


@dataclass(frozen=True)
class PromptsBundle:
    default_key: str
    by_key: dict[str, PromptEntry]

    def valid_keys(self) -> frozenset[str]:
        return frozenset(self.by_key.keys())


def load_prompts(path: Path) -> PromptsBundle:
    raw = json.loads(path.read_text(encoding="utf-8"))
    default_key = str(raw.get("default_prompt") or "")
    prompts_block = raw.get("prompts")
    if not isinstance(prompts_block, dict):
        raise ValueError("prompts.json: поле «prompts» должно быть объектом.")

    by_key: dict[str, PromptEntry] = {}
    for key, payload in prompts_block.items():
        if not isinstance(payload, dict):
            continue
        name = str(payload.get("name") or key)
        description = str(payload.get("description") or "")
        system_prompt = str(payload.get("system_prompt") or "")
        by_key[str(key)] = PromptEntry(
            key=str(key),
            name=name,
            description=description,
            system_prompt=system_prompt,
        )

    if not by_key:
        raise ValueError("prompts.json: нет ни одного режима в «prompts».")

    if default_key not in by_key:
        default_key = sorted(by_key.keys())[0]

    return PromptsBundle(default_key=default_key, by_key=by_key)


# -----------------------------------------------------------------------------
# ProxyAPI — чат и изображения
# -----------------------------------------------------------------------------
async def complete_chat(
    client: AsyncOpenAI,
    model: str,
    system_prompt: str,
    history: list[dict[str, str]],
) -> tuple[str, dict[str, int]]:
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    messages.extend(history)

    completion = await client.chat.completions.create(
        model=model,
        messages=messages,
    )
    choice = completion.choices[0]
    text = choice.message.content or ""
    usage = extract_chat_usage(completion)
    return text.strip(), usage


async def download_image_bytes(resp: object) -> tuple[bytes, str]:
    """Достаёт байты PNG/JPEG/WebP из ответа images.generate (b64 или URL)."""

    data_list = getattr(resp, "data", None) or []
    if not data_list:
        raise RuntimeError("Пустой data[] в ответе images.generate")

    item = data_list[0]
    b64 = getattr(item, "b64_json", None)
    if b64:
        raw = base64.b64decode(b64)
        ext = (config.IMAGE_OUTPUT_FORMAT or "png").lower()
        if ext == "jpeg":
            ext = "jpg"
        return raw, ext

    url = getattr(item, "url", None)
    if url:
        async with httpx.AsyncClient(timeout=config.HTTP_TIMEOUT_SEC) as client:
            r = await client.get(url)
            r.raise_for_status()
        ext = (config.IMAGE_OUTPUT_FORMAT or "png").lower()
        if ext == "jpeg":
            ext = "jpg"
        return r.content, ext

    raise RuntimeError("В ответе нет ни b64_json, ни url")


async def generate_image(
    client: AsyncOpenAI,
    prompt: str,
) -> tuple[bytes, str, dict[str, int]]:
    """Генерирует изображение через OpenAI Images API (совместимо с ProxyAPI)."""

    resp = await client.images.generate(
        model=config.IMAGE_MODEL,
        prompt=prompt,
        n=1,
        size=config.IMAGE_SIZE,  # type: ignore[arg-type]
        quality=config.IMAGE_QUALITY,  # type: ignore[arg-type]
        output_format=config.IMAGE_OUTPUT_FORMAT,  # type: ignore[arg-type]
    )
    img_bytes, ext = await download_image_bytes(resp)
    usage = extract_image_usage(resp)
    return img_bytes, ext, usage


# -----------------------------------------------------------------------------
# Биллинг (второе сообщение после ответа)
# -----------------------------------------------------------------------------
async def send_usage_footer(
    message: Message,
    *,
    usage: dict[str, int],
    usd_cost_fn,
    model: str,
    kind: str,
) -> None:
    usd = usd_cost_fn(usage)
    rub: float | None = None
    rate: float | None = None
    try:
        rate = await get_usd_rub_rate()
        rub = usd * rate
    except Exception as exc:  # noqa: BLE001 — хотим любую сеть/JSON ошибку в лог
        log.warning("Не удалось получить курс ЦБ: %s", exc)

    text = format_usage_billing(
        usage=usage,
        usd=usd,
        rub=rub,
        rate=rate,
        model=model,
        kind=kind,
    )
    await message.answer(text, parse_mode=ParseMode.HTML)


# -----------------------------------------------------------------------------
# Клавиатуры и меню команд
# -----------------------------------------------------------------------------
def build_main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="/image"), KeyboardButton(text="/mode")],
            [KeyboardButton(text="/reset"), KeyboardButton(text="/start")],
        ],
        resize_keyboard=True,
        input_field_placeholder="Напишите сообщение или выберите команду",
    )


async def setup_bot_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Главное меню"),
            BotCommand(command="image", description="Сгенерировать картинку"),
            BotCommand(command="mode", description="Выбрать режим общения"),
            BotCommand(command="reset", description="Очистить память диалога"),
        ]
    )


def build_mode_keyboard(bundle: PromptsBundle) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for key in sorted(bundle.by_key.keys()):
        entry = bundle.by_key[key]
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{entry.name} ({entry.key})",
                    callback_data=f"mode:{key}",
                ),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def reply_mode_menu(message: Message, bundle: PromptsBundle, intro: str) -> None:
    await message.answer(
        intro + "\n\nВыберите режим:",
        reply_markup=build_mode_keyboard(bundle),
    )


# -----------------------------------------------------------------------------
# Handlers: отдельный роутер генерации картинок (не смешивается с диалогом)
# -----------------------------------------------------------------------------
def build_image_router(openai_client: AsyncOpenAI) -> Router:
    router = Router(name="images")
    pending_image_chats: set[int] = set()

    async def generate_and_send_image(message: Message, prompt: str, uid: int | None) -> None:
        log.info(
            "image.request chat_id=%s user_id=%s prompt_len=%s",
            message.chat.id,
            uid,
            len(prompt),
        )

        status = await message.answer("⏳ Генерирую изображение…")

        try:
            img_bytes, ext, usage = await generate_image(openai_client, prompt)
        except APIError as exc:
            log.exception("ProxyAPI images.generate ошибка")
            await status.edit_text(format_proxy_api_error(exc))
            return
        except Exception:
            log.exception("Неожиданная ошибка генерации изображения")
            await status.edit_text(
                "Произошла внутренняя ошибка при генерации изображения. См. логи на сервере."
            )
            return

        filename = f"generated.{ext}"
        photo = BufferedInputFile(img_bytes, filename=filename)

        try:
            await status.delete()
        except Exception:
            log.debug("Не удалось удалить статус-сообщение", exc_info=True)

        await message.answer_photo(
            photo,
            caption=f"🖼 <code>{config.IMAGE_MODEL}</code>",
            parse_mode=ParseMode.HTML,
        )

        log.info(
            "image.done chat_id=%s user_id=%s in_tokens=%s out_tokens=%s total=%s",
            message.chat.id,
            uid,
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
            usage.get("total_tokens"),
        )

        await send_usage_footer(
            message,
            usage=usage,
            usd_cost_fn=usd_cost_image,
            model=config.IMAGE_MODEL,
            kind="Изображение",
        )

    @router.message(Command("img"))
    @router.message(Command("image"))
    async def cmd_image(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        text = (message.text or "").strip()
        parts = text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            pending_image_chats.add(message.chat.id)
            await message.answer(
                "Введите описание картинки следующим сообщением.\n\n"
                "Например: <code>закат над морем в стиле акварель</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=build_main_menu_keyboard(),
            )
            log.info(
                "image.cmd.empty chat_id=%s user_id=%s",
                message.chat.id,
                uid,
            )
            return

        prompt = parts[1].strip()
        pending_image_chats.discard(message.chat.id)
        await generate_and_send_image(message, prompt, uid)

    @router.message(
        F.text & ~F.text.startswith("/"),
        lambda message: message.chat.id in pending_image_chats,
    )
    async def on_image_prompt(message: Message) -> None:
        pending_image_chats.discard(message.chat.id)
        prompt = (message.text or "").strip()
        if not prompt:
            await message.answer(
                "Описание пустое. Нажмите /image и отправьте запрос ещё раз.",
                reply_markup=build_main_menu_keyboard(),
            )
            return

        uid = message.from_user.id if message.from_user else None
        await generate_and_send_image(message, prompt, uid)

    return router


# -----------------------------------------------------------------------------
# Handlers: чат, режимы, память
# -----------------------------------------------------------------------------
def build_chat_router(
    *,
    prompts_bundle: PromptsBundle,
    memory_store: MemoryStore,
    openai_client: AsyncOpenAI,
) -> Router:
    router = Router(name="assistant")
    bundle = prompts_bundle

    @router.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        log.info("cmd.start chat_id=%s user_id=%s", message.chat.id, uid)

        state = await memory_store.ensure_chat(message.chat.id, bundle.valid_keys())
        entry = bundle.by_key.get(state.mode_key) or bundle.by_key[bundle.default_key]

        welcome = (
            "Привет! Режимы задаются в <code>prompts.json</code>, переключение — /mode.\n\n"
            f"Текущий режим: <b>{entry.name}</b> (<code>{entry.key}</code>)\n"
            "/reset — очистить память диалога (режим сохранится)\n"
            "/mode — список режимов и выбор\n"
            "/image — генерация картинок (модель "
            f"<code>{config.IMAGE_MODEL}</code>)\n\n"
            "После каждого ответа бот присылает смету: токены и оценку в USD/₽."
        )
        await message.answer(
            welcome,
            parse_mode=ParseMode.HTML,
            reply_markup=build_main_menu_keyboard(),
        )

    @router.message(Command("reset"))
    async def cmd_reset(message: Message) -> None:
        log.info(
            "cmd.reset chat_id=%s user_id=%s",
            message.chat.id,
            message.from_user.id if message.from_user else None,
        )
        await memory_store.reset(message.chat.id, bundle.valid_keys())
        state = await memory_store.ensure_chat(message.chat.id, bundle.valid_keys())
        entry = bundle.by_key.get(state.mode_key) or bundle.by_key[bundle.default_key]
        await message.answer(
            "Память диалога очищена. Текущий режим сохранён: "
            f"<b>{entry.name}</b> (<code>{entry.key}</code>).",
            parse_mode=ParseMode.HTML,
            reply_markup=build_main_menu_keyboard(),
        )

    @router.message(Command("mode"))
    async def cmd_mode(message: Message) -> None:
        log.info("cmd.mode chat_id=%s", message.chat.id)
        await reply_mode_menu(
            message,
            bundle,
            "Доступные режимы читаются из <code>prompts.json</code>.",
        )

    @router.callback_query(F.data.startswith("mode:"))
    async def on_mode_chosen(cb: CallbackQuery) -> None:
        if cb.message is None:
            await cb.answer()
            return

        mode_key = (cb.data or "").removeprefix("mode:")
        normalized = await memory_store.set_mode(cb.message.chat.id, mode_key, bundle.valid_keys())
        entry = bundle.by_key[normalized]

        await cb.answer(f"Выбран режим: {entry.name}")
        await cb.message.answer(
            f"Режим переключён на <b>{entry.name}</b> (<code>{entry.key}</code>).\n"
            f"{entry.description}",
            parse_mode=ParseMode.HTML,
        )
        log.info(
            "mode.set chat_id=%s new_mode=%s",
            cb.message.chat.id,
            normalized,
        )

    @router.message(F.text & ~F.text.startswith("/"))
    async def on_user_text(message: Message) -> None:
        if not message.text:
            return

        uid = message.from_user.id if message.from_user else None
        log.info(
            "chat.incoming chat_id=%s user_id=%s len=%s",
            message.chat.id,
            uid,
            len(message.text),
        )

        valid = bundle.valid_keys()

        state_after_user = await memory_store.append_message(
            message.chat.id,
            "user",
            message.text,
            valid,
        )
        entry = bundle.by_key.get(state_after_user.mode_key)
        if entry is None:
            entry = bundle.by_key[bundle.default_key]

        history = memory_store.history_for_completion(state_after_user)

        try:
            answer, usage = await complete_chat(
                openai_client,
                config.OPENAI_MODEL,
                entry.system_prompt,
                history,
            )
        except APIError as exc:
            log.exception("chat.completions ProxyAPI ошибка")
            await message.answer(format_proxy_api_error(exc))
            return

        if not answer:
            answer = "(пустой ответ от модели)"

        await memory_store.append_message(
            message.chat.id,
            "assistant",
            answer,
            valid,
        )
        await message.answer(answer)

        log.info(
            "chat.done chat_id=%s user_id=%s model=%s prompt_tokens=%s completion_tokens=%s",
            message.chat.id,
            uid,
            config.OPENAI_MODEL,
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
        )

        await send_usage_footer(
            message,
            usage=usage,
            usd_cost_fn=usd_cost_chat,
            model=config.OPENAI_MODEL,
            kind="Чат",
        )

    return router


# -----------------------------------------------------------------------------
# main
# -----------------------------------------------------------------------------
async def main() -> None:
    setup_logging()

    if not config.BOT_TOKEN:
        log.error("Не задан BOT_TOKEN в окружении.")
        sys.exit(1)
    if not config.PROXY_API_KEY:
        log.error("Не задан PROXY_API_KEY в окружении.")
        sys.exit(1)

    prompts_path = config.PROMPTS_FILE
    if not prompts_path.is_file():
        log.error("Файл промптов не найден: %s", prompts_path)
        sys.exit(1)

    bundle = load_prompts(prompts_path)

    memory_store = MemoryStore(
        path=config.CONVERSATIONS_FILE,
        default_mode_key=bundle.default_key,
        history_limit=config.HISTORY_MESSAGE_LIMIT,
    )
    await memory_store.load()

    openai_client = AsyncOpenAI(
        api_key=config.PROXY_API_KEY,
        base_url=config.PROXY_API_BASE_URL,
    )

    bot = Bot(token=config.BOT_TOKEN)
    await setup_bot_commands(bot)

    dp = Dispatcher()

    # Сначала — ветка картинок, чтобы /image не пересекалась с общим текстом.
    dp.include_router(build_image_router(openai_client))
    dp.include_router(
        build_chat_router(
            prompts_bundle=bundle,
            memory_store=memory_store,
            openai_client=openai_client,
        )
    )

    log.info(
        "Бот запущен. Чат: %s, картинки: %s, ProxyAPI: %s",
        config.OPENAI_MODEL,
        config.IMAGE_MODEL,
        config.PROXY_API_BASE_URL,
    )
    log.info("Лог-файл: %s", config.LOG_FILE)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
