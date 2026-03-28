#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
userbot_relay.py — POLY-LOX

Читает сигналы из Telegram-канала и пишет в signals_queue.json.
Запускается отдельным процессом: python userbot_relay.py
"""

import asyncio
import logging
import os
import json
from datetime import datetime, timezone
from telethon import TelegramClient, events
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

API_ID     = int(os.getenv("API_ID", "0"))
API_HASH   = os.getenv("API_HASH", "")
USER_PHONE = os.getenv("USER_PHONE", "")

try:
    SIGNAL_CHANNEL = int(os.getenv("SOURCE_CHAT_ID", "0"))
except ValueError:
    SIGNAL_CHANNEL = os.getenv("SOURCE_CHAT_ID", "@polymarket_ultimate")

SIGNALS_FILE = "signals_queue.json"


def _is_result(text: str) -> bool:
    if not text:
        return True
    first = text.split("\n")[0]
    return any(kw in first for kw in ("❌ LOSS", "✅ WIN")) or \
           any(kw in text for kw in ("P&L:", "🏆P&L"))


def _save(text: str) -> bool:
    try:
        queue: list = []
        if os.path.exists(SIGNALS_FILE):
            with open(SIGNALS_FILE, encoding="utf-8") as f:
                content = f.read().strip()
                queue = json.loads(content) if content else []

        queue.append({
            "text":        text,
            "received_at": datetime.now(timezone.utc).isoformat(),
            "processed":   False,
        })

        # Храним не более 200 записей
        with open(SIGNALS_FILE, "w", encoding="utf-8") as f:
            json.dump(queue[-200:], f, indent=2, ensure_ascii=False)

        logger.info(f"✅ Сигнал сохранён (очередь: {len(queue)})")
        return True
    except Exception as e:
        logger.error(f"❌ Сохранение: {e}")
        return False


async def main():
    if not API_ID or not API_HASH or not USER_PHONE:
        logger.error("❌ API_ID, API_HASH или USER_PHONE не заданы в .env")
        return

    client = TelegramClient("user_session", API_ID, API_HASH)

    logger.info("🔄 Подключение к Telegram…")
    await client.start(phone=USER_PHONE)
    logger.info("✅ Юзер-бот подключён")

    channel = await client.get_entity(SIGNAL_CHANNEL)
    logger.info(f"✅ Канал: {getattr(channel, 'title', SIGNAL_CHANNEL)}")

    stats = {"total": 0, "signals": 0, "skipped": 0}

    @client.on(events.NewMessage(chats=channel))
    async def handler(event):
        text = event.message.text or ""
        stats["total"] += 1

        if _is_result(text):
            stats["skipped"] += 1
            logger.debug(f"⏭️  Результат #{stats['skipped']}")
            return

        stats["signals"] += 1
        logger.info(f"📥 Сигнал #{stats['signals']}: {text[:60]}…")
        _save(text)

    logger.info(f"👂 Слушаю канал {SIGNAL_CHANNEL}…")
    await client.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("👋 Остановлен")