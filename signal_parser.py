#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
signal_parser.py — POLY-LOX

Парсит сигналы из Telegram-канала Polymarket.

ПРИОРИТЕТ Direction:
  1. Текст "Direction: Up/Down"   — P1 (самый надёжный)
  2. Эмодзи 🟢/🔴               — P2
  3. Слово в тексте ссылки       — P3
"""

import re
from typing import Optional, Dict
import logging

logger = logging.getLogger(__name__)

SUPPORTED_ASSETS = {"btc", "eth", "sol", "xrp"}


def parse_signal(text: str) -> Optional[Dict]:
    try:
        # Отсекаем результаты WIN/LOSS
        first_line = text.split("\n")[0]
        if any(kw in first_line for kw in ("❌ LOSS", "✅ WIN")):
            logger.info("⏭️  Пропускаю результат (WIN/LOSS)")
            return None

        # Ссылка на Polymarket
        url_match = re.search(r'\[([^\]]+)\]\(([^)]+polymarket\.com[^)]*)\)', text)
        if not url_match:
            logger.warning("❌ Нет ссылки на polymarket.com")
            return None

        link_text  = url_match.group(1)
        market_url = url_match.group(2)

        # Направление: P1 → P2 → P3
        direction = None

        field_match = re.search(
            r'Direction\s*[:\*\s]+\**(Up|Down)\**', text, re.IGNORECASE
        )
        if field_match:
            direction = field_match.group(1).lower()
            logger.info(f"✅ Direction из поля (P1): {direction.upper()}")

        if not direction:
            emoji_match = re.search(r'([🟢🔴])', text)
            if emoji_match:
                direction = "up" if emoji_match.group(1) == "🟢" else "down"
                logger.info(f"✅ Direction по эмодзи (P2): {direction.upper()}")

        if not direction:
            clean = re.sub(r'Up\s+or\s+Down', '', link_text, flags=re.IGNORECASE)
            fb = re.search(r'\b(Up|Down)\b', clean, re.IGNORECASE)
            if fb:
                direction = fb.group(1).lower()
                logger.info(f"✅ Direction из ссылки (P3): {direction.upper()}")

        if not direction:
            logger.warning("❌ Direction не определён")
            return None

        # Event ID (10 цифр в конце URL)
        event_id_match = re.search(r'-(\d{10})(?:\?|/|$)', market_url)
        event_id = event_id_match.group(1) if event_id_match else None

        if not event_id or not event_id.isdigit():
            logger.warning(f"❌ Event ID не найден: {market_url}")
            return None

        # Asset
        asset = "btc"
        for a in SUPPORTED_ASSETS:
            if a in market_url.lower():
                asset = a
                break

        # Entry price (справочная)
        price_match = re.search(
            r'(?:Real Signal Entry|Entry)[:\s]*\$?(\d+\.?\d*)', text, re.IGNORECASE
        )
        if not price_match:
            price_match = re.search(r'\$(\d+\.?\d*)', text)

        entry_price = float(price_match.group(1)) if price_match else 0.5
        if not (0.01 <= entry_price <= 0.99):
            entry_price = 0.5

        logger.info(
            f"🎯 СИГНАЛ: {asset.upper()} {direction.upper()} "
            f"event={event_id} ref_price=${entry_price}"
        )

        return {
            "url":         market_url,
            "event_id":    event_id,
            "asset":       asset,
            "direction":   direction,
            "entry_price": entry_price,
            "full_text":   text,
        }

    except Exception as e:
        logger.error(f"❌ Ошибка парсинга: {e}", exc_info=True)
        return None