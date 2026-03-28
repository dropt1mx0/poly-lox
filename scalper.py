#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
scalper.py — POLY-LOX

Стратегия:
  1. Каждые 30 сек сканируем BTC/ETH/SOL/XRP маркеты
  2. Если токен < ENTRY_PRICE_MAX — покупаем FOK ордером
  3. Клейм — ВРУЧНУЮ на polymarket.com при выигрыше
  4. Результат определяется по закрытию маркета через Gamma API

ИЗМЕНЕНИЯ:
  ✅ Убран SELL GTC — не выставляем ордер на продажу
  ✅ Убрана вся логика sell_order_id из open_scalps
  ✅ _pending_keys — защита от гонки при двойном входе
  ✅ status="delayed" считается успехом (ордер принят)
  ✅ get_stats() — корректный подсчёт (open ≠ tp_hit/won/lost)
  ✅ PnL при выигрыше = size × (1.0 − entry_price)
"""

import logging
import asyncio
import json
from datetime import datetime, timezone, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

ENTRY_PRICE_MAX  = 0.20
TAKE_PROFIT_MULT = 1.40   # оставлен для совместимости, не используется для SELL
SCAN_INTERVAL    = 30
ASSETS           = ["btc", "eth", "sol", "xrp"]
MAX_OPEN_SCALPS  = 3
MIN_MINUTES_LEFT = 3

open_scalps: dict  = {}
_pending_keys: set = set()
scalper_running    = False
trader_ref         = None
stake_amount       = 2.5
_notify_fn         = None


def set_trader(t):
    global trader_ref
    trader_ref = t


def set_stake(amount: float):
    global stake_amount
    stake_amount = float(amount)


def set_notify(fn):
    global _notify_fn
    _notify_fn = fn


def is_running() -> bool:
    return scalper_running


def get_stats() -> dict:
    return {
        "open":  sum(1 for s in open_scalps.values() if s.get("status") == "open"),
        "won":   sum(1 for s in open_scalps.values() if s.get("status") == "won"),
        "lost":  sum(1 for s in open_scalps.values() if s.get("status") == "lost"),
        "total": len(open_scalps),
    }


def get_open_scalps() -> dict:
    return {k: v for k, v in open_scalps.items() if v.get("status") == "open"}


def _notify(text: str):
    if _notify_fn:
        try:
            _notify_fn(text)
        except Exception:
            pass


# ── Helpers ───────────────────────────────────────────────────────────────────

def _gamma_get(path: str) -> Optional[dict]:
    if not trader_ref:
        return None
    try:
        r = trader_ref.session.get(
            f"https://gamma-api.polymarket.com{path}", timeout=15
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        logger.debug(f"Gamma {path}: {e}")
        return None


def _current_slots() -> list:
    now = datetime.now(timezone.utc)
    slots = []
    for delta in [0, 15]:
        slot = now + timedelta(minutes=delta)
        slot = slot.replace(minute=(slot.minute // 15) * 15, second=0, microsecond=0)
        slots.append(str(int(slot.timestamp())))
    return slots


def _minutes_to_close(end_date: str) -> float:
    try:
        if not end_date:
            return 999
        close_dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
        if close_dt.tzinfo is None:
            close_dt = close_dt.replace(tzinfo=timezone.utc)
        return (close_dt - datetime.now(timezone.utc)).total_seconds() / 60
    except Exception:
        return 999


def _get_market(asset: str, event_id: str) -> Optional[dict]:
    data = _gamma_get(f"/events?slug={asset}-updown-15m-{event_id}")
    if not data or not isinstance(data, list) or not data[0].get("markets"):
        return None

    market = data[0]["markets"][0]
    if market.get("closed") or not market.get("acceptingOrders"):
        return None

    try:
        prices_raw = market.get("outcomePrices", '["0.5","0.5"]')
        prices     = json.loads(prices_raw) if isinstance(prices_raw, str) else prices_raw
        clob_ids   = market.get("clobTokenIds", "[]")
        token_ids  = json.loads(clob_ids) if isinstance(clob_ids, str) else clob_ids
        tick_size  = float(market.get("orderPriceMinTickSize") or 0.01)
        end_date   = market.get("endDateIso", "")

        return {
            "up_price":     float(prices[0]),
            "down_price":   float(prices[1]),
            "up_token":     str(token_ids[0]),
            "down_token":   str(token_ids[1]),
            "tick_size":    tick_size,
            "condition_id": market.get("conditionId", ""),
            "end_date":     end_date,
            "minutes_left": _minutes_to_close(end_date),
        }
    except Exception as e:
        logger.debug(f"_get_market parse: {e}")
        return None


# ── Открытие сделки ───────────────────────────────────────────────────────────

async def _open_scalp(
    key: str,
    asset: str,
    event_id: str,
    direction: str,
    token_id: str,
    entry_price: float,
    tick_size: float,
    condition_id: str,
) -> bool:
    from py_clob_client.clob_types import OrderType
    from py_clob_client.order_builder.constants import BUY
    from fok_helper import FOKHelper

    entry_price   = float(entry_price)
    min_cost      = 5.0 * entry_price                         # минимум 5 shares
    actual_amount = max(stake_amount, min_cost)

    # Проверка баланса
    usdc = trader_ref.get_usdc_balance()
    if usdc >= 0 and usdc < actual_amount:
        logger.warning(f"⚠️  Скальп: мало USDC ${usdc:.2f} < ${actual_amount:.2f}")
        return False

    trader_ref._ensure_tor()
    clob = trader_ref._get_clob_client()
    if not clob:
        return False

    # BUY FOK
    helper = FOKHelper(trader_ref)
    signed = helper._create_market_order_no_network(
        clob      = clob,
        token_id  = token_id,
        amount    = round(actual_amount, 2),
        price     = entry_price,
        tick_size = float(tick_size),
        side      = BUY,
    )

    if signed is None:
        logger.error("❌ Скальп: не удалось подписать BUY ордер")
        return False

    try:
        buy_resp = clob.post_order(signed, OrderType.FOK)
    except Exception as e:
        logger.error(f"❌ Скальп BUY post_order: {e}")
        return False

    if not isinstance(buy_resp, dict) or not buy_resp.get("success"):
        err = buy_resp.get("errorMsg", "") if isinstance(buy_resp, dict) else str(buy_resp)
        logger.error(f"❌ Скальп BUY отклонён: {err}")
        return False

    buy_order_id = buy_resp.get("orderID", "")
    status       = buy_resp.get("status", "")

    if status == "unmatched":
        logger.warning("⚠️  BUY unmatched — нет ликвидности")
        return False

    size = round(actual_amount / entry_price, 2)

    logger.info(
        f"✅ Скальп BUY: {asset.upper()} {direction} "
        f"${actual_amount:.2f} → {size:.2f}sh  status={status}"
    )

    # Сохраняем
    open_scalps[key] = {
        "asset":        asset,
        "event_id":     event_id,
        "direction":    direction,
        "token_id":     token_id,
        "condition_id": condition_id,
        "entry_price":  entry_price,
        "size":         size,
        "cost":         actual_amount,
        "buy_order_id": buy_order_id,
        "opened_at":    datetime.now(timezone.utc).isoformat(),
        "status":       "open",
        "pnl":          None,
    }

    _notify(
        f"🎯 *Скальп открыт*\n\n"
        f"📊 `{asset.upper()}` {direction}\n"
        f"📥 Вход: `${entry_price:.4f}`\n"
        f"🔢 Shares: `{size:.2f}`  |  Ставка: `${actual_amount:.2f}`\n"
        f"⚠️  Клейм — вручную на polymarket.com"
    )
    return True


# ── Сканирование ──────────────────────────────────────────────────────────────

async def _scan():
    if not trader_ref:
        return
    if len(get_open_scalps()) >= MAX_OPEN_SCALPS:
        return

    usdc = trader_ref.get_usdc_balance()
    if usdc >= 0 and usdc < stake_amount:
        return

    for asset in ASSETS:
        for event_id in _current_slots():
            key = f"{asset}_{event_id}"

            if key in open_scalps or key in _pending_keys:
                continue

            market = _get_market(asset, event_id)
            if not market or market["minutes_left"] < MIN_MINUTES_LEFT:
                continue

            up_p   = float(market["up_price"])
            down_p = float(market["down_price"])

            if up_p < ENTRY_PRICE_MAX:
                direction, entry_price, token_id = "UP", up_p, market["up_token"]
            elif down_p < ENTRY_PRICE_MAX:
                direction, entry_price, token_id = "DOWN", down_p, market["down_token"]
            else:
                continue

            logger.info(
                f"🔍 Скальп: {asset.upper()} {direction} "
                f"${entry_price:.4f}  ({market['minutes_left']:.1f} мин)"
            )

            _pending_keys.add(key)
            try:
                opened = await _open_scalp(
                    key=key, asset=asset, event_id=event_id,
                    direction=direction, token_id=token_id,
                    entry_price=entry_price, tick_size=market["tick_size"],
                    condition_id=market["condition_id"],
                )
            finally:
                _pending_keys.discard(key)

            if opened:
                return  # одна сделка за скан


# ── Мониторинг ────────────────────────────────────────────────────────────────

async def _monitor():
    if not open_scalps or not trader_ref:
        return

    to_remove = []

    for key, scalp in list(open_scalps.items()):
        if scalp["status"] != "open":
            to_remove.append(key)
            continue

        asset    = scalp["asset"]
        event_id = scalp["event_id"]

        try:
            data = _gamma_get(f"/events?slug={asset}-updown-15m-{event_id}")
            if not data or not isinstance(data, list) or not data[0].get("markets"):
                continue

            market = data[0]["markets"][0]
            if not market.get("closed", False):
                continue

            # Результат маркета
            try:
                prices_raw = market.get("outcomePrices", '["0.5","0.5"]')
                prices     = json.loads(prices_raw) if isinstance(prices_raw, str) else prices_raw
                up_p  = float(prices[0])
                dn_p  = float(prices[1])
            except Exception as e:
                logger.debug(f"outcomePrices parse: {e}")
                continue

            if not (up_p >= 0.95 or dn_p >= 0.95):
                logger.debug(f"{key}: исход не определён UP={up_p:.3f} DOWN={dn_p:.3f}")
                continue

            direction = scalp["direction"]
            won       = (up_p >= 0.95) if direction == "UP" else (dn_p >= 0.95)

            if won:
                # PnL = size × (1.0 − entry_price)
                pnl = round(scalp["size"] * (1.0 - scalp["entry_price"]), 4)
                logger.info(f"🏆 Скальп WON: {asset.upper()} {direction} +${pnl:.2f}")
                scalp["status"] = "won"
                scalp["pnl"]    = pnl
                _notify(
                    f"🏆 *Скальп — ВЫИГРЫШ!*\n\n"
                    f"📊 `{asset.upper()}` {direction}\n"
                    f"📥 Вход `${scalp['entry_price']:.4f}`\n"
                    f"💰 PnL: `+${pnl:.2f}`\n"
                    f"⚠️  Клейм — вручную на polymarket.com!"
                )
            else:
                pnl = -round(scalp["cost"], 4)
                logger.info(f"❌ Скальп LOST: {asset.upper()} {direction} ${pnl:.2f}")
                scalp["status"] = "lost"
                scalp["pnl"]    = pnl
                _notify(
                    f"❌ *Скальп — проигрыш*\n\n"
                    f"📊 `{asset.upper()}` {direction}\n"
                    f"💵 Ставка: `-${scalp['cost']:.2f}`"
                )

            to_remove.append(key)

        except Exception as e:
            logger.error(f"❌ monitor scalp {key}: {e}", exc_info=True)

    for key in to_remove:
        open_scalps.pop(key, None)


# ── Главный цикл ──────────────────────────────────────────────────────────────

async def run_scalper(
    trader,
    stake: float = 2.5,
    notify_fn=None,
    interval: int = SCAN_INTERVAL,
):
    global trader_ref, stake_amount, scalper_running, _notify_fn
    trader_ref      = trader
    stake_amount    = float(stake)
    scalper_running = True
    _notify_fn      = notify_fn

    logger.info(
        f"🎯 Скальпер | entry < ${ENTRY_PRICE_MAX}  |  "
        f"stake=${stake_amount:.2f}  |  интервал={interval}с"
    )

    while scalper_running:
        try:
            await _scan()
            await _monitor()
        except Exception as e:
            logger.error(f"❌ scalper loop: {e}", exc_info=True)
        await asyncio.sleep(interval)

    logger.info("⏹️  Скальпер завершён")