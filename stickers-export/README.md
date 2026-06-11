# stickers-export

Telegram bot that exports entire sticker packs as ZIP archives.

Send a sticker to the bot, it downloads the full pack and sends back a ZIP with all sticker files and a `pack.json` metadata file.

## Setup

```bash
cp .env.example .env
# edit .env with your values
uv sync
uv run python bot.py
```

## Environment variables

| Variable | Description |
|---|---|
| `BOT_TOKEN` | Telegram bot token from [@BotFather](https://t.me/BotFather) |
| `ALLOWED_CHAT_IDS` | Comma-separated chat IDs allowed to use the bot |

## Archive contents

- `NNN_<unique_id>.webp` / `.tgs` / `.webm` — sticker files
- `pack.json` — pack name, title, type, and per-sticker emoji/dimensions/file IDs
