#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
multi_bot_handlers.py — POLY-LOX Multi-User v1.6

ИСПРАВЛЕНИЯ v1.6:
  ✅ admin_menu: убраны лишние \. — используется Markdown v1 (без esc())
  ✅ Заголовки панелей — жирный текст
  ✅ Убран пример расчёта shares из stake меню и главного экрана
  ✅ _render_main, _render_status — чище и компактнее

Предыдущие исправления v1.5:
  ✅ '=' вне backtick экранирован как \\=
  ✅ Админ получал "Доступ закрыт" — исправлено
  ✅ mu_stop/mu_resume через callback — двойной _get_cfg исправлен
  ✅ _render_overview вызывал get_usdc_balance без is_ready — исправлено
"""

import logging
import re
import asyncio
from datetime import datetime

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    BotCommand, Message,
)
from telegram.ext import ContextTypes
from telegram.error import TelegramError, BadRequest

logger = logging.getLogger(__name__)

_user_manager = None
_admin_id: int = 0


def set_user_manager(um):
    global _user_manager
    _user_manager = um


def set_admin_id(aid: int):
    global _admin_id
    _admin_id = int(aid) if aid else 0


# ── Утилиты ───────────────────────────────────────────────────────────────────

def esc(text: str) -> str:
    return re.sub(r'([_*\[\]()~`>#+\-=|{}.!\\<>])', r'\\\1', str(text))


def _is_admin(update: Update) -> bool:
    uid = update.effective_user.id if update.effective_user else None
    return bool(_admin_id) and uid == _admin_id


def _get_uid(update: Update) -> int:
    return update.effective_user.id if update.effective_user else 0


def _get_cfg(update: Update):
    if not _user_manager:
        return None
    uid = _get_uid(update)
    return _user_manager.get(uid) if uid else None


async def _deny_unknown(update: Update):
    text = (
        "⛔ *Доступ закрыт*\n\n"
        "Ваш Telegram ID не найден в системе\\.\n\n"
        "Нажмите кнопку ниже, чтобы подать *заявку на доступ*\\.\n"
        "Администратор рассмотрит её и добавит вас в систему\\."
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("📨 Подать заявку", callback_data="mu_request_access"),
    ]])
    if update.callback_query:
        await update.callback_query.answer("⛔ Нет доступа", show_alert=True)
    elif update.message:
        await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)


async def _auto_delete(message: Message, delay: int = 5):
    await asyncio.sleep(delay)
    try:
        await message.delete()
    except TelegramError:
        pass


async def _safe_edit(query, text: str, parse_mode: str = "MarkdownV2", reply_markup=None):
    try:
        await query.edit_message_text(
            text, parse_mode=parse_mode, reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except BadRequest as e:
        if "Message is not modified" in str(e):
            try:
                await query.answer("✅ Актуально")
            except Exception:
                pass
        else:
            raise


async def _safe_answer(query, text: str = "", show_alert: bool = False):
    try:
        await query.answer(text, show_alert=show_alert)
    except Exception:
        pass


# ── Декораторы ────────────────────────────────────────────────────────────────

def require_user(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, **kwargs):
        if _is_admin(update):
            cfg = _get_cfg(update)
            try:
                return await func(update, context, cfg=cfg, **kwargs)
            except Exception as e:
                logger.error(f"❌ {func.__name__} admin: {e}", exc_info=True)
            return

        cfg = _get_cfg(update)
        if not cfg:
            await _deny_unknown(update)
            return
        if not cfg.is_ready:
            msg = "⚠️ Ваш трейдер не инициализирован\\. Обратитесь к администратору\\."
            if update.message:
                await update.message.reply_text(msg, parse_mode="MarkdownV2")
            return
        try:
            return await func(update, context, cfg=cfg, **kwargs)
        except Exception as e:
            logger.error(f"❌ {func.__name__} uid={_get_uid(update)}: {e}", exc_info=True)
    wrapper.__name__ = func.__name__
    return wrapper


def require_admin(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, **kwargs):
        if not _is_admin(update):
            if update.message:
                await update.message.reply_text("⛔ Только для администратора")
            elif update.callback_query:
                await update.callback_query.answer("⛔ Только для администратора", show_alert=True)
            return
        try:
            return await func(update, context, **kwargs)
        except Exception as e:
            logger.error(f"❌ {func.__name__} admin: {e}", exc_info=True)
    wrapper.__name__ = func.__name__
    return wrapper


# ── Клавиатуры ────────────────────────────────────────────────────────────────

def _admin_main_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👑 Управление",   callback_data="mu_admin_panel"),
            InlineKeyboardButton("📊 Все аккаунты", callback_data="mu_admin_trade_status"),
        ],
        [
            InlineKeyboardButton("🛑 Стоп всем",   callback_data="mu_admin_trade_stop_all"),
            InlineKeyboardButton("▶️ Старт всем",  callback_data="mu_admin_trade_start_all"),
        ],
    ])


def _main_kb(cfg) -> InlineKeyboardMarkup:
    if cfg is None:
        return _admin_main_kb()
    if cfg.trading_enabled:
        trade_btn = InlineKeyboardButton("🛑 Остановить", callback_data="mu_stop")
    else:
        trade_btn = InlineKeyboardButton("▶️ Запустить",  callback_data="mu_resume")
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💰 Баланс",  callback_data="mu_balance"),
            InlineKeyboardButton("📊 PnL",     callback_data="mu_pnl"),
        ],
        [
            InlineKeyboardButton("📈 Статус",    callback_data="mu_status"),
            InlineKeyboardButton("⚙️ Параметры", callback_data="mu_params"),
        ],
        [
            trade_btn,
            InlineKeyboardButton("💵 Ставка",    callback_data="mu_stake_menu"),
        ],
        [
            InlineKeyboardButton(
                f"🔒 Цена входа: ${cfg.max_fok_price:.2f}",
                callback_data="mu_price_filter",
            ),
        ],
    ])


def _back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("⬅️ Назад", callback_data="mu_main"),
    ]])


def _back_refresh_kb(cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔄 Обновить", callback_data=cb),
        InlineKeyboardButton("⬅️ Назад",    callback_data="mu_main"),
    ]])


def _price_kb(current: float) -> InlineKeyboardMarkup:
    def _btn(p: float):
        mark = "✅ " if abs(p - current) < 0.001 else ""
        return InlineKeyboardButton(f"{mark}{p:.2f}", callback_data=f"mu_setprice_{p:.2f}")
    return InlineKeyboardMarkup([
        [_btn(0.50), _btn(0.60), _btn(0.70), _btn(0.80)],
        [_btn(0.85), _btn(0.90), _btn(0.95), _btn(0.99)],
        [InlineKeyboardButton("⬅️ Назад", callback_data="mu_main")],
    ])


def _stake_kb(current: float) -> InlineKeyboardMarkup:
    presets = [1.0, 2.0, 5.0, 10.0, 25.0, 50.0, 100.0, 250.0]

    def _btn(v: float):
        mark  = "✅" if abs(v - current) < 0.01 else ""
        label = f"{mark}${v:.0f}"
        return InlineKeyboardButton(label, callback_data=f"mu_setstake_{v}")

    rows, row = [], []
    for v in presets:
        row.append(_btn(v))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("⬅️ Назад", callback_data="mu_main")])
    return InlineKeyboardMarkup(rows)


# ── Render helpers ────────────────────────────────────────────────────────────

def _render_admin_main() -> str:
    if not _user_manager:
        return "👑 *POLY\\-LOX ADMIN*\n\nUserManager не инициализирован"
    ready   = _user_manager.ready_count()
    total   = _user_manager.count()
    active  = sum(1 for cfg in _user_manager.ready_users().values() if cfg.trading_enabled)
    stopped = ready - active
    return (
        "👑 *POLY\\-LOX ADMIN*\n\n"
        f"👥 Слотов: `{ready}/{total}` готово\n"
        f"▶️ Торгуют: `{active}`  🛑 Пауза: `{stopped}`"
    )


def _render_main(cfg) -> str:
    if cfg is None:
        return _render_admin_main()

    trading_s = "✅ Активна" if cfg.trading_enabled else "🛑 Остановлена"
    trader    = cfg.trader
    eoa_s     = esc(trader.eoa_address[:10])
    prx_s     = esc(trader.funder_address[:10])
    stk_s     = esc(f"${cfg.stake:.2f}")
    price_s   = esc(f"${cfg.max_fok_price:.2f}")

    open_info = ""
    if cfg.tracker:
        s = cfg.tracker.get_stats()
        if s["open"] > 0:
            oa        = esc(f"${s['open_amount']:.2f}")
            open_info = f"\n🟡 *В игре:* `{oa}` \\({s['open']} сделок\\)"

    return (
        "🤖 *POLY\\-LOX*\n\n"
        f"🔄 *Торговля:* {esc(trading_s)}\n"
        f"💵 *Ставка:* `{stk_s}`\n"
        f"🔒 *Макс\\. цена:* `{price_s}`\n"
        f"👛 *EOA:* `{eoa_s}…`\n"
        f"🔑 *PROXY:* `{prx_s}…`"
        f"{open_info}"
    )


async def _render_balance(cfg) -> str:
    if cfg is None:
        return "⚠️ У администратора нет торгового слота\\. Используйте /adminmenu"
    trader    = cfg.trader
    usdc      = trader.get_usdc_balance()
    matic     = trader.get_matic_balance()
    allowance = trader.check_allowance() / 10**6

    usdc_s  = esc(f"${usdc:.2f}"  if usdc  >= 0 else "⚠️ RPC error")
    matic_s = esc(f"{matic:.4f}"  if matic >= 0 else "⚠️ RPC error")
    allow_s = esc("∞" if allowance > 1_000_000 else f"${allowance:.2f}")

    proxy_s = esc(f"{trader.funder_address[:10]}…{trader.funder_address[-4:]}")
    eoa_s   = esc(f"{trader.eoa_address[:10]}…{trader.eoa_address[-4:]}")

    text = (
        "💰 *БАЛАНСЫ*\n\n"
        "🔑 *PROXY \\(USDC\\):*\n"
        f"  `{proxy_s}`\n"
        f"  USDC: *{usdc_s}*\n"
        f"  Allowance: *{allow_s}*\n\n"
        "⛽ *EOA \\(газ\\):*\n"
        f"  `{eoa_s}`\n"
        f"  MATIC: *{matic_s}*"
    )
    if usdc >= 0 and matic >= 0:
        if matic < 0.01:
            text += "\n\n🚨 *КРИТИЧЕСКИ мало MATIC\\!*"
        elif matic < 0.05:
            text += "\n\n⚠️ Мало MATIC"
        if usdc < cfg.stake:
            text += "\n\n⚠️ Мало USDC для сделок"

    if cfg.tracker:
        s = cfg.tracker.get_stats()
        if s["open"] > 0:
            oa   = esc(f"${s['open_amount']:.2f}")
            text += f"\n\n🟡 *В игре:* `{oa}` \\({s['open']} позиций\\)"

    text += f"\n\n⏰ `{esc(datetime.utcnow().strftime('%H:%M:%S'))} UTC`"
    return text


async def _render_status(cfg) -> str:
    if cfg is None:
        return _render_admin_main()
    trader  = cfg.trader
    te      = "✅" if cfg.trading_enabled else "🛑"
    ts      = "Активна" if cfg.trading_enabled else "Остановлена"
    usdc    = trader.get_usdc_balance()
    matic   = trader.get_matic_balance()
    usdc_s  = esc(f"${usdc:.2f}"  if usdc  >= 0 else "⚠️ RPC error")
    matic_s = esc(f"{matic:.4f}"  if matic >= 0 else "⚠️ RPC error")

    open_info = pnl_info = ""
    if cfg.tracker:
        s = cfg.tracker.get_stats()
        if s["open"] > 0:
            oa        = esc(f"${s['open_amount']:.2f}")
            open_info = f"\n🟡 *В игре:* `{oa}` \\({s['open']} сделок\\)"
        if s["closed"] > 0:
            p        = s["total_pnl"]
            sign     = "\\+" if p >= 0 else ""
            pnl_info = f"\n💹 *PnL:* `{esc(f'{sign}${p:.2f}')}`"

    now_s = esc(datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"))
    return (
        "📈 *СТАТУС*\n\n"
        f"{te} *Торговля:* `{esc(ts)}`\n"
        f"💵 *Ставка:* `{esc(f'${cfg.stake:.2f}')}`\n"
        f"🔒 *Макс\\. цена:* `{esc(f'${cfg.max_fok_price:.2f}')}`\n"
        f"📉 *Slippage:* `{esc(f'{cfg.max_slippage*100:.0f}%')}`\n"
        f"💰 *USDC:* `{usdc_s}`\n"
        f"⛽ *MATIC:* `{matic_s}`"
        f"{open_info}"
        f"{pnl_info}\n\n"
        f"⏰ `{now_s}`"
    )


def _render_params(cfg) -> str:
    if cfg is None:
        return "⚙️ У администратора нет торгового слота\\."
    return (
        "⚙️ *МОИ ПАРАМЕТРЫ*\n\n"
        f"💵 *Ставка:* `{esc(f'${cfg.stake:.2f}')}`\n"
        f"🔒 *Макс\\. цена входа:* `{esc(f'${cfg.max_fok_price:.2f}')}`\n"
        f"📉 *Макс\\. slippage:* `{esc(f'{cfg.max_slippage*100:.0f}%')}`\n"
        f"🎯 *Min shares \\(лимитка\\):* `{esc(f'{cfg.min_shares_limit:.2f}')}`\n\n"
        "Изменить ставку: /stake \\[сумма\\]\n"
        "Изменить фильтр цены: /price \\[цена\\]"
    )


# ── Команды юзера ─────────────────────────────────────────────────────────────

@require_user
async def mu_start(update: Update, context: ContextTypes.DEFAULT_TYPE, cfg=None):
    text = _render_main(cfg)
    kb   = _main_kb(cfg)
    await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)


@require_user
async def mu_balance(update: Update, context: ContextTypes.DEFAULT_TYPE, cfg=None):
    if cfg is None:
        await update.message.reply_text(
            "⚠️ У вас нет торгового слота\\. Используйте /adminmenu",
            parse_mode="MarkdownV2"
        )
        return
    msg  = await update.message.reply_text("🔄 Получаю балансы…")
    text = await _render_balance(cfg)
    await msg.edit_text(
        text, parse_mode="MarkdownV2",
        reply_markup=_back_refresh_kb("mu_balance"),
        disable_web_page_preview=True,
    )


@require_user
async def mu_pnl(update: Update, context: ContextTypes.DEFAULT_TYPE, cfg=None):
    if cfg is None or not cfg.tracker:
        await update.message.reply_text("❌ Нет данных для статистики")
        return
    text = cfg.tracker.format_stats()
    now  = datetime.utcnow().strftime("%H:%M:%S")
    text += f"\n\n⏰ `{now} UTC`"
    await update.message.reply_text(
        text, parse_mode="Markdown",
        reply_markup=_back_refresh_kb("mu_pnl"),
    )


@require_user
async def mu_status(update: Update, context: ContextTypes.DEFAULT_TYPE, cfg=None):
    text = await _render_status(cfg)
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🛑 СТОП",    callback_data="mu_stop"),
            InlineKeyboardButton("▶️ Старт",    callback_data="mu_resume"),
        ],
        [
            InlineKeyboardButton("🔄 Обновить", callback_data="mu_status"),
            InlineKeyboardButton("⬅️ Назад",    callback_data="mu_main"),
        ],
    ])
    await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)


async def _do_stop(cfg, update, context):
    if cfg is None:
        await update.message.reply_text("⚠️ Нет слота для управления")
        return
    cfg.trading_enabled = False
    text = (
        "🛑 *ТОРГОВЛЯ ОСТАНОВЛЕНА*\n\n"
        "Бот не открывает новые сделки\\.\n"
        "Нажми *▶️ Старт* чтобы возобновить\\."
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("▶️ Возобновить", callback_data="mu_resume"),
        InlineKeyboardButton("⬅️ Назад",       callback_data="mu_main"),
    ]])
    if update.callback_query:
        await _safe_answer(update.callback_query, "🛑 Остановлено")
        await _safe_edit(update.callback_query, text, reply_markup=kb)
    else:
        await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)
    if cfg.tracker:
        cfg.tracker.notify("🛑 Торговля остановлена")


async def _do_resume(cfg, update, context):
    if cfg is None:
        await update.message.reply_text("⚠️ Нет слота для управления")
        return
    cfg.trading_enabled = True
    text = "▶️ *ТОРГОВЛЯ ВОЗОБНОВЛЕНА*\n\nБот снова открывает сделки по сигналам\\."
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("🛑 СТОП",  callback_data="mu_stop"),
        InlineKeyboardButton("⬅️ Назад", callback_data="mu_main"),
    ]])
    if update.callback_query:
        await _safe_answer(update.callback_query, "▶️ Возобновлено")
        await _safe_edit(update.callback_query, text, reply_markup=kb)
    else:
        await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)
    if cfg.tracker:
        cfg.tracker.notify("▶️ Торговля возобновлена")


@require_user
async def mu_stop(update: Update, context: ContextTypes.DEFAULT_TYPE, cfg=None):
    await _do_stop(cfg, update, context)


@require_user
async def mu_resume(update: Update, context: ContextTypes.DEFAULT_TYPE, cfg=None):
    await _do_resume(cfg, update, context)


@require_user
async def mu_stake(update: Update, context: ContextTypes.DEFAULT_TYPE, cfg=None):
    if cfg is None:
        await update.message.reply_text("⚠️ У вас нет торгового слота\\.", parse_mode="MarkdownV2")
        return

    if not context.args:
        cur = cfg.stake
        await update.message.reply_text(
            f"💵 *СТАВКА*\n\n"
            f"Текущая: `{esc(f'${cur:.2f}')}`\n\n"
            "Выбери ниже или введи `/stake 5`:",
            parse_mode="MarkdownV2",
            reply_markup=_stake_kb(cur),
        )
        return

    try:
        new_val = float(context.args[0])
    except ValueError:
        msg = await update.message.reply_text(
            "❌ Неверный формат\\. Пример: `/stake 5`", parse_mode="MarkdownV2"
        )
        asyncio.create_task(_auto_delete(msg, 5))
        return

    if new_val < 0.1:
        msg = await update.message.reply_text("❌ Минимум: `$0\\.10`", parse_mode="MarkdownV2")
        asyncio.create_task(_auto_delete(msg, 5))
        return

    cfg.stake = new_val
    msg = await update.message.reply_text(
        f"✅ *Ставка обновлена*: `{esc(f'${new_val:.2f}')}` за сделку",
        parse_mode="MarkdownV2",
        reply_markup=_back_kb(),
    )
    asyncio.create_task(_auto_delete(msg, 10))
    if cfg.tracker:
        cfg.tracker.notify(f"💵 Ставка изменена: ${new_val:.2f}")


@require_user
async def mu_price(update: Update, context: ContextTypes.DEFAULT_TYPE, cfg=None):
    if cfg is None:
        await update.message.reply_text("⚠️ У вас нет торгового слота\\.", parse_mode="MarkdownV2")
        return
    args = context.args if hasattr(context, "args") and context.args else []
    if args:
        try:
            new_price = float(args[0])
            if not (0.01 <= new_price <= 0.99):
                await update.message.reply_text(
                    "❌ Цена от `0\\.01` до `0\\.99`", parse_mode="MarkdownV2"
                )
                return
            cfg.max_fok_price = new_price
            await update.message.reply_text(
                f"✅ *Фильтр цены обновлён*\n\nВходим если цена `< {esc(f'{new_price:.2f}')}`",
                parse_mode="MarkdownV2", reply_markup=_price_kb(new_price),
            )
            if cfg.tracker:
                cfg.tracker.notify(f"🔒 Фильтр цены: < ${new_price:.2f}")
            return
        except ValueError:
            pass

    current = cfg.max_fok_price
    await update.message.reply_text(
        f"🔒 *ФИЛЬТР ЦЕНЫ ВХОДА*\n\nТекущий лимит: `{esc(f'${current:.2f}')}`",
        parse_mode="MarkdownV2", reply_markup=_price_kb(current),
    )


@require_user
async def mu_help(update: Update, context: ContextTypes.DEFAULT_TYPE, cfg=None):
    text = (
        "❓ *ПОМОЩЬ POLY\\-LOX*\n\n"
        "• /start — 🏠 главное меню\n"
        "• /balance — 💰 балансы\n"
        "• /pnl — 📊 статистика\n"
        "• /status — 📈 полный статус\n"
        "• /stop — 🛑 остановить\n"
        "• /resume — ▶️ возобновить\n"
        "• /stake \\[сумма\\] — 💵 изменить ставку\n"
        "• /price \\[цена\\] — 🔒 изменить фильтр цены\n"
    )
    await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=_back_kb())


# ── Админ-панель ──────────────────────────────────────────────────────────────

@require_admin
async def admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _user_manager:
        await update.message.reply_text("❌ UserManager не инициализирован")
        return

    all_u   = _user_manager.all_users()
    pending = _user_manager.get_pending()

    lines = ["👑 *ПАНЕЛЬ АДМИНИСТРАТОРА*\n"]
    lines.append(f"Слоты: {len(all_u)} из 10\n")

    for tg_id, cfg in all_u.items():
        ready_s = "✅" if cfg.is_ready else "❌"
        trade_s = "▶️" if cfg.trading_enabled else "🛑"

        usdc_s = "…"
        if cfg.is_ready:
            try:
                usdc   = cfg.trader.get_usdc_balance()
                usdc_s = f"${usdc:.2f}" if usdc >= 0 else "err"
            except Exception:
                usdc_s = "err"

        pnl_s = ""
        if cfg.tracker:
            s = cfg.tracker.get_stats()
            if s["closed"] > 0:
                p     = s["total_pnl"]
                sign  = "+" if p >= 0 else ""
                pnl_s = f" | PnL: {sign}${p:.2f}"

        lines.append(
            f"{ready_s} *Слот {cfg.slot}* {trade_s} — tg: `{tg_id}`\n"
            f"  PROXY: `{cfg.funder_addr[:16]}…`\n"
            f"  USDC: `{usdc_s}` | Ставка: `${cfg.stake:.2f}` | Макс: `${cfg.max_fok_price:.2f}`"
            f"{pnl_s}"
        )

    if pending:
        lines.append(f"\n📨 Заявок на доступ: {len(pending)}")
        for tg_id, req in pending.items():
            uname = f"@{req.username}" if req.username else "без username"
            dt    = req.requested_at[:16].replace("T", " ")
            lines.append(f"• `{tg_id}` — {req.first_name} {uname}\n  {dt} UTC")

    kb_rows = []
    if pending:
        for tg_id, req in list(pending.items())[:5]:
            uname = req.username or str(tg_id)
            kb_rows.append([
                InlineKeyboardButton(
                    f"❌ Отклонить @{uname[:15]}",
                    callback_data=f"mu_dismiss_{tg_id}",
                )
            ])
    kb_rows.append([InlineKeyboardButton("🔄 Обновить", callback_data="mu_admin_refresh")])
    kb = InlineKeyboardMarkup(kb_rows)

    await update.message.reply_text(
        "\n\n".join(lines),
        parse_mode="Markdown",
        reply_markup=kb,
    )


@require_admin
async def admin_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await admin_menu(update, context)


@require_admin
async def admin_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Использование: `/broadcast Текст`", parse_mode="MarkdownV2"
        )
        return

    if not _user_manager:
        await update.message.reply_text("❌ UserManager не инициализирован")
        return

    msg_text = " ".join(context.args)
    sent, failed = 0, 0

    for tg_id in _user_manager.all_users():
        try:
            await context.bot.send_message(
                chat_id    = tg_id,
                text       = f"📢 *Сообщение от администратора:*\n\n{msg_text}",
                parse_mode = "Markdown",
            )
            sent += 1
        except Exception as e:
            logger.warning(f"⚠️  broadcast tg_id={tg_id}: {e}")
            failed += 1

    await update.message.reply_text(f"✅ Отправлено: {sent}\n❌ Ошибок: {failed}")


# ── Callback handler ──────────────────────────────────────────────────────────

async def mu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data  = query.data

    # ── Заявка на доступ ──────────────────────────────────────────────────────
    if data == "mu_request_access":
        user = update.effective_user
        if not user:
            await _safe_answer(query, "Ошибка", show_alert=True)
            return

        if _user_manager and _user_manager.is_registered(user.id):
            await _safe_answer(query, "✅ Вы уже зарегистрированы!", show_alert=True)
            return

        if _is_admin(update):
            await _safe_answer(query, "✅ Вы администратор системы!", show_alert=True)
            return

        if _user_manager:
            _user_manager.add_pending(
                tg_id      = user.id,
                username   = user.username or "",
                first_name = user.first_name or "",
            )

        await _safe_answer(query, "✅ Заявка отправлена!", show_alert=True)
        await query.edit_message_text(
            "📨 *Заявка отправлена*\n\n"
            "Администратор рассмотрит её в ближайшее время\\.\n"
            "Как только вас добавят — напишите /start\\.",
            parse_mode="MarkdownV2",
        )

        if _admin_id and _user_manager:
            uname = f"@{user.username}" if user.username else "без username"
            try:
                await context.bot.send_message(
                    chat_id = _admin_id,
                    text    = (
                        f"📨 Новая заявка на доступ\n\n"
                        f"👤 {user.first_name} {uname}\n"
                        f"ID: `{user.id}`\n\n"
                        f"Добавьте в .env и перезапустите бота."
                    ),
                    parse_mode="Markdown",
                )
            except Exception as e:
                logger.warning(f"⚠️  Уведомление админа: {e}")
        return

    # ── Отклонить заявку ──────────────────────────────────────────────────────
    if data.startswith("mu_dismiss_"):
        if not _is_admin(update):
            await _safe_answer(query, "⛔ Только для администратора", show_alert=True)
            return
        try:
            target_id = int(data.split("_")[2])
        except (ValueError, IndexError):
            return
        if _user_manager:
            _user_manager.dismiss_pending(target_id)
        await _safe_answer(query, f"✅ Заявка {target_id} отклонена", show_alert=True)
        try:
            await context.bot.send_message(
                chat_id = target_id,
                text    = "❌ Ваша заявка на доступ была отклонена администратором.",
            )
        except Exception:
            pass
        return

    # ── Обновление панели администратора ──────────────────────────────────────
    if data == "mu_admin_refresh":
        if not _is_admin(update):
            await _safe_answer(query, "⛔ Только для администратора", show_alert=True)
            return
        await _safe_answer(query)
        if not _user_manager:
            return
        all_u   = _user_manager.all_users()
        pending = _user_manager.get_pending()
        lines   = ["👑 *ПАНЕЛЬ АДМИНИСТРАТОРА*\n", f"Слоты: {len(all_u)} из 10\n"]
        for tg_id, cfg in all_u.items():
            ready_s = "✅" if cfg.is_ready else "❌"
            trade_s = "▶️" if cfg.trading_enabled else "🛑"
            usdc_s  = "…"
            if cfg.is_ready:
                try:
                    usdc   = cfg.trader.get_usdc_balance()
                    usdc_s = f"${usdc:.2f}" if usdc >= 0 else "err"
                except Exception:
                    usdc_s = "err"
            pnl_s = ""
            if cfg.tracker:
                s = cfg.tracker.get_stats()
                if s["closed"] > 0:
                    p    = s["total_pnl"]
                    sign = "+" if p >= 0 else ""
                    pnl_s = f" | PnL: {sign}${p:.2f}"
            lines.append(
                f"{ready_s} *Слот {cfg.slot}* {trade_s} — tg: `{tg_id}`\n"
                f"  USDC: `{usdc_s}` | Ставка: `${cfg.stake:.2f}`"
                f"{pnl_s}"
            )
        if pending:
            lines.append(f"\n📨 Заявок: {len(pending)} — /adminmenu для подробностей")
        kb_rows = [[InlineKeyboardButton("🔄 Обновить", callback_data="mu_admin_refresh")]]
        await query.edit_message_text(
            "\n\n".join(lines),
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(kb_rows),
        )
        return

    # ── Admin panel ───────────────────────────────────────────────────────────
    if data == "mu_admin_panel":
        if not _is_admin(update):
            await _safe_answer(query, "⛔", show_alert=True)
            return
        await _safe_answer(query)
        if not _user_manager:
            return
        all_u   = _user_manager.all_users()
        pending = _user_manager.get_pending()
        lines   = ["👑 *ПАНЕЛЬ АДМИНИСТРАТОРА*\n", f"Слоты: {len(all_u)} из 10\n"]
        for tg_id, cfg in all_u.items():
            ready_s = "✅" if cfg.is_ready else "❌"
            trade_s = "▶️" if cfg.trading_enabled else "🛑"
            usdc_s  = "…"
            if cfg.is_ready:
                try:
                    usdc   = cfg.trader.get_usdc_balance()
                    usdc_s = f"${usdc:.2f}" if usdc >= 0 else "err"
                except Exception:
                    usdc_s = "err"
            lines.append(
                f"{ready_s} *Слот {cfg.slot}* {trade_s} — tg: `{tg_id}`\n"
                f"  USDC: `{usdc_s}` | Ставка: `${cfg.stake:.2f}`"
            )
        if pending:
            lines.append(f"\n📨 Заявок: {len(pending)}")
        kb_rows = [
            [InlineKeyboardButton("🔄 Обновить", callback_data="mu_admin_refresh")],
            [InlineKeyboardButton("⬅️ Назад",    callback_data="mu_main")],
        ]
        await _safe_edit(
            query, "\n\n".join(lines),
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(kb_rows),
        )
        return

    # ── Стандартные callbacks ─────────────────────────────────────────────────

    if data == "mu_main":
        await _safe_answer(query)
        if _is_admin(update):
            cfg = _get_cfg(update)
            await _safe_edit(query, _render_main(cfg), reply_markup=_main_kb(cfg))
            return

    cfg = _get_cfg(update)
    if not cfg and not _is_admin(update):
        await _safe_answer(query, "⛔ Нет доступа", show_alert=True)
        return
    if cfg and not cfg.is_ready and not _is_admin(update):
        await _safe_answer(query, "⚠️ Трейдер не готов", show_alert=True)
        return

    await _safe_answer(query)

    if data == "mu_main":
        await _safe_edit(query, _render_main(cfg), reply_markup=_main_kb(cfg))

    elif data == "mu_balance":
        if cfg is None:
            await _safe_edit(query, "⚠️ У вас нет торгового слота\\.", reply_markup=_back_kb())
            return
        try:
            await query.edit_message_text("🔄 Получаю балансы…", reply_markup=None)
        except BadRequest:
            pass
        text = await _render_balance(cfg)
        await _safe_edit(query, text, reply_markup=_back_refresh_kb("mu_balance"))

    elif data == "mu_pnl":
        if cfg is None or not cfg.tracker:
            await _safe_edit(query, "❌ Нет данных", reply_markup=_back_kb())
            return
        raw  = cfg.tracker.format_stats()
        now  = datetime.utcnow().strftime("%H:%M:%S")
        text = raw + f"\n\n⏰ `{now} UTC`"
        await _safe_edit(query, text, parse_mode="Markdown", reply_markup=_back_refresh_kb("mu_pnl"))

    elif data == "mu_status":
        text = await _render_status(cfg)
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🛑 СТОП",    callback_data="mu_stop"),
                InlineKeyboardButton("▶️ Старт",    callback_data="mu_resume"),
            ],
            [
                InlineKeyboardButton("🔄 Обновить", callback_data="mu_status"),
                InlineKeyboardButton("⬅️ Назад",    callback_data="mu_main"),
            ],
        ])
        await _safe_edit(query, text, reply_markup=kb)

    elif data == "mu_params":
        await _safe_edit(query, _render_params(cfg), reply_markup=_back_kb())

    elif data == "mu_stop":
        await _do_stop(cfg, update, context)

    elif data == "mu_resume":
        await _do_resume(cfg, update, context)

    elif data == "mu_price_filter":
        if cfg is None:
            await _safe_edit(query, "⚠️ У вас нет торгового слота\\.", reply_markup=_back_kb())
            return
        current = cfg.max_fok_price
        text = (
            "🔒 *ФИЛЬТР ЦЕНЫ ВХОДА*\n\n"
            f"Текущий лимит: `{esc(f'${current:.2f}')}`\n\n"
            "Бот не открывает сделки если цена токена превышает этот лимит\\."
        )
        await _safe_edit(query, text, reply_markup=_price_kb(current))

    elif data.startswith("mu_setprice_"):
        if cfg is None:
            await _safe_answer(query, "⚠️ Нет слота", show_alert=True)
            return
        try:
            new_price = float(data.split("_")[2])
            cfg.max_fok_price = new_price
            if cfg.tracker:
                cfg.tracker.notify(f"🔒 Фильтр цены: < ${new_price:.2f}")
        except (ValueError, IndexError):
            return
        text = (
            "🔒 *ФИЛЬТР ЦЕНЫ ОБНОВЛЁН*\n\n"
            f"Входим если цена `< {esc(f'${new_price:.2f}')}`"
        )
        await _safe_edit(query, text, reply_markup=_price_kb(new_price))

    elif data == "mu_stake_menu":
        if cfg is None:
            await _safe_edit(query, "⚠️ У вас нет торгового слота\\.", reply_markup=_back_kb())
            return
        cur  = cfg.stake
        text = (
            "💵 *СТАВКА*\n\n"
            f"Текущая: `{esc(f'${cur:.2f}')}`\n\n"
            "Выбери сумму:"
        )
        await _safe_edit(query, text, reply_markup=_stake_kb(cur))

    elif data.startswith("mu_setstake_"):
        if cfg is None:
            await _safe_answer(query, "⚠️ Нет слота", show_alert=True)
            return
        try:
            new_val = float(data.split("_")[2])
        except (ValueError, IndexError):
            return
        cfg.stake = new_val
        if cfg.tracker:
            cfg.tracker.notify(f"💵 Ставка: ${new_val:.2f}")
        text = (
            f"✅ *Ставка обновлена*\n\n"
            f"💵 `{esc(f'${new_val:.2f}')}` за сделку"
        )
        await _safe_edit(query, text, reply_markup=_stake_kb(new_val))

    else:
        logger.warning(f"⚠️  Неизвестный callback: {data}")
        await _safe_answer(query, "⚠️ Неизвестное действие", show_alert=True)


# ── Список команд ─────────────────────────────────────────────────────────────

def get_bot_commands() -> list:
    return [
        BotCommand("start",     "🏠 Главное меню"),
        BotCommand("balance",   "💰 Балансы кошельков"),
        BotCommand("pnl",       "📊 PnL и статистика"),
        BotCommand("status",    "📈 Статус бота"),
        BotCommand("stop",      "🛑 Остановить торговлю"),
        BotCommand("resume",    "▶️  Возобновить торговлю"),
        BotCommand("stake",     "💵 Изменить ставку ($)"),
        BotCommand("price",     "🔒 Изменить фильтр цены"),
        BotCommand("help",      "❓ Помощь"),
        BotCommand("adminmenu", "👑 Панель администратора"),
    ]