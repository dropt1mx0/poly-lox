#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
main.py — POLY-LOX v4.1 (FIXED)

ИСПРАВЛЕНИЯ:
  ✅ BUG: FOKHelper не передавался в TradeTracker
           Теперь tracker.set_fok_helper(fok_helper) вызывается явно
           после инициализации обоих объектов.
           Без этого _delayed_sell не мог выставить SELL ордер.
"""

import logging
import threading
import asyncio
import os
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - [%(levelname)s] - %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("poly_lox.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

from telegram.ext import Application, CommandHandler, CallbackQueryHandler
from telegram.request import HTTPXRequest

from config import (
    BOT_TOKEN, PRIVATE_KEY, POLYGON_RPC, FUNDER_ADDRESS,
    POLY_API_KEY, POLY_API_SECRET, POLY_API_PASSPHRASE,
    TOR_PROXY, DEFAULT_STAKE, ADMIN_CHAT_ID,
)
from simple_trader import SimpleTrader
from fok_helper import FOKHelper
from bot_handlers import (
    start, help_command, balance_command, approve_command,
    allowance_command, set_stake, status_command, pnl_command,
    stop_trading, resume_trading, button_callback,
    price_filter_command, docs_command,
    get_bot_commands, set_trader, set_tracker as set_bot_tracker,
)
from signal_processor import (
    process_signals, set_trader as set_signal_trader,
    set_loop, stop_processor, set_stake as set_signal_stake,
)
from trade_tracker import TradeTracker, monitor_trades


# ── Tor патч ──────────────────────────────────────────────────────────────────

def _setup_tor(tor_proxy: str = None) -> bool:
    if not tor_proxy:
        print("⚠️  TOR_PROXY не задан — CLOB может быть недоступен")
        return False
    try:
        from httpx_compat import make_httpx_client

        try:
            test = make_httpx_client(tor_proxy, timeout=5.0)
            test.close()
        except Exception as e:
            if "socks" in str(e).lower() or "socksio" in str(e).lower():
                print("❌ httpx не поддерживает SOCKS!\n   pip install 'httpx[socks]'")
                return False

        new_client = make_httpx_client(tor_proxy, timeout=30.0, http2=False)

        import py_clob_client.http_helpers.helpers as clob_helpers
        clob_helpers._http_client = new_client
        print(f"✅ py_clob_client → Tor ({tor_proxy})")

        try:
            r = new_client.get("https://clob.polymarket.com/ok", timeout=15)
            print(f"✅ CLOB API: {r.text.strip()}")
            return True
        except Exception as e:
            err = str(e)
            if "Connection refused" in err:
                print("❌ CLOB недоступен через Tor!\n   systemctl status tor")
                return False
            print(f"⚠️  CLOB проверка: {err[:80]}. Продолжаю…")
            return True

    except Exception as e:
        print(f"❌ Ошибка настройки Tor: {e}")
        return False


def _has_proxy(client) -> bool:
    try:
        mounts = getattr(client, '_mounts', {})
        for v in mounts.values():
            if v is None:
                continue
            if 'proxy' in type(v).__name__.lower():
                return True
            if hasattr(v, '_proxy') and v._proxy:
                return True
            if hasattr(v, 'proxy') and v.proxy:
                return True
        if getattr(client, '_proxies', None):
            return True
        return False
    except Exception:
        return False


def _install_tor_keepalive(tor_proxy: str):
    def _keepalive():
        import time
        while True:
            try:
                import py_clob_client.http_helpers.helpers as clob_helpers
                from httpx_compat import make_httpx_client

                client = getattr(clob_helpers, '_http_client', None)
                if client is None or not _has_proxy(client):
                    logger.warning("🔧 Tor клиент сбросился — перепатчиваю…")
                    try:
                        clob_helpers._http_client = make_httpx_client(
                            tor_proxy, timeout=30.0, http2=False
                        )
                        logger.info("✅ Tor клиент восстановлен")
                    except Exception as e:
                        logger.error(f"❌ Не удалось восстановить Tor: {e}")
            except Exception as e:
                logger.debug(f"keepalive: {e}")
            time.sleep(30)

    t = threading.Thread(target=_keepalive, daemon=True, name="TorKeepalive")
    t.start()
    logger.info("✅ Tor keepalive запущен (30с)")


async def _setup_commands(app: Application):
    await app.bot.set_my_commands(get_bot_commands())
    logger.info("✅ Команды меню установлены")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("\n" + "=" * 70)
    print("  POLY-LOX TRADING BOT v4.1 (FIXED)")
    print("=" * 70)
    print(f"  PROXY:  {FUNDER_ADDRESS}")
    print(f"  RPC:    {POLYGON_RPC[:60]}…")
    print(f"  Ставка: ${DEFAULT_STAKE:.2f}  |  Shares = ставка ÷ цена (дробные)")
    print(f"  Tor:    {TOR_PROXY}")
    print("=" * 70 + "\n")

    # 1. Tor патч
    tor_ok = _setup_tor(TOR_PROXY)
    if not tor_ok and TOR_PROXY:
        print("\n⚠️  Tor не настроен — продолжаю без него.\n")

    # 2. Tor keepalive
    if TOR_PROXY:
        _install_tor_keepalive(TOR_PROXY)

    # 3. Трейдер
    print("🔄 Инициализирую трейдер…")
    try:
        trader = SimpleTrader(
            PRIVATE_KEY, POLYGON_RPC, FUNDER_ADDRESS,
            clob_api_url   = "https://clob.polymarket.com",
            api_key        = POLY_API_KEY,
            api_secret     = POLY_API_SECRET,
            api_passphrase = POLY_API_PASSPHRASE,
            tor_proxy      = TOR_PROXY,
        )
    except Exception as e:
        print(f"❌ КРИТИЧЕСКАЯ ОШИБКА: {e}")
        import traceback; traceback.print_exc()
        sys.exit(1)

    set_trader(trader)
    set_signal_trader(trader)
    set_signal_stake(DEFAULT_STAKE)

    # 4. FOKHelper — создаём ОДИН раз, передаём везде
    fok_helper = FOKHelper(trader)

    # 5. Трекер
    tracker = TradeTracker(
        trader    = trader,
        bot_token = BOT_TOKEN,
        chat_id   = ADMIN_CHAT_ID,
        tor_proxy = TOR_PROXY,
    )

    # ── КЛЮЧЕВОЕ ИСПРАВЛЕНИЕ: передаём fok_helper в трекер ──────────────────
    # Без этого _delayed_sell не мог выставить SELL ордер
    tracker.set_fok_helper(fok_helper)

    from signal_processor import set_tracker
    set_tracker(tracker)
    set_bot_tracker(tracker)

    # 6. Telegram bot
    request = HTTPXRequest(
        connection_pool_size = 10,
        connect_timeout      = 30.0,
        read_timeout         = 30.0,
        write_timeout        = 30.0,
    )
    app = Application.builder().token(BOT_TOKEN).request(request).build()

    app.add_handler(CommandHandler("start",     start))
    app.add_handler(CommandHandler("help",      help_command))
    app.add_handler(CommandHandler("balance",   balance_command))
    app.add_handler(CommandHandler("approve",   approve_command))
    app.add_handler(CommandHandler("allowance", allowance_command))
    app.add_handler(CommandHandler("stake",     set_stake))
    app.add_handler(CommandHandler("status",    status_command))
    app.add_handler(CommandHandler("pnl",       pnl_command))
    app.add_handler(CommandHandler("stop",      stop_trading))
    app.add_handler(CommandHandler("resume",    resume_trading))
    app.add_handler(CommandHandler("price",     price_filter_command))
    app.add_handler(CommandHandler("setprice",  price_filter_command))
    app.add_handler(CommandHandler("docs",      docs_command))
    app.add_handler(CallbackQueryHandler(button_callback))

    # 7. asyncio loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    set_loop(loop)

    # 8. Фоновые потоки
    threading.Thread(
        target=process_signals, daemon=True, name="SignalProcessor"
    ).start()
    logger.info("✅ SignalProcessor запущен")

    async def _monitor():
        await monitor_trades(tracker, interval=60)

    threading.Thread(
        target=lambda: asyncio.run(_monitor()),
        daemon=True, name="TradeMonitor",
    ).start()
    logger.info("✅ TradeMonitor запущен")

    loop.run_until_complete(_setup_commands(app))

    print("\n" + "=" * 70)
    print("✅ POLY-LOX v4.1 ЗАПУЩЕН — ожидаю сигналы…")
    print("   Shares = ставка ÷ цена (дробные)")
    print("   Авто-клейм: SELL @ $0.99 через 45с после покупки")
    print("=" * 70 + "\n")

    try:
        app.run_polling()
    except KeyboardInterrupt:
        print("\n👋 Останавливаю…")
    finally:
        stop_processor()
        logger.info("👋 POLY-LOX остановлен")


if __name__ == "__main__":
    main()