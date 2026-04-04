#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
trade_tracker.py — POLY-LOX v4.8 (NO SELL)

ИЗМЕНЕНИЯ v4.8:
  ✅ Убран автоматический SELL GTC @ 0.99
  ✅ Убраны константы SELL_DELAY_SEC, SELL_RETRY_COUNT, SELL_RETRY_DELAY
  ✅ Удалён метод _delayed_sell
  ✅ Убран запуск треда DelayedSell в add_trade
  ✅ set_fok_helper оставлен как заглушка для совместимости
  ✅ Уведомления обновлены — теперь сообщают о ручном клейме
  ✅ Статистика (_fmt_recent) убрана иконка sell
  ✅ Все остальные исправления v4.7 сохранены:
     - BUG: total_pnl — `or 0` для отрицательных чисел
     - BUG: PnL при проигрышах
"""

import logging
import json
import os
import threading
import asyncio
import requests
from datetime import datetime, timezone, timedelta
from typing import Optional
from web3 import Web3

logger = logging.getLogger(__name__)

TRADES_FILE = "trades.json"

RPC_FALLBACKS = [
    "https://polygon.llamarpc.com",
    "https://rpc.ankr.com/polygon",
    "https://polygon-rpc.com",
    "https://1rpc.io/matic",
]


def _parse_dt(s: str) -> datetime:
    if not s:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return datetime.min.replace(tzinfo=timezone.utc)


def _fmt_bal(usdc: float) -> str:
    return f"${usdc:.2f}" if usdc >= 0 else "RPC error"


class TradeTracker:

    def __init__(self, trader, bot_token: str, chat_id: str, tor_proxy: str = None):
        self.trader    = trader
        self.bot_token = bot_token
        self.chat_id   = str(chat_id).strip() if chat_id else ""

        self.session = requests.Session()
        if tor_proxy:
            try:
                import socks  # noqa
                self.session.proxies = {"https": tor_proxy, "http": tor_proxy}
            except ImportError:
                pass

        self.w3 = trader.w3
        if not self.w3.is_connected():
            for rpc in RPC_FALLBACKS:
                try:
                    w3 = Web3(Web3.HTTPProvider(rpc, request_kwargs={"timeout": 30}))
                    if w3.is_connected():
                        self.w3 = w3
                        break
                except Exception:
                    continue

        self.trades: list = self._load()
        logger.info(f"✅ TradeTracker: {len(self.trades)} сделок")

    def set_fok_helper(self, helper):
        """Заглушка для совместимости — SELL отключён."""
        pass

    # ── Файл ──────────────────────────────────────────────────────────────────

    def _load(self) -> list:
        try:
            if os.path.exists(TRADES_FILE):
                with open(TRADES_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, list) else []
        except Exception as e:
            logger.error(f"❌ Загрузка: {e}")
        return []

    def _save(self):
        try:
            with open(TRADES_FILE, "w", encoding="utf-8") as f:
                json.dump(self.trades, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"❌ Сохранение: {e}")

    # ── Добавить сделку ───────────────────────────────────────────────────────

    def add_trade(
        self,
        event_id: str,
        asset: str,
        direction: str,
        amount: float,
        price: float,
        size: float,
        order_id: str,
        condition_id: str,
        token_id: str,
        sell_order_id: str = "",  # оставлен для совместимости, не используется
        order_type: str = "fok",
    ) -> dict:
        for t in self.trades:
            if t["id"] == order_id:
                logger.warning(f"⚠️  Дубликат: {order_id[:20]}")
                return t

        now = datetime.now(timezone.utc).isoformat()
        trade = {
            "id":            order_id,
            "event_id":      event_id,
            "asset":         asset.upper(),
            "direction":     direction.upper(),
            "amount":        round(float(amount), 4),
            "price":         round(float(price), 4),
            "size":          round(float(size), 6),
            "condition_id":  condition_id,
            "token_id":      token_id,
            "sell_order_id": "",  # всегда пусто — SELL отключён
            "order_type":    order_type,
            "status":        "open",
            "pnl":           None,
            "opened_at":     now,
            "closed_at":     None,
        }
        self.trades.append(trade)
        self._save()

        usdc_after = self.trader.get_usdc_balance()
        arrow      = "▲" if direction.upper() == "UP" else "▼"
        bal_str    = _fmt_bal(usdc_after)

        logger.info(
            f"💾 Сделка [{order_type.upper()}]: {asset.upper()} {direction.upper()} "
            f"{size:.4f}sh x ${price:.4f} = ${amount:.4f}"
        )

        self.notify(
            f"📥 *Сделка открыта*\n\n"
            f"📊 `{asset.upper()}` {arrow}\n"
            f"💵 Потрачено: `${amount:.2f}`\n"
            f"📐 Shares: `{size:.4f}` по цене `${price:.4f}`\n"
            f"🏦 Баланс: `{bal_str}`\n"
            f"⚠️ Клейм вручную на polymarket.com"
        )

        return trade

    # ── Мониторинг открытых сделок ────────────────────────────────────────────

    async def check_open_trades(self):
        open_trades = [t for t in self.trades if t["status"] == "open"]
        if not open_trades:
            return
        logger.info(f"🔍 Проверяю {len(open_trades)} открытых сделок…")
        for trade in open_trades:
            try:
                await self._update(trade)
            except Exception as e:
                logger.error(f"❌ Обновление {trade.get('id','?')[:20]}: {e}")

    async def _update(self, trade: dict):
        asset    = trade["asset"].lower()
        event_id = trade["event_id"]
        slug     = f"{asset}-updown-15m-{event_id}"

        try:
            r = self.session.get(
                f"https://gamma-api.polymarket.com/events?slug={slug}",
                timeout=15,
            )
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            logger.debug(f"Gamma ({slug}): {e}")
            return

        if not data or not isinstance(data, list) or not data[0].get("markets"):
            return

        market = data[0]["markets"][0]
        if not market.get("closed", False):
            return

        try:
            raw    = market.get("outcomePrices", '["0.5","0.5"]')
            prices = json.loads(raw) if isinstance(raw, str) else raw
            up_p   = float(prices[0]) if len(prices) > 0 else 0.5
            dn_p   = float(prices[1]) if len(prices) > 1 else 0.5
        except Exception:
            return

        if not (up_p >= 0.95 or dn_p >= 0.95):
            return

        direction = trade["direction"]
        won       = (up_p >= 0.95) if direction == "UP" else (dn_p >= 0.95)
        size      = float(trade.get("size", 0))
        price     = float(trade.get("price", 0))
        amount    = float(trade.get("amount", 0))
        now_iso   = datetime.now(timezone.utc).isoformat()
        arrow     = "▲" if direction == "UP" else "▼"

        if won:
            pnl = round(max(0.0, size * (1.0 - price)), 4)
            trade["status"]    = "won"
            trade["pnl"]       = pnl
            trade["closed_at"] = now_iso
            self._save()

            usdc_after = self.trader.get_usdc_balance()
            bal_str    = _fmt_bal(usdc_after)
            logger.info(f"🏆 WON: {trade['asset']} {direction} +${pnl:.4f}")

            self.notify(
                f"🏆 *ВЫИГРЫШ!*\n\n"
                f"📊 `{trade['asset']}` {arrow}\n"
                f"💵 Потрачено: `${amount:.2f}`\n"
                f"💰 Прибыль: `+${pnl:.2f}`\n"
                f"🏦 Баланс: `{bal_str}`\n\n"
                f"⚠️ Заклеймить вручную на polymarket.com"
            )
        else:
            pnl = -round(float(amount), 4)
            trade["status"]    = "lost"
            trade["pnl"]       = pnl
            trade["closed_at"] = now_iso
            self._save()

            usdc_after = self.trader.get_usdc_balance()
            bal_str    = _fmt_bal(usdc_after)
            logger.info(f"❌ LOST: {trade['asset']} {direction} ${pnl:.4f}")
            self.notify(
                f"❌ *Проигрыш*\n\n"
                f"📊 `{trade['asset']}` {arrow}\n"
                f"💵 Потрачено: `${amount:.2f}`\n"
                f"📉 PnL: `-${amount:.2f}`\n"
                f"🏦 Баланс: `{bal_str}`"
            )

    # ── Статистика ────────────────────────────────────────────────────────────

    def get_stats(self, hours: int = None) -> dict:
        trades = self.trades
        if hours is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
            trades = [t for t in trades if _parse_dt(t.get("opened_at", "")) >= cutoff]

        open_t   = [t for t in trades if t["status"] == "open"]
        closed   = [t for t in trades if t["status"] in ("won", "lost")]
        wins     = [t for t in closed if t["status"] == "won"]
        losses   = [t for t in closed if t["status"] == "lost"]

        total_pnl = round(
            sum(float(t["pnl"]) for t in closed if t.get("pnl") is not None),
            4
        )
        total_invested = round(sum(float(t.get("amount", 0)) for t in closed), 4)
        open_amount    = round(sum(float(t.get("amount", 0)) for t in open_t), 4)
        win_rate       = len(wins) / len(closed) * 100 if closed else 0.0
        roi_pct        = total_pnl / total_invested * 100 if total_invested > 0 else 0.0

        return {
            "total":          len(trades),
            "open":           len(open_t),
            "closed":         len(closed),
            "wins":           len(wins),
            "losses":         len(losses),
            "win_rate":       round(win_rate, 1),
            "total_pnl":      total_pnl,
            "total_invested": total_invested,
            "roi_pct":        round(roi_pct, 1),
            "open_amount":    open_amount,
        }

    def format_stats(self) -> str:
        """
        Возвращает строку в формате Markdown v1.
        ВАЖНО: parse_mode="Markdown" (v1) — не v2!
        """
        s_all = self.get_stats()
        s_24  = self.get_stats(hours=24)
        s_12  = self.get_stats(hours=12)
        s_6   = self.get_stats(hours=6)
        usdc  = self.trader.get_usdc_balance()
        bal_str = _fmt_bal(usdc)

        def pnl_s(s):
            p = s["total_pnl"]
            if p > 0:  return f"📈 `+${p:.2f}`"
            if p < 0:  return f"📉 `-${abs(p):.2f}`"
            return "`$0.00`"

        def wr_s(s):
            if not s["closed"]: return "нет данных"
            wr = s["win_rate"]
            em = "🟢" if wr >= 60 else ("🟡" if wr >= 40 else "🔴")
            return f"{em} {wr:.0f}% — {s['wins']}W / {s['losses']}L"

        def roi_s(s):
            r = s["roi_pct"]
            return f"+{r:.1f}%" if r > 0 else (f"{r:.1f}%" if r < 0 else "0%")

        lines = [
            "📊 *СТАТИСТИКА POLY-LOX*\n",
            f"💰 *Баланс:* `{bal_str}`",
        ]
        if s_all["open_amount"] > 0:
            lines.append(
                f"🟡 *В игре:* `${s_all['open_amount']:.2f}` — {s_all['open']} сделок"
            )

        lines += [
            "",
            "*Всё время:*",
            f"  Сделок: `{s_all['total']}` — 🟡{s_all['open']} / ✅{s_all['wins']} / ❌{s_all['losses']}",
            f"  WR: {wr_s(s_all)}",
            f"  PnL: {pnl_s(s_all)}  Вложено: `${s_all['total_invested']:.2f}`  ROI: `{roi_s(s_all)}`",
        ]

        for label, s in [("24ч", s_24), ("12ч", s_12), ("6ч", s_6)]:
            if s["total"] > 0:
                lines.append(
                    f"\n*{label}:* `{s['total']}` сделок — {wr_s(s)} — {pnl_s(s)}"
                )

        lines += ["", "*Последние 5:*", self._fmt_recent(5)]
        return "\n".join(lines)

    def _fmt_recent(self, n: int = 5) -> str:
        recent = self.trades[-n:][::-1]
        if not recent:
            return "_Нет сделок_"
        lines = []
        for t in recent:
            s      = t["status"]
            arrow  = "▲" if t["direction"] == "UP" else "▼"
            amount = float(t.get("amount", 0))
            price  = float(t.get("price", 0))
            asset  = t["asset"]

            if s == "open":
                st = f"🟡 OPEN  `{asset}` {arrow}  @ `${price:.4f}`"
            elif s == "won":
                pnl = float(t.get("pnl") or 0)
                st  = f"✅ `+${pnl:.2f}`  `{asset}` {arrow}  @ `${price:.4f}`"
            else:
                pnl = float(t["pnl"]) if t.get("pnl") is not None else -amount
                st  = f"❌ `${pnl:.2f}`  `{asset}` {arrow}  @ `${price:.4f}`"
            lines.append(st)
        return "\n".join(lines)

    # ── Уведомления ───────────────────────────────────────────────────────────

    def notify(self, text: str):
        """
        Отправляет сообщение в Telegram с parse_mode=Markdown (v1).
        """
        if not self.chat_id or not self.bot_token:
            return
        threading.Thread(target=self._send, args=(text,), daemon=True).start()

    def _send(self, text: str):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
                json={
                    "chat_id":    self.chat_id,
                    "text":       text,
                    "parse_mode": "Markdown",
                },
                timeout=10,
            )
            if r.status_code != 200:
                logger.warning(f"⚠️  Telegram {r.status_code}: {r.text[:200]}")
        except Exception as e:
            logger.error(f"❌ notify: {e}")


# ── Фоновый мониторинг ────────────────────────────────────────────────────────

async def monitor_trades(tracker: TradeTracker, interval: int = 60):
    logger.info(f"🔍 Мониторинг сделок (каждые {interval}с)")
    while True:
        await asyncio.sleep(interval)
        try:
            await tracker.check_open_trades()
        except Exception as e:
            logger.error(f"❌ monitor: {e}", exc_info=True)