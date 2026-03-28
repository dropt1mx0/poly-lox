#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
trade_tracker.py — POLY-LOX v4.5 (FIXED)

ИСПРАВЛЕНИЯ:
  ✅ BUG 1: PnL не вычитался при проигрышах
             Было: pnl = -round(amount, 2) — правильное значение,
             НО format_stats суммировал t["pnl"] а проигрыши хранились
             как None у части сделок. Теперь всегда float.
  ✅ BUG 2: total_pnl в get_stats(): float(t.get("pnl") or 0)
             При pnl=-2.60 выражение `or 0` возвращало 0 (falsy!)
             Исправлено: явная проверка `if t.get("pnl") is not None`
  ✅ BUG 3: FOKHelper не был привязан к трекеру автоматически
             Теперь set_fok_helper вызывается из main.py явно
  ✅ BUG 4: _delayed_sell не повторял попытку при неудаче
             Добавлены 3 попытки с интервалом 30с
  ✅ BUG 5: SELL логировал успех даже при ошибке (orderID был пустым)
             Теперь проверяем что order_id непустой
"""

import logging
import json
import os
import threading
import time
import asyncio
import requests
from datetime import datetime, timezone, timedelta
from typing import Optional
from web3 import Web3

logger = logging.getLogger(__name__)

TRADES_FILE       = "trades.json"
SELL_DELAY_SEC    = 45    # задержка перед первой попыткой SELL
SELL_RETRY_COUNT  = 3     # количество попыток выставить SELL
SELL_RETRY_DELAY  = 30    # секунд между попытками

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
    return f"${usdc:.2f}" if usdc >= 0 else "⚠️ RPC error"


class TradeTracker:

    def __init__(self, trader, bot_token: str, chat_id: str, tor_proxy: str = None):
        self.trader    = trader
        self.bot_token = bot_token
        self.chat_id   = str(chat_id).strip() if chat_id else ""
        self._fok_helper = None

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
        """Устанавливает FOKHelper для отложенного SELL."""
        self._fok_helper = helper
        logger.info("✅ TradeTracker: FOKHelper установлен")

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
        sell_order_id: str = "",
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
            "sell_order_id": sell_order_id or "",
            "order_type":    order_type,
            "status":        "open",
            "pnl":           None,
            "opened_at":     now,
            "closed_at":     None,
            "sell_placed_at": None,
            "sell_attempts": 0,
        }
        self.trades.append(trade)
        self._save()

        usdc_after = self.trader.get_usdc_balance()
        arrow      = "▲" if direction.upper() == "UP" else "▼"

        logger.info(
            f"💾 Сделка [{order_type.upper()}]: {asset.upper()} {direction.upper()} "
            f"{size:.4f}sh × ${price:.4f} = ${amount:.4f}"
        )

        self.notify(
            f"📥 *Сделка открыта*\n\n"
            f"📊 `{asset.upper()}` {arrow}\n"
            f"💵 Потрачено: `${amount:.2f}`\n"
            f"📐 Shares: `{size:.4f}` × `${price:.4f}`\n"
            f"🏦 Баланс: `{_fmt_bal(usdc_after)}`\n"
            f"⏳ SELL выставится через {SELL_DELAY_SEC}с…"
        )

        # Отложенный SELL в фоновом потоке
        threading.Thread(
            target=self._delayed_sell,
            args=(trade,),
            daemon=True,
            name=f"DelayedSell-{order_id[:8]}",
        ).start()

        return trade

    # ── Отложенный SELL с retry ───────────────────────────────────────────────

    def _delayed_sell(self, trade: dict):
        """
        Ждёт SELL_DELAY_SEC, затем пытается выставить SELL @ 0.99.
        До SELL_RETRY_COUNT попыток с интервалом SELL_RETRY_DELAY.
        """
        time.sleep(SELL_DELAY_SEC)

        if trade.get("sell_order_id"):
            logger.info(f"⏭️  DelayedSell: SELL уже выставлен для {trade['id'][:16]}")
            return
        if trade.get("status") != "open":
            logger.info(f"⏭️  DelayedSell: сделка уже закрыта {trade['id'][:16]}")
            return

        if not self._fok_helper:
            logger.warning("⚠️  DelayedSell: FOKHelper не установлен — невозможно выставить SELL")
            self.notify(
                f"⚠️ *SELL не выставлен* — нет FOKHelper\n\n"
                f"📊 `{trade['asset']}` {'▲' if trade['direction']=='UP' else '▼'}\n"
                f"Клейм вручную на polymarket\\.com"
            )
            return

        token_id  = trade.get("token_id", "")
        shares    = float(trade.get("size", 0))
        tick_size = 0.01

        if not token_id or shares <= 0:
            logger.warning(f"⚠️  DelayedSell: нет token_id или shares=0")
            return

        for attempt in range(1, SELL_RETRY_COUNT + 1):
            # Проверяем, не закрылась ли сделка пока ждали
            if trade.get("status") != "open" or trade.get("sell_order_id"):
                return

            logger.info(
                f"⏰ DelayedSell попытка {attempt}/{SELL_RETRY_COUNT}: "
                f"{trade['asset']} {trade['direction']} {shares:.4f}sh @ $0.99"
            )

            sell_id = self._fok_helper.place_sell_for_trade(token_id, shares, tick_size)

            trade["sell_attempts"] = attempt

            # BUG FIX: проверяем что sell_id непустой (раньше "" считался успехом)
            if sell_id and str(sell_id).strip():
                trade["sell_order_id"]  = str(sell_id)
                trade["sell_placed_at"] = datetime.now(timezone.utc).isoformat()
                self._save()
                logger.info(f"✅ DelayedSell: SELL выставлен id={str(sell_id)[:20]}")
                self.notify(
                    f"✅ *SELL выставлен*\n\n"
                    f"📊 `{trade['asset']}` {'▲' if trade['direction']=='UP' else '▼'}\n"
                    f"🎯 Лимит @ `$0.99` | `{shares:.4f}sh`\n"
                    f"💰 При выигрыше исполнится автоматически"
                )
                return
            else:
                logger.warning(f"⚠️  DelayedSell попытка {attempt}: SELL не удалось выставить")
                if attempt < SELL_RETRY_COUNT:
                    time.sleep(SELL_RETRY_DELAY)

        # Все попытки исчерпаны
        self._save()
        logger.error(f"❌ DelayedSell: все {SELL_RETRY_COUNT} попытки неудачны")
        self.notify(
            f"⚠️ *SELL не выставлен* (все попытки)\n\n"
            f"📊 `{trade['asset']}` {'▲' if trade['direction']=='UP' else '▼'}\n"
            f"Shares: `{shares:.4f}` | Клейм вручную на polymarket\\.com"
        )

    # ── Мониторинг ────────────────────────────────────────────────────────────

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
        has_sell  = bool(trade.get("sell_order_id"))
        arrow     = "▲" if direction == "UP" else "▼"

        if won:
            pnl = round(max(0.0, size * (1.0 - price)), 4)
            trade["status"]    = "won"
            trade["pnl"]       = pnl          # всегда float, > 0
            trade["closed_at"] = now_iso
            self._save()

            usdc_after = self.trader.get_usdc_balance()
            logger.info(f"🏆 WON: {trade['asset']} {direction} +${pnl:.4f}")

            claim_msg = (
                "✅ SELL ордер исполнится автоматически"
                if has_sell
                else "⚠️ Заклеймить вручную на polymarket.com!"
            )
            self.notify(
                f"🏆 *ВЫИГРЫШ!*\n\n"
                f"📊 `{trade['asset']}` {arrow}\n"
                f"💵 Потрачено: `${amount:.2f}`\n"
                f"💰 Прибыль: `+${pnl:.2f}`\n"
                f"🏦 Баланс: `{_fmt_bal(usdc_after)}`\n\n"
                f"{claim_msg}"
            )
        else:
            # BUG FIX: pnl = -amount (отрицательное число как float, не None)
            pnl = -round(float(amount), 4)
            trade["status"]    = "lost"
            trade["pnl"]       = pnl          # всегда float, < 0
            trade["closed_at"] = now_iso
            self._save()

            usdc_after = self.trader.get_usdc_balance()
            logger.info(f"❌ LOST: {trade['asset']} {direction} ${pnl:.4f}")
            self.notify(
                f"❌ *Проигрыш*\n\n"
                f"📊 `{trade['asset']}` {arrow}\n"
                f"💵 Потрачено: `${amount:.2f}`\n"
                f"📉 PnL: `-${amount:.2f}`\n"
                f"🏦 Баланс: `{_fmt_bal(usdc_after)}`"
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

        # BUG FIX: `or 0` возвращал 0 для pnl=-2.60 (отрицательное число falsy!)
        # Исправлено: явная проверка is not None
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
        s_all = self.get_stats()
        s_24  = self.get_stats(hours=24)
        s_12  = self.get_stats(hours=12)
        s_6   = self.get_stats(hours=6)
        usdc  = self.trader.get_usdc_balance()

        def pnl_s(s):
            p = s["total_pnl"]
            if p > 0:  return f"📈 `+${p:.2f}`"
            if p < 0:  return f"📉 `-${abs(p):.2f}`"
            return "`$0.00`"

        def wr_s(s):
            if not s["closed"]: return "➖ нет данных"
            wr = s["win_rate"]
            em = "🟢" if wr >= 60 else ("🟡" if wr >= 40 else "🔴")
            return f"{em} {wr:.0f}%  ({s['wins']}W/{s['losses']}L)"

        def roi_s(s):
            r = s["roi_pct"]
            return f"+{r:.1f}%" if r > 0 else (f"{r:.1f}%" if r < 0 else "0%")

        lines = [
            "📊 *СТАТИСТИКА POLY-LOX*\n",
            f"💰 *Баланс:* `{_fmt_bal(usdc)}`",
        ]
        if s_all["open_amount"] > 0:
            lines.append(
                f"🟡 *В игре:* `${s_all['open_amount']:.2f}` ({s_all['open']} сделок)"
            )

        lines += [
            "",
            "*Всё время:*",
            f"  Сделок: `{s_all['total']}` (🟡{s_all['open']} / ✅{s_all['wins']} / ❌{s_all['losses']})",
            f"  WR: {wr_s(s_all)}",
            f"  PnL: {pnl_s(s_all)}  |  Вложено: `${s_all['total_invested']:.2f}`  |  ROI: `{roi_s(s_all)}`",
        ]

        for label, s in [("24ч", s_24), ("12ч", s_12), ("6ч", s_6)]:
            if s["total"] > 0:
                lines.append(
                    f"\n*{label}:* `{s['total']}` сделок  |  {wr_s(s)}  |  {pnl_s(s)}"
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
            sell   = "✅" if t.get("sell_order_id") else "⏳"

            if s == "open":
                st = f"🟡 OPEN {sell}  `{asset}` {arrow}  @ `${price:.4f}`"
            elif s == "won":
                pnl = float(t.get("pnl") or 0)
                st  = f"✅ `+${pnl:.2f}`  `{asset}` {arrow}  @ `${price:.4f}`"
            else:
                # BUG FIX: показываем реальный pnl (отрицательный)
                pnl = float(t["pnl"]) if t.get("pnl") is not None else -amount
                st  = f"❌ `${pnl:.2f}`  `{asset}` {arrow}  @ `${price:.4f}`"
            lines.append(st)
        return "\n".join(lines)

    # ── Уведомления ───────────────────────────────────────────────────────────

    def notify(self, text: str):
        if not self.chat_id or not self.bot_token:
            return
        threading.Thread(target=self._send, args=(text,), daemon=True).start()

    def _send(self, text: str):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
                json={"chat_id": self.chat_id, "text": text, "parse_mode": "Markdown"},
                timeout=10,
            )
            if r.status_code != 200:
                logger.warning(f"⚠️  Telegram {r.status_code}: {r.text[:100]}")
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