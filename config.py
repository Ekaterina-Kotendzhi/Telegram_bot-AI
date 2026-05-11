"""
Конфигурация бота и интеграции с ProxyAPI (OpenAI-совместимый endpoint).
Значения задаются переменными окружения или при необходимости правятся здесь при разработке.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# Корень проекта (рядом с main.py лежат prompts.json и файл истории диалогов).
PROJECT_ROOT = Path(__file__).resolve().parent

load_dotenv(PROJECT_ROOT / ".env")

# Telegram
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# ProxyAPI: https://proxyapi.ru/docs/openai-compatible-api
PROXY_API_KEY = os.getenv("PROXY_API_KEY", "").strip()
# Официальный шлюз из документации: https://openai.api.proxyapi.ru/v1
# Альтернатива: https://api.proxyapi.ru/openai/v1 — укажите в .env при необходимости.
PROXY_API_BASE_URL = os.getenv(
    "PROXY_API_BASE_URL",
    "https://openai.api.proxyapi.ru/v1",
).rstrip("/")

# Модель в ProxyAPI (проверьте актуальный slug в личном кабинете / документации).
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "openai/gpt-5-mini").strip()

# Файлы данных
PROMPTS_FILE = Path(os.getenv("PROMPTS_FILE", str(PROJECT_ROOT / "prompts.json")))
CONVERSATIONS_FILE = Path(os.getenv("CONVERSATIONS_FILE", str(PROJECT_ROOT / "conversations.json")))

# В запрос к LLM включаются только последние N реплик (user + assistant); system отдельно.
HISTORY_MESSAGE_LIMIT = max(1, int(os.getenv("HISTORY_MESSAGE_LIMIT", "5")))


def _float(var: str, default: str) -> float:
    return float(os.getenv(var, default))


def _int(var: str, default: str) -> int:
    return int(os.getenv(var, default))


# Логирование (файл + консоль настраиваются в bot_logging.py)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip()
LOG_FILE = Path(os.getenv("LOG_FILE", str(PROJECT_ROOT / "logs" / "bot.log")))
LOG_MAX_BYTES = _int("LOG_MAX_BYTES", str(5 * 1024 * 1024))
LOG_BACKUP_COUNT = _int("LOG_BACKUP_COUNT", "3")

# Генерация изображений (gpt-image-1-mini и совместимые)
IMAGE_MODEL = os.getenv("IMAGE_MODEL", "openai/gpt-image-1-mini").strip()
IMAGE_SIZE = os.getenv("IMAGE_SIZE", "1024x1024").strip()
IMAGE_QUALITY = os.getenv("IMAGE_QUALITY", "low").strip()
IMAGE_OUTPUT_FORMAT = os.getenv("IMAGE_OUTPUT_FORMAT", "png").strip()

# Курс USD (JSON с курсами, соответствующими публикации ЦБ РФ) и HTTP
CBR_JSON_URL = os.getenv(
    "CBR_JSON_URL",
    "https://www.cbr-xml-daily.ru/daily_json.js",
).strip()
CBR_CACHE_TTL_SEC = max(60, _int("CBR_CACHE_TTL_SEC", "3600"))
HTTP_TIMEOUT_SEC = float(os.getenv("HTTP_TIMEOUT_SEC", "20"))

# Ориентиры тарифа в USD за 1M токенов (задайте под ProxyAPI / OpenAI в .env)
CHAT_USD_PER_1M_INPUT = _float("CHAT_USD_PER_1M_INPUT", "0.25")
CHAT_USD_PER_1M_OUTPUT = _float("CHAT_USD_PER_1M_OUTPUT", "2.0")
IMAGE_USD_PER_1M_INPUT = _float("IMAGE_USD_PER_1M_INPUT", "0.25")
IMAGE_USD_PER_1M_OUTPUT = _float("IMAGE_USD_PER_1M_OUTPUT", "2.0")
