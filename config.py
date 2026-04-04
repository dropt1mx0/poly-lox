#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
config.py — POLY-LOX v4.3 (FIXED)

ИСПРАВЛЕНИЯ:
  ✅ POLYGON_RPC по умолчанию — заменён с drpc.org на llamarpc.com
     drpc.org даёт 400 Bad Request → бесконечный reconnect loop в логах
  ✅ PRIVATE_KEY, FUNDER_ADDRESS — необязательны в multi-user режиме
  ✅ Убраны жёсткие exit() для переменных кошелька
  ✅ Добавлены DEFAULT_STAKE, MIN_STAKE, MAX_STAKE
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

# ── Polygon RPC ───────────────────────────────────────────────────────────────
# ИСПРАВЛЕНИЕ: drpc.org нестабилен (400 Bad Request) → используем llamarpc как дефолт
# drpc.org из .env всё равно будет использован если задан, но в simple_trader.py
# он идёт в конец списка fallback
POLYGON_RPC = os.getenv("POLYGON_RPC", "https://polygon.llamarpc.com")
if not POLYGON_RPC:
    print("❌ ОШИБКА: POLYGON_RPC не задан")
    exit(1)

# Предупреждение если используется нестабильный RPC
if "drpc.org" in POLYGON_RPC:
    print("⚠️  ВНИМАНИЕ: polygon.drpc.org нестабилен (даёт 400 Bad Request).")
    print("   Рекомендуется заменить в .env на: https://polygon.llamarpc.com")
    print("   Бот автоматически переключится на резервный RPC при ошибках.")

# ── Кошельки (ОПЦИОНАЛЬНЫ в multi-user режиме) ────────────────────────────────
PRIVATE_KEY    = os.getenv("PRIVATE_KEY", "")
FUNDER_ADDRESS = os.getenv("FUNDER_ADDRESS", "")

# ── CLOB API ──────────────────────────────────────────────────────────────────
CLOB_API_URL        = os.getenv("CLOB_API_URL", "https://clob.polymarket.com")
POLY_API_KEY        = os.getenv("POLY_API_KEY", "")
POLY_API_SECRET     = os.getenv("POLY_API_SECRET", "")
POLY_API_PASSPHRASE = os.getenv("POLY_API_PASSPHRASE", "")

# ── Прокси ───────────────────────────────────────────────────────────────────
TOR_PROXY = os.getenv("TOR_PROXY", "socks5h://127.0.0.1:9050")

# ── Торговые параметры ────────────────────────────────────────────────────────
DEFAULT_STAKE = float(os.getenv("DEFAULT_STAKE", "2.5"))
MIN_STAKE     = float(os.getenv("MIN_STAKE", "1.0"))
MAX_STAKE     = float(os.getenv("MAX_STAKE", "1000.0"))
MAX_FOK_PRICE = float(os.getenv("MAX_FOK_PRICE", "0.99"))

print(f"  💵 Ставка по умолч.: ${DEFAULT_STAKE}  (shares = ставка / цена)")
print(f"  🔒 Макс цена:        ${MAX_FOK_PRICE}")
print(f"  👥 Доступ:           {len(ALLOWED_USERS)} польз.")
print(f"  🌐 RPC:              {POLYGON_RPC[:50]}")