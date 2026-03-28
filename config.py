#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
config.py — POLY-LOX v4.1

Загружает конфигурацию из .env файла.
BUG 5 FIX: Исправлен устаревший комментарий — shares дробные (без floor) с v4.1
"""

import os
from pathlib import Path
from dotenv import load_dotenv

env_path = Path(__file__).parent / '.env'
if not env_path.exists():
    print(f"❌ ОШИБКА: .env не найден в {Path(__file__).parent}")
    exit(1)

load_dotenv(env_path)
print("✅ Конфигурация загружена")

# ── Telegram ──────────────────────────────────────────────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    print("❌ ОШИБКА: BOT_TOKEN не задан")
    exit(1)

ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "")

_extra = os.getenv("EXTRA_USERS", "")
ALLOWED_USERS = set(filter(None, [ADMIN_CHAT_ID] + _extra.split(",")))
ALLOWED_USERS = {int(x) for x in ALLOWED_USERS if x.strip().lstrip("-").isdigit()}

# ── Userbot ───────────────────────────────────────────────────────────────────
USER_PHONE     = os.getenv("USER_PHONE")
API_ID         = int(os.getenv("API_ID", "0"))
API_HASH       = os.getenv("API_HASH")
SIGNAL_CHANNEL = os.getenv("SIGNAL_CHANNEL", "@polymarket_ultimate")

try:
    SOURCE_CHAT_ID = int(os.getenv("SOURCE_CHAT_ID", "0"))
except ValueError:
    SOURCE_CHAT_ID = 0

# ── Polygon ───────────────────────────────────────────────────────────────────
POLYGON_RPC = os.getenv("POLYGON_RPC")
if not POLYGON_RPC:
    print("❌ ОШИБКА: POLYGON_RPC не задан")
    exit(1)

# ── Кошельки ─────────────────────────────────────────────────────────────────
PRIVATE_KEY = os.getenv("PRIVATE_KEY")
if not PRIVATE_KEY:
    print("❌ ОШИБКА: PRIVATE_KEY не задан")
    exit(1)

FUNDER_ADDRESS = os.getenv("FUNDER_ADDRESS")
if not FUNDER_ADDRESS:
    print("❌ ОШИБКА: FUNDER_ADDRESS не задан")
    exit(1)

# ── CLOB API ──────────────────────────────────────────────────────────────────
CLOB_API_URL        = os.getenv("CLOB_API_URL", "https://clob.polymarket.com")
POLY_API_KEY        = os.getenv("POLY_API_KEY")
POLY_API_SECRET     = os.getenv("POLY_API_SECRET")
POLY_API_PASSPHRASE = os.getenv("POLY_API_PASSPHRASE")

# ── Прокси ───────────────────────────────────────────────────────────────────
TOR_PROXY = os.getenv("TOR_PROXY", "socks5h://127.0.0.1:9050")

# ── Торговые параметры ────────────────────────────────────────────────────────
DEFAULT_STAKE = float(os.getenv("DEFAULT_STAKE", "2.5"))
MIN_STAKE     = float(os.getenv("MIN_STAKE", "1.0"))
MAX_STAKE     = float(os.getenv("MAX_STAKE", "1000.0"))
MAX_FOK_PRICE = float(os.getenv("MAX_FOK_PRICE", "0.99"))  # по умолчанию без фильтра

# BUG 5 FIX: убран устаревший комментарий "floor(ставка ÷ цена)" — shares дробные с v4.1
print(f"  💵 Ставка:    ${DEFAULT_STAKE}  (shares = ставка ÷ цена, дробные)")
print(f"  🔒 Макс цена: ${MAX_FOK_PRICE}")
print(f"  👥 Доступ:    {len(ALLOWED_USERS)} польз.")