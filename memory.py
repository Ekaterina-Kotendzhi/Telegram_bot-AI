"""
Память диалога: режим (ключ промпта) и история сообщений для каждого чата Telegram.
Persist в JSON для переживания перезапуска процесса.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal


Role = Literal["user", "assistant"]


@dataclass
class ChatState:
    """Состояние одного чата: выбранный режим и лента сообщений."""

    mode_key: str
    messages: list[dict[str, str]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {"mode": self.mode_key, "messages": self.messages}

    @classmethod
    def from_json(cls, data: dict[str, Any], default_mode: str) -> ChatState:
        mode = str(data.get("mode") or default_mode)
        raw_messages = data.get("messages") or []
        messages: list[dict[str, str]] = []
        if isinstance(raw_messages, list):
            for item in raw_messages:
                if isinstance(item, dict):
                    role = item.get("role")
                    content = item.get("content")
                    if role in ("user", "assistant") and isinstance(content, str):
                        messages.append({"role": role, "content": content})
        return cls(mode_key=mode, messages=messages)


class MemoryStore:
    """
    Хранилище чатов keyed по str(chat_id).
    Изменения сериализуются через asyncio.Lock, запись файла — в thread pool.
    """

    def __init__(self, path: Path, default_mode_key: str, history_limit: int) -> None:
        self._path = path
        self._default_mode_key = default_mode_key
        self._history_limit = history_limit
        self._chats: dict[str, ChatState] = {}
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        """Читает JSON с диска (если файла нет — ничего не ломает)."""

        async with self._lock:
            exists = await asyncio.to_thread(self._path.exists)
            if not exists:
                return

            def _read() -> dict[str, Any]:
                try:
                    return json.loads(self._path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    return {}

            raw = await asyncio.to_thread(_read)
            loaded: dict[str, ChatState] = {}
            if isinstance(raw, dict):
                for key, val in raw.items():
                    chat_id = str(key)
                    if isinstance(val, dict):
                        loaded[chat_id] = ChatState.from_json(val, self._default_mode_key)
            self._chats = loaded

    async def _save_unlocked(self) -> None:
        payload: dict[str, dict[str, Any]] = {}
        for chat_id, state in self._chats.items():
            payload[chat_id] = state.to_json()

        def _write() -> None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)

        await asyncio.to_thread(_write)

    def normalize_mode(self, valid_keys: frozenset[str], mode_key: str | None) -> str:
        if mode_key and mode_key in valid_keys:
            return mode_key
        if self._default_mode_key in valid_keys:
            return self._default_mode_key
        return next(iter(valid_keys))

    async def ensure_chat(self, chat_id: int | str, valid_keys: frozenset[str]) -> ChatState:
        key = str(chat_id)
        async with self._lock:
            state = self._chats.get(key)
            if state is None:
                mode = self.normalize_mode(valid_keys, self._default_mode_key)
                state = ChatState(mode_key=mode, messages=[])
                self._chats[key] = state
                return ChatState(mode_key=state.mode_key, messages=list(state.messages))

            normalized = self.normalize_mode(valid_keys, state.mode_key)
            if normalized != state.mode_key:
                state.mode_key = normalized
                await self._save_unlocked()
            return ChatState(mode_key=state.mode_key, messages=list(state.messages))

    async def set_mode(self, chat_id: int | str, mode_key: str, valid_keys: frozenset[str]) -> str:
        """Устанавливает режим, возвращает фактический ключ после валидации."""

        normalized = self.normalize_mode(valid_keys, mode_key)
        key = str(chat_id)
        async with self._lock:
            state = self._chats.setdefault(
                key, ChatState(mode_key=normalized, messages=[])
            )
            state.mode_key = normalized
            await self._save_unlocked()
        return normalized

    async def reset(self, chat_id: int | str, valid_keys: frozenset[str]) -> None:
        """Удаляет историю сообщений, но сохраняет текущий выбранный режим (/mode)."""
        key = str(chat_id)
        async with self._lock:
            existing = self._chats.get(key)
            mode = (
                self.normalize_mode(valid_keys, existing.mode_key)
                if existing
                else self.normalize_mode(valid_keys, self._default_mode_key)
            )
            self._chats[key] = ChatState(mode_key=mode, messages=[])
            await self._save_unlocked()

    async def append_message(self, chat_id: int | str, role: Role, content: str, valid_keys: frozenset[str]) -> ChatState:
        """Добавляет реплику и сохраняет файл. Возвращает актуальный снимок состояния."""

        key = str(chat_id)
        text = content.strip()
        if not text:
            return await self.ensure_chat(chat_id, valid_keys)

        async with self._lock:
            state = self._chats.setdefault(
                key,
                ChatState(mode_key=self.normalize_mode(valid_keys, self._default_mode_key), messages=[]),
            )
            state.mode_key = self.normalize_mode(valid_keys, state.mode_key)
            state.messages.append({"role": role, "content": text})
            # Держим в памяти только хвост, чтобы файл не разрастался.
            overflow = len(state.messages) - self._history_limit
            if overflow > 0:
                del state.messages[:overflow]
            await self._save_unlocked()

            return ChatState(mode_key=state.mode_key, messages=list(state.messages))

    def history_for_completion(self, state: ChatState) -> list[dict[str, str]]:
        """Последние N сообщений для передачи в chat.completions."""

        msgs = state.messages
        return list(msgs[-self._history_limit :])
