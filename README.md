# Telegram AI Bot

Telegram-бот на `aiogram 3.x` с подключением к ProxyAPI через OpenAI-совместимый API.

Бот умеет:

- отвечать в чате через LLM;
- переключать режимы общения из `prompts.json`;
- генерировать изображения по команде `/image`;
- показывать примерную стоимость запросов в USD и рублях;
- хранить короткую историю диалога локально.

## Требования

- Python 3.11 или новее;
- Telegram bot token от [@BotFather](https://t.me/BotFather);
- API-ключ ProxyAPI.

## Установка

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
copy .env.example .env
```

Заполните `.env`:

```dotenv
BOT_TOKEN=your_telegram_bot_token
PROXY_API_KEY=your_proxyapi_key
```

Для ProxyAPI обычно используется:

```dotenv
PROXY_API_BASE_URL=https://openai.api.proxyapi.ru/v1
OPENAI_MODEL=openai/gpt-5-mini
IMAGE_MODEL=openai/gpt-image-1-mini
```

## Запуск

```powershell
.\.venv\Scripts\Activate.ps1
python main.py
```

Важно: одновременно должен быть запущен только один экземпляр бота, иначе Telegram вернет ошибку `Conflict: terminated by other getUpdates request`.

## Команды бота

- `/start` - показать главное меню;
- `/mode` - выбрать режим общения;
- `/reset` - очистить историю диалога;
- `/image` - включить генерацию изображения по следующему сообщению;
- `/image текст запроса` - сразу сгенерировать изображение по запросу.

## Режимы общения

Режимы задаются в `prompts.json`. Для добавления нового режима добавьте объект в блок `prompts` и при необходимости обновите `default_prompt`.

## Файлы проекта

- `main.py` - обработчики Telegram, чат, генерация изображений;
- `config.py` - загрузка настроек из `.env`;
- `memory.py` - локальная история диалогов;
- `economics.py` - расчет примерной стоимости;
- `bot_logging.py` - настройка логирования;
- `prompts.json` - режимы и системные промпты;
- `.env.example` - пример переменных окружения.

## Безопасность

Не публикуйте `.env`, логи, `.venv` и локальную историю диалогов. Эти файлы исключены через `.gitignore`.
