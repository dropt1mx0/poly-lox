#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
signal_processor.py — POLY-LOX v4.1

Только FOK×5.
Shares дробные: size = stake / market_price (без floor!)
amount = stake_amount всегда (тратим ровно ставку).
После покупки — лимитный SELL @ 0.99 (авто-клейм).
"""

import logging
import time
import asyncio
import json
import os
from datetime import datetime, timezone, timedelta
from typing import Optional

from signal_parser import parse_signal
from fok_helper import FOKHelper, MIN_AMOUNT_USD

logger = logging.getLogger(__name__)

# ── Globals ───────────────────────────────────────────────────────────────────
trader                   = None
asyncio_loop             = None
signal_processor_running = True
trading_enabled          = True
stake_amount             = 2.5   # USDC — тратим ровно эту сумму на сделку
tracker                  = None
fok_helper               = None

SIGNALS_FILE        = "signals_queue.json"
TRADED_MARKETS_FILE = "traded_markets.json"
CHECK_INTERVAL      = 2
SIGNAL_RETRY_DELAY  = 3.0

processed_signals: set = set()
traded_markets: set    = set()

# ── Фильтр цены ───────────────────────────────────────────────────────────────
try:
    from config import MAX_FOK_PRICE as _cfg_max
    max_entry_price: float = float(_cfg_max)
except Exception:
    max_entry_price: float = 0.99   # по умолчанию нет ограничения

logger.info(f"🔒 Фильтр цены: ≤ ${max_entry_price:.2f}")


# ── Сеттеры ───────────────────────────────────────────────────────────────────

def set_max_price(price: float):
    global max_entry_price
    max_entry_price = float(price)
    logger.info(f"🔒 Фильтр цены обновлён: ≤ ${max_entry_price:.2f}")


def get_max_price() -> float:
    return max_entry_price


def set_tracker(t):
    global tracker, fok_helper
    tracker = t
    if trader and fok_helper is None:
        fok_helper = FOKHelper(trader)


def set_trader(instance):
    global trader, fok_helper
    trader     = instance
    fok_helper = FOKHelper(trader)
    logger.info("✅ Трейдер и FOKHelper установлены")


def set_loop(loop):
    global asyncio_loop
    asyncio_loop = loop


def set_stake(amount: float):
    global stake_amount
    stake_amount = float(amount)
    logger.info(f"💵 Ставка: ${stake_amount:.2f}")


def stop_processor():
    global signal_processor_running
    signal_processor_running = False


def enable_trading():
    global trading_enabled
    trading_enabled = True
    logger.info("✅ Торговля включена")


def disable_trading():
    global trading_enabled
    trading_enabled = False
    logger.warning("⏸️  Торговля приостановлена")


def get_status() -> dict:
    return {
        "trading_enabled": trading_enabled,
        "stake_amount":    stake_amount,
        "processed":       len(processed_signals),
        "traded_markets":  len(traded_markets),
        "max_entry_price": max_entry_price,
    }


# ── Расчёт shares (ДРОБНЫЕ) ───────────────────────────────────────────────────

def calculate_shares_info(price: float) -> dict:
    """
    Дробные shares из ставки и цены.

    size   = stake_amount / price   (дробное, без floor!)
    amount = stake_amount           (тратим ровно ставку)

    Пример: stake=$1.00, price=$0.70
      size   = 1.00/0.70 = 1.4286 shares
      amount = $1.00

    Пример: stake=$10.00, price=$0.30
      size   = 10.00/0.30 = 33.3333 shares
      amount = $10.00
    """
    if price <= 0:
        price = 0.01

    size   = round(stake_amount / price, 6)
    amount = round(stake_amount, 4)

    return {
        "shares": size,    # float, дробные
        "amount": amount,  # = stake_amount всегда
    }


# ── Traded markets (TTL 6ч) ───────────────────────────────────────────────────

def _load_traded_markets() -> set:
    try:
        if os.path.exists(TRADED_MARKETS_FILE):
            with open(TRADED_MARKETS_FILE) as f:
                data = json.load(f)
            cutoff = datetime.now(timezone.utc) - timedelta(hours=6)
            fresh  = {
                k for k, v in data.items()
                if datetime.fromisoformat(v).replace(tzinfo=timezone.utc) > cutoff
            }
            logger.info(f"📂 Загружено {len(fresh)} маркетов (TTL 6ч)")
            return fresh
    except Exception as e:
        logger.warning(f"⚠️  Не удалось загрузить traded_markets: {e}")
    return set()


def _save_traded_market(key: str):
    try:
        data = {}
        if os.path.exists(TRADED_MARKETS_FILE):
            with open(TRADED_MARKETS_FILE) as f:
                data = json.load(f)
        data[key] = datetime.now(timezone.utc).isoformat()
        with open(TRADED_MARKETS_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        logger.warning(f"⚠️  Не удалось сохранить traded_market: {e}")


traded_markets = _load_traded_markets()


# ── Очередь сигналов ──────────────────────────────────────────────────────────

def _read_queue() -> list:
    try:
        if not os.path.exists(SIGNALS_FILE):
            return []
        with open(SIGNALS_FILE, encoding="utf-8") as f:
            content = f.read().strip()
        return json.loads(content) if content else []
    except Exception as e:
        logger.error(f"❌ Чтение очереди: {e}")
        return []


def _mark_processed(text: str):
    try:
        queue = _read_queue()
        for item in queue:
            if item.get("text") == text and not item.get("processed"):
                item["processed"]    = True
                item["processed_at"] = datetime.now().isoformat()
                break
        with open(SIGNALS_FILE, "w", encoding="utf-8") as f:
            json.dump(queue, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.error(f"❌ mark_processed: {e}")


# ── Основной цикл ─────────────────────────────────────────────────────────────

def process_signals():
    logger.info("🔄 Обработчик сигналов запущен")

    while signal_processor_running:
        try:
            queue = _read_queue()

            for item in queue:
                text      = item.get("text", "")
                signal_id = text[:60]

                if item.get("processed") or signal_id in processed_signals:
                    continue

                received_at = item.get("received_at", datetime.now().isoformat())
                logger.info(f"📥 Новый сигнал: {text[:80]}…")

                if asyncio_loop and asyncio_loop.is_running():
                    future = asyncio.run_coroutine_threadsafe(
                        _process_with_retry(text, received_at), asyncio_loop
                    )
                    try:
                        future.result(timeout=180)
                    except Exception as e:
                        logger.error(f"❌ Ошибка обработки: {e}", exc_info=True)
                    finally:
                        _mark_processed(text)
                        processed_signals.add(signal_id)

                time.sleep(1)
                break

            else:
                time.sleep(CHECK_INTERVAL)

        except Exception as e:
            logger.critical(f"💀 Критическая ошибка: {e}", exc_info=True)
            time.sleep(5)


# ── Обработка с retry ─────────────────────────────────────────────────────────

async def _process_with_retry(text: str, received_at: str):
    for attempt in range(1, 4):
        try:
            result = await _process_signal(text, received_at)
            if result is not None:
                return result
            if attempt < 3:
                logger.info(f"🔄 Повтор обработки ({attempt + 1}/3)…")
                await asyncio.sleep(SIGNAL_RETRY_DELAY)
        except Exception as e:
            logger.error(f"❌ Попытка {attempt}: {e}", exc_info=True)
            if attempt < 3:
                await asyncio.sleep(SIGNAL_RETRY_DELAY)


# ── Обработка одного сигнала ──────────────────────────────────────────────────

async def _process_signal(text: str, received_at: str) -> Optional[bool]:
    signal = parse_signal(text)
    if not signal:
        return False

    direction = signal["direction"]
    asset     = signal.get("asset", "btc")
    event_id  = signal.get("event_id", "")

    logger.info(f"📊 Сигнал: {asset.upper()} {direction.upper()} event={event_id}")

    if not trading_enabled:
        logger.warning("⏸️  Торговля приостановлена — пропускаю")
        return False

    if not trader or not fok_helper:
        logger.critical("💀 Трейдер не инициализирован")
        return None

    market_key = f"{asset}_{event_id}_{direction}"
    if market_key in traded_markets:
        logger.info(f"⏭️  Уже торговали: {market_key}")
        return False

    # Поиск маркета
    eid, market_info = await _find_market(asset, event_id)
    if not eid or not market_info:
        logger.warning(f"⚠️  Нет активного маркета для {asset.upper()}")
        return None

    idx = 0 if direction == "up" else 1
    try:
        real_price = float(market_info["outcome_prices"][idx])
    except Exception as e:
        logger.error(f"❌ Цена недоступна: {e}")
        return None

    real_price = max(0.01, min(0.97, real_price))

    # Фильтр цены
    if real_price > max_entry_price:
        logger.info(
            f"🚫 Пропуск — цена ${real_price:.4f} > лимита ${max_entry_price:.2f}"
        )
        if tracker:
            tracker.notify(
                f"🚫 *Пропуск* (цена)\n"
                f"`{asset.upper()}` {direction.upper()}\n"
                f"Цена: `${real_price:.4f}` > лимита `${max_entry_price:.2f}`"
            )
        return False

    # Расчёт shares (ДРОБНЫЕ)
    # amount = stake_amount всегда; size = stake / price
    calc         = calculate_shares_info(real_price)
    order_amount = calc["amount"]   # = stake_amount
    shares_count = calc["shares"]   # дробное

    logger.info(
        f"📐 Расчёт: ${stake_amount:.4f} / ${real_price:.4f} = "
        f"{shares_count:.4f} shares (дробные)"
    )

    if order_amount < MIN_AMOUNT_USD:
        logger.error(f"❌ Ставка ${order_amount:.4f} < минимума ${MIN_AMOUNT_USD}")
        if tracker:
            tracker.notify(
                f"❌ *Ставка ниже минимума*\n"
                f"Текущая ставка: `${order_amount:.4f}` < `${MIN_AMOUNT_USD}`\n"
                f"Увеличь ставку командой /stake"
            )
        return False

    # Проверка баланса
    usdc = trader.get_usdc_balance()
    if usdc >= 0 and usdc < order_amount:
        logger.error(f"❌ Мало USDC: ${usdc:.2f} < ${order_amount:.4f}")
        if tracker:
            tracker.notify(
                f"⚠️ *Мало USDC*\n`${usdc:.2f}` < `${order_amount:.4f}`"
            )
        return False

    # Проверка газа
    if not trader.check_gas():
        logger.error("❌ Мало MATIC для газа")
        if tracker:
            tracker.notify("⚠️ *Мало MATIC для газа!*")
        return False

    logger.info(
        f"🚀 FOK: {asset.upper()} {direction.upper()} | "
        f"{shares_count:.4f}sh @ ~${real_price:.4f} = ${order_amount:.4f}"
    )

    # Размещаем FOK ордер
    try:
        order_result = fok_helper.buy_guaranteed(
            event_id     = eid,
            direction    = direction,
            amount_usd   = order_amount,
            signal_price = real_price,
            asset        = asset,
            max_price    = max_entry_price,
        )
    except Exception as e:
        logger.error(f"❌ buy_guaranteed исключение: {e}", exc_info=True)
        if tracker:
            tracker.notify(f"❌ *Исключение при ордере*\n`{str(e)[:200]}`")
        return None

    if not order_result:
        err = order_result.error if order_result else "unknown"

        if any(kw in err.lower() for kw in ("network", "connection", "socks")):
            return None

        logger.warning(f"⚠️  FOK не исполнен: {err}")

        if tracker:
            tracker.notify(
                f"⚠️ *FOK не исполнен*\n\n"
                f"📊 `{asset.upper()}` {direction.upper()}\n"
                f"💵 Цена: `${real_price:.4f}`\n"
                f"💰 Ставка: `${stake_amount:.2f}` → {shares_count:.4f}sh\n"
                f"❌ Причина: `{err[:100]}`"
            )
        return False

    # ── Ордер исполнен ────────────────────────────────────────────────────────

    traded_markets.add(market_key)
    _save_traded_market(market_key)

    ep  = order_result.executed_price
    ea  = order_result.executed_amount
    es  = order_result.executed_shares
    oid = order_result.order_id
    sid = order_result.sell_order_id

    logger.info(
        f"✅ FOK: {es:.4f} shares @ ${ep:.4f} = ${ea:.4f}  "
        f"buy={str(oid)[:20] if oid else '?'} | "
        f"sell={str(sid)[:20] if sid else 'нет'}"
    )

    if tracker:
        token_key = "yes_token_id" if direction == "up" else "no_token_id"
        token_id  = market_info.get(token_key, "")

        add_kwargs = dict(
            event_id      = eid,
            asset         = asset,
            direction     = direction,
            amount        = ea,
            price         = ep,
            size          = es,
            order_id      = str(oid),
            condition_id  = market_info.get("condition_id", ""),
            token_id      = token_id,
            sell_order_id = str(sid) if sid else "",
        )
        try:
            import inspect
            sig = inspect.signature(tracker.add_trade)
            filtered = {k: v for k, v in add_kwargs.items() if k in sig.parameters}
            tracker.add_trade(**filtered)
        except Exception as e:
            logger.error(f"❌ tracker.add_trade: {e}")

    return True


# ── Поиск маркета ─────────────────────────────────────────────────────────────

async def _find_market(asset: str, hint_event_id: str = None):
    """
    1. По hint из сигнала
    2. Ближайшие 15-минутные слоты: 0, +15, +30, -15, +45 мин
    """
    if hint_event_id and str(hint_event_id).isdigit():
        try:
            info = trader.get_market_info(hint_event_id, asset=asset)
            if info and info.get("accepting"):
                logger.info(f"✅ Маркет по hint: event={hint_event_id}")
                return hint_event_id, info
        except Exception as e:
            logger.debug(f"hint {hint_event_id}: {e}")

    now = datetime.now(timezone.utc)
    for delta in [0, 15, 30, -15, 45]:
        slot = now + timedelta(minutes=delta)
        slot = slot.replace(
            minute=(slot.minute // 15) * 15, second=0, microsecond=0
        )
        eid = str(int(slot.timestamp()))
        try:
            info = trader.get_market_info(eid, asset=asset)
            if info and info.get("accepting"):
                logger.info(
                    f"✅ Маркет найден: {slot.strftime('%H:%M UTC')} event={eid}"
                )
                return eid, info
        except Exception as e:
            logger.debug(f"Слот delta={delta}: {e}")

    return None, None