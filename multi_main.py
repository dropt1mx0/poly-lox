#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
multi_main.py — POLY-LOX Multi-User v1.5 (NO SELL)

ИЗМЕНЕНИЯ v1.5:
  ✅ Убран sell_order_id из add_kwargs в _trade_for_user
  ✅ Уведомления обновлены — ручной клейм вместо авто-SELL
  ✅ Все остальные исправления v1.4 сохранены:
     - notify() plain text
     - Интегрирован admin_trading_patch
"""

import logging
import threading
import asyncio
import os
import sys
import time
import json
from datetime import datetime, timezone, timedelta
from typing import Optional

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - [%(levelname)s] - %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("poly_lox_multi.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

from pathlib import Path
from dotenv import load_dotenv

env_path = Path(__file__).parent / ".env"
if not env_path.exists():
    print(f"❌ .env не найден: {env_path}")
    sys.exit(1)
load_dotenv(env_path)

from telegram.ext import Application, CommandHandler, CallbackQueryHandler
from telegram.request import HTTPXRequest

from config import BOT_TOKEN, POLYGON_RPC, TOR_PROXY, ADMIN_CHAT_ID, CLOB_API_URL

from user_manager import UserManager
from multi_bot_handlers import (
    set_user_manager, set_admin_id,
    mu_start, mu_balance, mu_pnl, mu_status,
    mu_stop, mu_resume, mu_stake, mu_price, mu_help,
    mu_callback,
    admin_menu, admin_users, admin_broadcast,
    get_bot_commands,
)

import admin_trading_patch as atp

SIGNALS_FILE   = "signals_queue.json"
CHECK_INTERVAL = 2


# ── Tor ───────────────────────────────────────────────────────────────────────

def _setup_tor(tor_proxy: str) -> bool:
    if not tor_proxy:
        return False
    try:
        from httpx_compat import make_httpx_client
        client = make_httpx_client(tor_proxy, timeout=30.0, http2=False)
        import py_clob_client.http_helpers.helpers as clob_helpers
        clob_helpers._http_client = client
        print(f"✅ py_clob_client → Tor ({tor_proxy})")
        try:
            r = client.get("https://clob.polymarket.com/ok", timeout=15)
            print(f"✅ CLOB API: {r.text.strip()}")
        except Exception as e:
            print(f"⚠️  CLOB проверка: {str(e)[:80]}")
        return True
    except Exception as e:
        print(f"❌ Tor setup: {e}")
        return False


def _install_tor_keepalive(tor_proxy: str):
    def _loop():
        while True:
            try:
                import py_clob_client.http_helpers.helpers as clob_helpers
                from httpx_compat import make_httpx_client
                client = getattr(clob_helpers, "_http_client", None)
                if client is None or getattr(client, "is_closed", False):
                    logger.warning("🔧 Tor клиент сбросился — восстанавливаю…")
                    clob_helpers._http_client = make_httpx_client(
                        tor_proxy, timeout=30.0, http2=False
                    )
                    logger.info("✅ Tor клиент восстановлен")
            except Exception as e:
                logger.debug(f"tor keepalive: {e}")
            time.sleep(30)

    threading.Thread(target=_loop, daemon=True, name="TorKeepalive").start()
    logger.info("✅ Tor keepalive запущен")


# ── Патч mu_callback ──────────────────────────────────────────────────────────

from telegram import Update
from telegram.ext import ContextTypes


async def _patched_mu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query and query.data and query.data.startswith(atp.ADMIN_TRADE_CALLBACKS):
        await atp.admin_trade_callback(update, context)
        return
    await mu_callback(update, context)


# ── Мульти-юзер обработчик сигналов ──────────────────────────────────────────

class MultiSignalProcessor:
    def __init__(self, user_manager: UserManager, loop: asyncio.AbstractEventLoop):
        self.um        = user_manager
        self.loop      = loop
        self.running   = True
        self.processed: set = set()

    def stop(self):
        self.running = False

    def _read_queue(self) -> list:
        try:
            if not os.path.exists(SIGNALS_FILE):
                return []
            with open(SIGNALS_FILE, encoding="utf-8") as f:
                content = f.read().strip()
            return json.loads(content) if content else []
        except Exception as e:
            logger.error(f"❌ Чтение очереди: {e}")
            return []

    def _mark_processed(self, text: str):
        try:
            queue = self._read_queue()
            for item in queue:
                if item.get("text") == text and not item.get("processed"):
                    item["processed"]    = True
                    item["processed_at"] = datetime.now().isoformat()
                    break
            with open(SIGNALS_FILE, "w", encoding="utf-8") as f:
                json.dump(queue, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"❌ mark_processed: {e}")

    def run(self):
        logger.info("🔄 MultiSignalProcessor запущен")
        while self.running:
            try:
                queue = self._read_queue()
                for item in queue:
                    text      = item.get("text", "")
                    signal_id = text[:60]

                    if item.get("processed") or signal_id in self.processed:
                        continue

                    received_at = item.get("received_at", datetime.now().isoformat())
                    logger.info(f"📥 Новый сигнал: {text[:80]}…")

                    if self.loop and self.loop.is_running():
                        future = asyncio.run_coroutine_threadsafe(
                            self._dispatch(text, received_at), self.loop
                        )
                        try:
                            future.result(timeout=180)
                        except Exception as e:
                            logger.error(f"❌ dispatch: {e}", exc_info=True)
                        finally:
                            self._mark_processed(text)
                            self.processed.add(signal_id)

                    time.sleep(1)
                    break
                else:
                    time.sleep(CHECK_INTERVAL)

            except Exception as e:
                logger.critical(f"💀 MultiProcessor: {e}", exc_info=True)
                time.sleep(5)

    async def _dispatch(self, text: str, received_at: str):
        from signal_parser import parse_signal

        signal = parse_signal(text)
        if not signal:
            return

        direction = signal["direction"]
        asset     = signal.get("asset", "btc")
        event_id  = signal.get("event_id", "")

        ready  = self.um.ready_users()
        active = {tid: cfg for tid, cfg in ready.items() if cfg.trading_enabled}
        paused = len(ready) - len(active)

        logger.info(
            f"📡 {asset.upper()} {direction.upper()} event={event_id} "
            f"→ {len(active)} активных юзеров"
            + (f" ({paused} на паузе)" if paused else "")
        )

        if not active:
            return

        tasks   = [self._trade_for_user(cfg, signal) for cfg in active.values()]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        ok  = sum(1 for r in results if r is True)
        err = sum(1 for r in results if isinstance(r, Exception))
        logger.info(f"✅ Итог: {ok}/{len(tasks)} исполнено, {err} ошибок")

    async def _trade_for_user(self, cfg, signal: dict) -> Optional[bool]:
        from fok_helper import MIN_AMOUNT_USD

        tg_id     = cfg.tg_id
        direction = signal["direction"]
        asset     = signal.get("asset", "btc")
        event_id  = signal.get("event_id", "")

        try:
            eid, market_info = await self._find_market(cfg, asset, event_id)
            if not eid or not market_info:
                logger.warning(f"⚠️  tg_id={tg_id}: маркет не найден ({asset} {event_id})")
                return False

            idx = 0 if direction == "up" else 1
            try:
                real_price = float(market_info["outcome_prices"][idx])
            except Exception as e:
                logger.error(f"❌ tg_id={tg_id}: цена недоступна: {e}")
                return False

            real_price = max(0.01, min(0.97, real_price))

            if real_price > cfg.max_fok_price:
                logger.info(
                    f"🚫 tg_id={tg_id}: цена ${real_price:.4f} "
                    f"> лимита ${cfg.max_fok_price:.2f} — пропуск"
                )
                return False

            order_amount = round(cfg.stake, 4)
            if order_amount < MIN_AMOUNT_USD:
                logger.error(f"❌ tg_id={tg_id}: ставка ${order_amount} < ${MIN_AMOUNT_USD}")
                if cfg.tracker:
                    cfg.tracker.notify(
                        f"❌ Ставка ниже минимума\n"
                        f"${order_amount} — минимум: ${MIN_AMOUNT_USD}\n"
                        f"Измени: /stake"
                    )
                return False

            usdc = cfg.trader.get_usdc_balance()
            if usdc >= 0 and usdc < order_amount:
                logger.warning(f"⚠️  tg_id={tg_id}: мало USDC ${usdc:.2f} < ${order_amount:.2f}")
                if cfg.tracker:
                    cfg.tracker.notify(
                        f"⚠️ Мало USDC\n"
                        f"Баланс: ${usdc:.2f} — нужно: ${order_amount:.2f}"
                    )
                return False

            if not cfg.trader.check_gas():
                logger.warning(f"⚠️  tg_id={tg_id}: мало MATIC")
                if cfg.tracker:
                    cfg.tracker.notify("⚠️ Мало MATIC для газа!")
                return False

            shares_expected = round(order_amount / real_price, 4)
            logger.info(
                f"🚀 tg_id={tg_id} слот={cfg.slot}: "
                f"{asset.upper()} {direction.upper()} "
                f"${order_amount:.2f} @ ~${real_price:.4f} — {shares_expected:.4f}sh"
            )

            order_result = cfg.fok_helper.buy_guaranteed(
                event_id     = eid,
                direction    = direction,
                amount_usd   = order_amount,
                signal_price = real_price,
                asset        = asset,
                max_price    = cfg.max_fok_price,
            )

            if not order_result:
                err = order_result.error if order_result else "unknown"
                logger.warning(f"⚠️  tg_id={tg_id}: FOK не исполнен: {err}")
                if cfg.tracker:
                    cfg.tracker.notify(
                        f"⚠️ FOK не исполнен\n"
                        f"{asset.upper()} {direction.upper()}\n"
                        f"Ставка: ${order_amount:.2f} — цена: ${real_price:.4f}\n"
                        f"Причина: {err[:150]}"
                    )
                return False

            if cfg.tracker:
                ep  = order_result.executed_price
                ea  = order_result.executed_amount
                es  = order_result.executed_shares
                oid = order_result.order_id

                token_key = "yes_token_id" if direction == "up" else "no_token_id"
                token_id  = market_info.get(token_key, "")

                import inspect
                add_kwargs = dict(
                    event_id     = eid,
                    asset        = asset,
                    direction    = direction,
                    amount       = ea,
                    price        = ep,
                    size         = es,
                    order_id     = str(oid),
                    condition_id = market_info.get("condition_id", ""),
                    token_id     = token_id,
                )
                sig      = inspect.signature(cfg.tracker.add_trade)
                filtered = {k: v for k, v in add_kwargs.items() if k in sig.parameters}
                cfg.tracker.add_trade(**filtered)

            logger.info(
                f"✅ tg_id={tg_id}: ордер исполнен "
                f"{order_result.executed_shares:.4f}sh @ ${order_result.executed_price:.4f}"
            )
            return True

        except Exception as e:
            logger.error(f"❌ _trade_for_user tg_id={tg_id}: {e}", exc_info=True)
            return False

    async def _find_market(self, cfg, asset: str, hint_event_id: str = None):
        if hint_event_id and str(hint_event_id).isdigit():
            try:
                info = cfg.trader.get_market_info(hint_event_id, asset=asset)
                if info and info.get("accepting"):
                    return hint_event_id, info
            except Exception as e:
                logger.debug(f"hint {hint_event_id}: {e}")

        now = datetime.now(timezone.utc)
        for delta in [0, 15, 30, -15, 45]:
            slot = now + timedelta(minutes=delta)
            slot = slot.replace(minute=(slot.minute // 15) * 15, second=0, microsecond=0)
            eid  = str(int(slot.timestamp()))
            try:
                info = cfg.trader.get_market_info(eid, asset=asset)
                if info and info.get("accepting"):
                    return eid, info
            except Exception as e:
                logger.debug(f"slot delta={delta}: {e}")

        return None, None


# ── Мониторинг сделок ─────────────────────────────────────────────────────────

async def monitor_all_users(user_manager: UserManager, interval: int = 60):
    logger.info(f"🔍 Мониторинг сделок всех юзеров (каждые {interval}с)")
    while True:
        await asyncio.sleep(interval)
        for tg_id, cfg in user_manager.ready_users().items():
            if cfg.tracker:
                try:
                    await cfg.tracker.check_open_trades()
                except Exception as e:
                    logger.error(f"❌ monitor tg_id={tg_id}: {e}", exc_info=True)


async def _setup_commands(app: Application):
    await app.bot.set_my_commands(get_bot_commands())
    logger.info("✅ Команды меню установлены")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("\n" + "=" * 70)
    print("  POLY-LOX — MULTI-USER MODE v1.5 (NO SELL)")
    print("=" * 70)

    # 1. Tor
    if TOR_PROXY:
        _setup_tor(TOR_PROXY)
        _install_tor_keepalive(TOR_PROXY)
    else:
        print("⚠️  TOR_PROXY не задан")

    # 2. Загружаем юзеров
    print("\n🔄 Загружаю пользователей из .env…")
    um = UserManager().load()
    if um.count() == 0:
        print("❌ Нет зарегистрированных пользователей")
        print("   Заполни USER_N_TG_ID, USER_N_PRIVATE_KEY, … в .env")
        sys.exit(1)
    print(f"✅ Загружено: {um.count()} пользователей")

    # 3. Инициализируем трейдеры
    print("\n🔄 Инициализирую трейдеры…")
    um.init_traders(
        polygon_rpc  = POLYGON_RPC,
        clob_api_url = CLOB_API_URL,
        tor_proxy    = TOR_PROXY,
        bot_token    = BOT_TOKEN,
    )
    print(f"✅ Готово: {um.ready_count()}/{um.count()} трейдеров")

    if um.ready_count() == 0:
        print("❌ Ни один трейдер не инициализирован — проверь .env")
        sys.exit(1)

    print("\n📋 Параметры пользователей:")
    for tg_id, cfg in um.ready_users().items():
        print(
            f"   Слот {cfg.slot} | tg_id={tg_id} | "
            f"stake=${cfg.stake:.2f} | "
            f"max_price=${cfg.max_fok_price:.2f} | "
            f"slippage={cfg.max_slippage*100:.0f}%"
        )

    # 4. Bot handlers
    admin_id = int(ADMIN_CHAT_ID) if ADMIN_CHAT_ID else 0
    set_user_manager(um)
    set_admin_id(admin_id)

    atp.init(um, admin_id)
    print(f"✅ Admin trading patch инициализирован (admin_id={admin_id})")

    # 5. Telegram app
    request = HTTPXRequest(
        connection_pool_size = 10,
        connect_timeout      = 30.0,
        read_timeout         = 30.0,
        write_timeout        = 30.0,
    )
    app = Application.builder().token(BOT_TOKEN).request(request).build()

    # Команды юзеров
    app.add_handler(CommandHandler("start",     mu_start))
    app.add_handler(CommandHandler("balance",   mu_balance))
    app.add_handler(CommandHandler("pnl",       mu_pnl))
    app.add_handler(CommandHandler("status",    mu_status))
    app.add_handler(CommandHandler("stop",      mu_stop))
    app.add_handler(CommandHandler("resume",    mu_resume))
    app.add_handler(CommandHandler("stake",     mu_stake))
    app.add_handler(CommandHandler("price",     mu_price))
    app.add_handler(CommandHandler("setprice",  mu_price))
    app.add_handler(CommandHandler("help",      mu_help))

    # Команды администратора
    app.add_handler(CommandHandler("adminmenu", admin_menu))
    app.add_handler(CommandHandler("users",     admin_users))
    app.add_handler(CommandHandler("broadcast", admin_broadcast))

    # Admin торговля
    app.add_handler(CommandHandler("admin_trade_status", atp.admin_trade_status))
    app.add_handler(CommandHandler("admin_stop_all",     atp.admin_stop_all))
    app.add_handler(CommandHandler("admin_start_all",    atp.admin_start_all))
    app.add_handler(CommandHandler("admin_user",         atp.admin_user_control))

    # Callback handler
    app.add_handler(CallbackQueryHandler(_patched_mu_callback))

    # 6. asyncio loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    # 7. MultiSignalProcessor
    processor = MultiSignalProcessor(um, loop)
    threading.Thread(
        target=processor.run, daemon=True, name="MultiSignalProcessor"
    ).start()
    logger.info("✅ MultiSignalProcessor запущен")

    # 8. Мониторинг сделок
    threading.Thread(
        target=lambda: asyncio.run(monitor_all_users(um, interval=60)),
        daemon=True, name="MultiTradeMonitor",
    ).start()
    logger.info("✅ MultiTradeMonitor запущен")

    loop.run_until_complete(_setup_commands(app))

    print("\n" + "=" * 70)
    print(f"✅ POLY-LOX MULTI-USER v1.5 ЗАПУЩЕН | {um.ready_count()} трейдеров активно")
    print(f"   Admin ID: {admin_id}")
    print(f"   Клейм вручную на polymarket.com при выигрыше")
    print("=" * 70 + "\n")

    try:
        app.run_polling()
    except KeyboardInterrupt:
        print("\n👋 Останавливаю…")
    finally:
        processor.stop()
        logger.info("👋 POLY-LOX Multi-User остановлен")


if __name__ == "__main__":
    main()