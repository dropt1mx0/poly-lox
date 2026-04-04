#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
admin_trading_patch.py — POLY-LOX Admin Trading Access

ИСПРАВЛЕНИЯ:
  ✅ BUG CRITICAL: символы '(' и ')' в MarkdownV2 НЕ экранировались через esc()
                   Строки вида f'({s["open"]} сд)' → '\\({s["open"]} сд\\)'
                   В MarkdownV2 скобки ОБЯЗАТЕЛЬНО нужно экранировать.
  ✅ BUG: _render_overview вызывал cfg.trader.get_usdc_balance() без проверки is_ready
"""

import logging
import re
import asyncio
from datetime import datetime

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from telegram.error import BadRequest

logger = logging.getLogger(__name__)

ADMIN_TRADE_CALLBACKS = "mu_admin_trade_"

_user_manager = None
_admin_id: int = 0


def init(user_manager, admin_id: int):
    global _user_manager, _admin_id
    _user_manager = user_manager
    _admin_id = int(admin_id) if admin_id else 0


def esc(text: str) -> str:
    """Экранирует все спецсимволы MarkdownV2 включая скобки."""
    return re.sub(r'([_*\[\]()~`>#+\-=|{}.!\\<>])', r'\\\1', str(text))


def _is_admin(update: Update) -> bool:
    uid = update.effective_user.id if update.effective_user else None
    return bool(_admin_id) and uid == _admin_id


async def _safe_answer(query, text: str = "", show_alert: bool = False):
    try:
        await query.answer(text, show_alert=show_alert)
    except Exception:
        pass


async def _safe_edit(query, text: str, parse_mode: str = "MarkdownV2", reply_markup=None):
    try:
        await query.edit_message_text(
            text, parse_mode=parse_mode, reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except BadRequest as e:
        if "Message is not modified" not in str(e):
            raise


# ── Клавиатуры ────────────────────────────────────────────────────────────────

def _admin_overview_kb() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("🛑 СТОП ВСЕМ",  callback_data="mu_admin_trade_stop_all"),
            InlineKeyboardButton("▶️ СТАРТ ВСЕМ", callback_data="mu_admin_trade_start_all"),
        ],
        [InlineKeyboardButton("🔄 Обновить", callback_data="mu_admin_trade_refresh")],
    ]
    return InlineKeyboardMarkup(rows)


def _admin_user_kb(slot: int, tg_id: int, trading: bool) -> InlineKeyboardMarkup:
    toggle_label = "🛑 СТОП" if trading else "▶️ СТАРТ"
    toggle_cb    = f"mu_admin_trade_stop_{tg_id}" if trading else f"mu_admin_trade_start_{tg_id}"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(toggle_label,       callback_data=toggle_cb),
            InlineKeyboardButton("💰 Баланс",        callback_data=f"mu_admin_trade_bal_{tg_id}"),
        ],
        [
            InlineKeyboardButton("📊 PnL",           callback_data=f"mu_admin_trade_pnl_{tg_id}"),
            InlineKeyboardButton("🔄 Обновить слот", callback_data=f"mu_admin_trade_slot_{tg_id}"),
        ],
        [InlineKeyboardButton("⬅️ Обзор",            callback_data="mu_admin_trade_refresh")],
    ])


# ── Рендеры ───────────────────────────────────────────────────────────────────

def _render_overview() -> str:
    if not _user_manager:
        return "❌ UserManager не инициализирован"

    all_u  = _user_manager.all_users()
    now_s  = esc(datetime.utcnow().strftime("%H:%M:%S UTC"))
    lines  = ["👑 *ADMIN: ТОРГОВЛЯ ВСЕХ АККАУНТОВ*\n"]

    for tg_id, cfg in all_u.items():
        ready_s = "✅" if cfg.is_ready else "❌"
        trade_s = "▶️" if cfg.trading_enabled else "🛑"

        usdc_s = "—"
        # ИСПРАВЛЕНИЕ: проверяем is_ready перед вызовом get_usdc_balance
        if cfg.is_ready:
            try:
                usdc = cfg.trader.get_usdc_balance()
                usdc_s = f"${usdc:.2f}" if usdc >= 0 else "err"
            except Exception:
                usdc_s = "err"

        pnl_s  = ""
        open_s = ""
        if cfg.tracker:
            s = cfg.tracker.get_stats()
            if s.get("closed", 0) > 0:
                p    = s["total_pnl"]
                sign = "\\+" if p >= 0 else ""
                pnl_s = f" PnL:{sign}${p:.2f}"
            if s.get("open", 0) > 0:
                # ИСПРАВЛЕНИЕ: скобки экранированы через esc() или вручную
                open_s = f" 🟡{s['open']}сд"

        lines.append(
            f"{ready_s}{trade_s} *Слот {cfg.slot}* "
            f"tg:`{tg_id}`\n"
            f"  USDC:`{esc(usdc_s)}`  "
            f"Ставка:`{esc(f'${cfg.stake:.2f}')}`  "
            f"Лимит:`{esc(f'${cfg.max_fok_price:.2f}')}`"
            f"{esc(open_s)}{esc(pnl_s)}"
        )

    lines.append(f"\n⏰ `{now_s}`")
    return "\n\n".join(lines)


def _render_user_slot(tg_id: int) -> str:
    if not _user_manager:
        return "❌ UserManager не инициализирован"
    cfg = _user_manager.get(tg_id)
    if not cfg:
        return f"❌ Юзер tg\\_id\\={tg_id} не найден"

    trade_s = "▶️ Активна" if cfg.trading_enabled else "🛑 ОСТАНОВЛЕНА"
    usdc_s  = "—"
    matic_s = "—"
    if cfg.is_ready:
        try:
            usdc  = cfg.trader.get_usdc_balance()
            matic = cfg.trader.get_matic_balance()
            usdc_s  = f"${usdc:.2f}"  if usdc  >= 0 else "err"
            matic_s = f"{matic:.4f}"  if matic >= 0 else "err"
        except Exception:
            pass

    pnl_block  = ""
    open_block = ""
    if cfg.tracker:
        s = cfg.tracker.get_stats()
        if s.get("open", 0) > 0:
            amt = s.get("open_amount", 0)
            # ИСПРАВЛЕНИЕ: \\( и \\) — экранированные скобки в MarkdownV2
            open_block = f'\n🟡 *В игре:* `{esc(f"${amt:.2f}")}` \\({s["open"]} сд\\)'
        if s.get("closed", 0) > 0:
            p    = s["total_pnl"]
            sign = "\\+" if p >= 0 else ""
            pnl_block = f"\n💹 *PnL:* `{esc(f'{sign}${p:.2f}')}` WR:`{s['win_rate']:.0f}%`"

    return (
        f"⚙️ *ADMIN: Слот {cfg.slot}* \\(tg:`{tg_id}`\\)\n\n"
        f"🔄 *Торговля:* {esc(trade_s)}\n"
        f"💵 *Ставка:* `{esc(f'${cfg.stake:.2f}')}`\n"
        f"🔒 *Макс\\. цена:* `{esc(f'${cfg.max_fok_price:.2f}')}`\n"
        f"📉 *Slippage:* `{esc(f'{cfg.max_slippage*100:.0f}%')}`\n"
        f"💰 *USDC:* `{esc(usdc_s)}`\n"
        f"⛽ *MATIC:* `{esc(matic_s)}`"
        f"{open_block}"
        f"{pnl_block}"
    )


# ── Команды ───────────────────────────────────────────────────────────────────

async def admin_trade_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        await update.message.reply_text("⛔ Только для администратора")
        return
    text = _render_overview()
    await update.message.reply_text(
        text, parse_mode="MarkdownV2", reply_markup=_admin_overview_kb()
    )


async def admin_stop_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        await update.message.reply_text("⛔ Только для администратора")
        return
    count = 0
    for tg_id, cfg in _user_manager.all_users().items():
        if cfg.trading_enabled:
            cfg.trading_enabled = False
            count += 1
            if cfg.tracker:
                cfg.tracker.notify(f"🛑 *Торговля остановлена администратором*")
    await update.message.reply_text(
        f"🛑 Торговля остановлена у {count} пользователей", parse_mode="Markdown"
    )


async def admin_start_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        await update.message.reply_text("⛔ Только для администратора")
        return
    count = 0
    for tg_id, cfg in _user_manager.ready_users().items():
        if not cfg.trading_enabled:
            cfg.trading_enabled = True
            count += 1
            if cfg.tracker:
                cfg.tracker.notify("▶️ *Торговля возобновлена администратором*")
    await update.message.reply_text(
        f"▶️ Торговля запущена у {count} пользователей", parse_mode="Markdown"
    )


async def admin_user_control(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    if not context.args:
        await update.message.reply_text("❌ Укажи номер слота")
        return
    try:
        slot_n = int(context.args[0])
        target_tg_id = next(
            (tid for tid, c in _user_manager.all_users().items() if c.slot == slot_n), None
        )
        if not target_tg_id:
            await update.message.reply_text(f"❌ Слот {slot_n} не найден")
            return
        text = _render_user_slot(target_tg_id)
        cfg  = _user_manager.get(target_tg_id)
        await update.message.reply_text(
            text, parse_mode="MarkdownV2",
            reply_markup=_admin_user_kb(slot_n, target_tg_id, cfg.trading_enabled)
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {e}")


# ── Callback обработчик ───────────────────────────────────────────────────────

async def admin_trade_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data  = query.data
    if not _is_admin(update):
        await _safe_answer(query, "⛔", show_alert=True)
        return

    await _safe_answer(query)

    if data == "mu_admin_trade_refresh":
        await _safe_edit(query, _render_overview(), reply_markup=_admin_overview_kb())

    elif data == "mu_admin_trade_stop_all":
        for tid, c in _user_manager.all_users().items():
            c.trading_enabled = False
        await _safe_edit(query, _render_overview(), reply_markup=_admin_overview_kb())

    elif data == "mu_admin_trade_start_all":
        for tid, c in _user_manager.ready_users().items():
            c.trading_enabled = True
        await _safe_edit(query, _render_overview(), reply_markup=_admin_overview_kb())

    elif data.startswith("mu_admin_trade_stop_"):
        try:
            tid = int(data.replace("mu_admin_trade_stop_", ""))
        except ValueError:
            return
        cfg = _user_manager.get(tid)
        if cfg:
            cfg.trading_enabled = False
            await _safe_edit(
                query, _render_user_slot(tid),
                reply_markup=_admin_user_kb(cfg.slot, tid, False)
            )

    elif data.startswith("mu_admin_trade_start_"):
        try:
            tid = int(data.replace("mu_admin_trade_start_", ""))
        except ValueError:
            return
        cfg = _user_manager.get(tid)
        if cfg:
            cfg.trading_enabled = True
            await _safe_edit(
                query, _render_user_slot(tid),
                reply_markup=_admin_user_kb(cfg.slot, tid, True)
            )

    elif data.startswith("mu_admin_trade_bal_"):
        try:
            tid = int(data.replace("mu_admin_trade_bal_", ""))
        except ValueError:
            return
        cfg = _user_manager.get(tid)
        if cfg and cfg.is_ready:
            try:
                usdc = cfg.trader.get_usdc_balance()
                usdc_s = f"${usdc:.2f}" if usdc >= 0 else "err"
            except Exception:
                usdc_s = "err"
            text = (
                f"💰 *Баланс Слот {cfg.slot}*\n"
                f"USDC: `{esc(usdc_s)}`"
            )
            await _safe_edit(
                query, text,
                reply_markup=_admin_user_kb(cfg.slot, tid, cfg.trading_enabled)
            )

    elif data.startswith("mu_admin_trade_pnl_"):
        try:
            tid = int(data.replace("mu_admin_trade_pnl_", ""))
        except ValueError:
            return
        cfg = _user_manager.get(tid)
        if cfg and cfg.tracker:
            raw  = cfg.tracker.format_stats()
            now  = datetime.utcnow().strftime("%H:%M:%S")
            text = raw + f"\n\n⏰ `{now} UTC`"
            # PnL использует Markdown v1 (format_stats возвращает v1)
            await _safe_edit(
                query, text, parse_mode="Markdown",
                reply_markup=_admin_user_kb(cfg.slot, tid, cfg.trading_enabled)
            )

    elif data.startswith("mu_admin_trade_slot_"):
        try:
            tid = int(data.replace("mu_admin_trade_slot_", ""))
        except ValueError:
            return
        cfg = _user_manager.get(tid)
        if cfg:
            await _safe_edit(
                query, _render_user_slot(tid),
                reply_markup=_admin_user_kb(cfg.slot, tid, cfg.trading_enabled)
            )