"""
Курс USD/RUB (данные на основе официального курса ЦБ РФ, JSON daily_json)
и расчёт ориентировочной стоимости запроса в долларах и рублях.

Тарифы за 1M токенов задаются в config / .env — подстройте под актуальный прайс ProxyAPI.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

import config

log = logging.getLogger("tgbot.economics")

# Кэш: (курс RUB за 1 USD, time.monotonic())
_usd_rub_cache: tuple[float, float] | None = None
_cache_lock = asyncio.Lock()


def _parse_cbr_usd(entry: dict[str, Any]) -> float:
    nominal = float(entry.get("Nominal", 1))
    raw_val = entry.get("Value")
    if isinstance(raw_val, (int, float)):
        value = float(raw_val)
    else:
        value = float(str(raw_val).replace(",", ".").replace(" ", ""))
    if nominal <= 0:
        return value
    return value / nominal


async def get_usd_rub_rate() -> float:
    """Возвращает число рублей за 1 USD по данным JSON (аналог официального курса ЦБ)."""

    global _usd_rub_cache
    now = time.monotonic()
    ttl = max(60, config.CBR_CACHE_TTL_SEC)

    async with _cache_lock:
        if _usd_rub_cache is not None and now - _usd_rub_cache[1] < ttl:
            return _usd_rub_cache[0]

    url = (config.CBR_JSON_URL or "").strip()
    if not url:
        raise RuntimeError("CBR_JSON_URL пуст")

    async with httpx.AsyncClient(timeout=config.HTTP_TIMEOUT_SEC) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()

    valute = data.get("Valute") or {}
    usd_block = valute.get("USD")
    if not isinstance(usd_block, dict):
        raise ValueError("Ответ не содержит Valute.USD")

    rate = _parse_cbr_usd(usd_block)

    async with _cache_lock:
        _usd_rub_cache = (rate, time.monotonic())

    log.info("Курс USD/RUB обновлён: %.4f (источник: %s)", rate, url)
    return rate


def usd_cost_chat(usage: dict[str, int]) -> float:
    pin = usage.get("prompt_tokens", 0)
    pout = usage.get("completion_tokens", 0)
    return (pin / 1_000_000.0) * config.CHAT_USD_PER_1M_INPUT + (
        pout / 1_000_000.0
    ) * config.CHAT_USD_PER_1M_OUTPUT


def usd_cost_image(usage: dict[str, int]) -> float:
    pin = usage.get("prompt_tokens", 0)
    pout = usage.get("completion_tokens", 0)
    return (pin / 1_000_000.0) * config.IMAGE_USD_PER_1M_INPUT + (
        pout / 1_000_000.0
    ) * config.IMAGE_USD_PER_1M_OUTPUT


def format_usage_billing(
    *,
    usage: dict[str, int],
    usd: float,
    rub: float | None,
    rate: float | None,
    model: str,
    kind: str,
) -> str:
    """Текст для второго сообщения (HTML)."""

    pt = usage.get("prompt_tokens", 0)
    ct = usage.get("completion_tokens", 0)
    tt = usage.get("total_tokens", pt + ct)

    lines = [
        f"📊 <b>{kind}</b> · модель <code>{model}</code>",
        f"Токены: вход <b>{pt}</b> · выход <b>{ct}</b> · всего <b>{tt}</b>",
        f"Оценка: <b>${usd:.6f}</b> USD",
    ]
    if rub is not None and rate is not None:
        lines.append(f"По курсу ЦБ: <b>{rub:.4f} ₽</b> (1 USD = {rate:.4f} ₽)")
    elif rub is None:
        lines.append("Курс ЦБ сейчас недоступен — пересчёт в ₽ пропущен.")
    return "\n".join(lines)


def extract_chat_usage(completion: Any) -> dict[str, int]:
    u = getattr(completion, "usage", None)
    if u is None:
        log.warning("Chat completion без поля usage — стоимость будет 0.")
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    pt = int(getattr(u, "prompt_tokens", 0) or 0)
    ct = int(getattr(u, "completion_tokens", 0) or 0)
    tt = int(getattr(u, "total_tokens", 0) or (pt + ct))
    return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": tt}


def extract_image_usage(response: Any) -> dict[str, int]:
    u = getattr(response, "usage", None)
    if u is None:
        log.warning("Генерация изображения без usage — стоимость будет 0.")
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    # gpt-image-1*: input_tokens / output_tokens
    pin = int(getattr(u, "input_tokens", 0) or getattr(u, "prompt_tokens", 0) or 0)
    pout = int(getattr(u, "output_tokens", 0) or getattr(u, "completion_tokens", 0) or 0)
    tt = int(getattr(u, "total_tokens", 0) or (pin + pout))
    return {"prompt_tokens": pin, "completion_tokens": pout, "total_tokens": tt}
