#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
bot_handlers.py — POLY-LOX v4.2

ИСПРАВЛЕНИЯ:
  ✅ BUG 1 (CRITICAL): docs_command — символ '>' экранирован как '\\>' в MarkdownV2
  ✅ BUG 2 (MEDIUM):   pnl_command + callback "pnl" — parse_mode явно "Markdown" (v1)
                        format_stats() использует Markdown v1 (*bold*, _italic_)
                        Оба места согласованы и прокомментированы
  ✅ BUG 3 (LOW):      esc() — убран дублирующий `import re` внутри функции
  - Только режим AMOUNT (сумма в USDC)
  - amount = stake_amount всегда (тратим ровно ставку)
  - После покупки — лимитный SELL @ 0.99 (авто-клейм)
"""

import logging
import re
import asyncio
from datetime import datetime
from telegram import Update, BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Message
from telegram.ext import ContextTypes
from telegram.error import TelegramError, BadRequest
from config import MIN_STAKE, MAX_STAKE, ALLOWED_USERS

logger = logging.getLogger(__name__)


def esc(text: str) -> str:
    """Экранирует все спецсимволы MarkdownV2, включая '=' и '>'."""
    # BUG 3 FIX: убран дублирующий `import re` — модуль уже импортирован выше
    return re.sub(r'([_*\[\]()~`>#+\-=|{}.!\\<>])', r'\\\1', str(text))


def _check_access(update: Update) -> bool:
    if not ALLOWED_USERS:
        return True
    uid = update.effective_user.id if update.effective_user else None
    return uid in ALLOWED_USERS


async def _deny(update: Update):
    text = "⛔ Доступ запрещён"
    try:
        if update.callback_query:
            await update.callback_query.answer(text, show_alert=True)
        elif update.message:
            msg = await update.message.reply_text(text)
            asyncio.create_task(_auto_delete(msg, 3))
    except Exception:
        pass


def require_access(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, **kwargs):
        try:
            if not _check_access(update):
                await _deny(update)
                return
            return await func(update, context, **kwargs)
        except Exception as e:
            logger.error(f"❌ {func.__name__}: {e}", exc_info=True)
    wrapper.__name__ = func.__name__
    return wrapper


# ── Module-level globals ──────────────────────────────────────────────────────
trader       = None
stake_amount = 2.5
tracker      = None


def set_trader(instance):
    global trader
    trader = instance


def set_stake_amount(amount: float):
    global stake_amount
    stake_amount = amount


def set_tracker(t):
    global tracker
    tracker = t


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _auto_delete(message: Message, delay: int = 5):
    await asyncio.sleep(delay)
    try:
        await message.delete()
    except TelegramError:
        pass


async def _safe_edit(query, text: str, parse_mode: str = "MarkdownV2",
                     reply_markup=None, **kwargs):
    try:
        await query.edit_message_text(
            text, parse_mode=parse_mode, reply_markup=reply_markup,
            disable_web_page_preview=True, **kwargs,
        )
    except BadRequest as e:
        if "Message is not modified" in str(e):
            try:
                await query.answer("✅ Данные актуальны")
            except Exception:
                pass
        else:
            raise


async def _safe_answer(query, text: str = "", show_alert: bool = False):
    try:
        await query.answer(text, show_alert=show_alert)
    except Exception:
        pass


# ── Keyboards ─────────────────────────────────────────────────────────────────

def _main_keyboard() -> InlineKeyboardMarkup:
    import signal_processor as sp
    cur_price = sp.get_max_price()
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💰 Баланс",    callback_data="balance"),
            InlineKeyboardButton("📊 PnL",        callback_data="pnl"),
        ],
        [
            InlineKeyboardButton("📈 Статус",     callback_data="status"),
            InlineKeyboardButton("💵 Ставка",     callback_data="stake_menu"),
        ],
        [
            InlineKeyboardButton("🛑 СТОП",       callback_data="stop"),
            InlineKeyboardButton("▶️ Старт",       callback_data="resume"),
        ],
        [
            InlineKeyboardButton(
                f"🔒 Цена <{cur_price:.2f}", callback_data="price_filter"
            ),
            InlineKeyboardButton("📖 Инструкция", callback_data="docs"),
        ],
    ])


def _back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("⬅️ Назад", callback_data="main_menu"),
    ]])


def _back_refresh_keyboard(cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔄 Обновить", callback_data=cb),
        InlineKeyboardButton("⬅️ Назад",    callback_data="main_menu"),
    ]])


def _price_keyboard(current: float) -> InlineKeyboardMarkup:
    def _btn(p: float):
        mark = "✅ " if abs(p - current) < 0.001 else ""
        return InlineKeyboardButton(f"{mark}{p:.2f}", callback_data=f"setprice_{p:.2f}")
    return InlineKeyboardMarkup([
        [_btn(0.50), _btn(0.60), _btn(0.70), _btn(0.80)],
        [_btn(0.85), _btn(0.90), _btn(0.95), _btn(0.99)],
        [InlineKeyboardButton("⬅️ Назад", callback_data="main_menu")],
    ])


def _stake_keyboard(current: float) -> InlineKeyboardMarkup:
    """Клавиатура выбора суммы ставки в USDC."""
    presets = [1.0, 2.0, 5.0, 10.0, 25.0, 50.0, 100.0, 250.0]

    def _btn(v: float):
        mark  = "✅" if abs(v - current) < 0.01 else ""
        label = f"{mark}${v:.0f}" if v >= 1 else f"{mark}${v:.2f}"
        return InlineKeyboardButton(label, callback_data=f"setstake_{v}")

    rows, row = [], []
    for v in presets:
        row.append(_btn(v))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(
        "✏️ Ввести вручную (/stake)", callback_data="stake_manual_hint"
    )])
    rows.append([InlineKeyboardButton("⬅️ Назад", callback_data="main_menu")])
    return InlineKeyboardMarkup(rows)


# ── Bot commands list ─────────────────────────────────────────────────────────

def get_bot_commands() -> list:
    return [
        BotCommand("start",     "🏠 Главное меню"),
        BotCommand("balance",   "💰 Балансы кошельков"),
        BotCommand("pnl",       "📊 PnL и статистика"),
        BotCommand("status",    "📈 Статус бота"),
        BotCommand("stop",      "🛑 Остановить торговлю"),
        BotCommand("resume",    "▶️  Возобновить торговлю"),
        BotCommand("stake",     "💵 Установить ставку ($)"),
        BotCommand("price",     "🔒 Фильтр цены входа"),
        BotCommand("setprice",  "🔒 Установить макс. цену"),
        BotCommand("approve",   "✅ Апрув USDC"),
        BotCommand("allowance", "🔍 Проверить allowance"),
        BotCommand("docs",      "📖 Документация"),
        BotCommand("help",      "❓ Помощь"),
    ]


# ── Main menu render ──────────────────────────────────────────────────────────

async def _render_main_menu(message: Message, context=None):
    if not trader:
        await message.reply_text("❌ Трейдер не инициализирован")
        return None

    import signal_processor as sp
    status  = sp.get_status()
    trading_s = "✅ Активна" if status["trading_enabled"] else "🛑 ОСТАНОВЛЕНА"
    stake_v   = status["stake_amount"]
    max_p_v   = status.get("max_entry_price", 0.99)

    eoa_s   = esc(trader.eoa_address[:10])
    prx_s   = esc(trader.funder_address[:10])
    max_p_s = esc(f"${max_p_v:.2f}")

    example_price = 0.70
    example_shares = stake_v / example_price
    example_s = esc(f"${stake_v:.2f} / $0.70 = {example_shares:.2f}sh")

    open_info = ""
    if tracker:
        s = tracker.get_stats()
        if s["open"] > 0:
            oa        = esc(f"${s['open_amount']:.2f}")
            open_info = f"\n🟡 *В игре:* `{oa}` \\({s['open']} сделок\\)"

    text = (
        "🤖 *POLY\\-LOX TRADING BOT*\n\n"
        f"🔄 *Торговля:* {esc(trading_s)}\n"
        f"💵 *Ставка:* `{esc(f'${stake_v:.2f}')}`\n"
        f"🔒 *Макс\\.цена:* `{max_p_s}`\n"
        f"📐 *Пример:* `{example_s}`\n"
        f"👛 *EOA:* `{eoa_s}…`\n"
        f"🔑 *PROXY:* `{prx_s}…`"
        f"{open_info}"
    )
    return text, _main_keyboard()


@require_access
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    result = await _render_main_menu(update.message, context)
    if result:
        text, kb = result
        await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)


# ── /price, /setprice ─────────────────────────────────────────────────────────

@require_access
async def price_filter_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    _from_callback: bool = False,
):
    import signal_processor as sp
    args = context.args if hasattr(context, "args") and context.args else []

    if args:
        try:
            new_price = float(args[0])
            if not (0.01 <= new_price <= 0.99):
                msg = await update.message.reply_text(
                    "❌ Цена от `0\\.01` до `0\\.99`", parse_mode="MarkdownV2"
                )
                asyncio.create_task(_auto_delete(msg, 5))
                return
            sp.set_max_price(new_price)
            text = f"✅ *Фильтр цены обновлён*\n\nВходим если цена `< {esc(f'{new_price:.2f}')}`"
            kb   = _price_keyboard(new_price)
            if update.callback_query and not _from_callback:
                await _safe_edit(update.callback_query, text, reply_markup=kb)
            elif update.message:
                await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)
            if tracker:
                tracker.notify(f"🔒 Фильтр цены: вход при цене < ${new_price:.2f}")
            return
        except ValueError:
            pass

    current = sp.get_max_price()
    text    = (
        "🔒 *ФИЛЬТР ЦЕНЫ ВХОДА*\n\n"
        f"Текущий лимит: `{esc(f'${current:.2f}')}`\n\n"
        "Бот не открывает сделки если цена токена\n"
        "превышает этот лимит\\.\n\n"
        "Выбери ниже или введи: `/setprice 0\\.70`"
    )
    if update.callback_query:
        await _safe_edit(update.callback_query, text, reply_markup=_price_keyboard(current))
    else:
        await update.message.reply_text(
            text, parse_mode="MarkdownV2", reply_markup=_price_keyboard(current)
        )


# ── /pnl ──────────────────────────────────────────────────────────────────────

@require_access
async def pnl_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not tracker:
        await update.message.reply_text("❌ Трекер не инициализирован")
        return
    try:
        text = tracker.format_stats()
        now  = datetime.utcnow().strftime('%H:%M:%S')
        text += f"\n\n⏰ `{now} UTC`"
        # BUG 2 FIX: parse_mode="Markdown" (v1) — намеренно.
        # format_stats() генерирует Markdown v1 (*bold*, _italic_, `code`).
        # Использование MarkdownV2 здесь сломает отображение статистики.
        await update.message.reply_text(
            text,
            parse_mode="Markdown",
            reply_markup=_back_refresh_keyboard("pnl"),
        )
    except Exception as e:
        logger.error(f"❌ pnl_command: {e}", exc_info=True)
        await update.message.reply_text(f"❌ Ошибка: {str(e)[:200]}")


# ── /stop & /resume ───────────────────────────────────────────────────────────

@require_access
async def stop_trading(update: Update, context: ContextTypes.DEFAULT_TYPE):
    import signal_processor as sp
    sp.disable_trading()
    text = (
        "🛑 *ТОРГОВЛЯ ОСТАНОВЛЕНА*\n\n"
        "Бот не открывает новые сделки\\.\n"
        "Нажми *▶️ Старт* чтобы возобновить\\."
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("▶️ Возобновить", callback_data="resume"),
        InlineKeyboardButton("⬅️ Назад",       callback_data="main_menu"),
    ]])
    if update.callback_query:
        await _safe_answer(update.callback_query, "🛑 Остановлено")
        await _safe_edit(update.callback_query, text, reply_markup=kb)
    else:
        await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)
    if tracker:
        tracker.notify("🛑 *Торговля остановлена вручную*")


@require_access
async def resume_trading(update: Update, context: ContextTypes.DEFAULT_TYPE):
    import signal_processor as sp
    sp.enable_trading()
    text = "▶️ *ТОРГОВЛЯ ВОЗОБНОВЛЕНА*\n\nБот снова открывает сделки по сигналам\\."
    kb   = InlineKeyboardMarkup([[
        InlineKeyboardButton("🛑 СТОП",  callback_data="stop"),
        InlineKeyboardButton("⬅️ Назад", callback_data="main_menu"),
    ]])
    if update.callback_query:
        await _safe_answer(update.callback_query, "▶️ Возобновлено")
        await _safe_edit(update.callback_query, text, reply_markup=kb)
    else:
        await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)
    if tracker:
        tracker.notify("▶️ *Торговля возобновлена*")


# ── /balance ──────────────────────────────────────────────────────────────────

async def _render_balance() -> str:
    if not trader:
        return "❌ Трейдер не инициализирован"

    usdc      = trader.get_usdc_balance()
    matic     = trader.get_matic_balance()
    allowance = trader.check_allowance() / 10**6

    usdc_v  = f"${usdc:.2f}"  if usdc  >= 0 else "⚠️ RPC error"
    matic_v = f"{matic:.4f}"  if matic >= 0 else "⚠️ RPC error"
    allow_v = "∞" if allowance > 1_000_000 else f"${allowance:.2f}"

    proxy_s = f"{trader.funder_address[:10]}…{trader.funder_address[-4:]}"
    eoa_s   = f"{trader.eoa_address[:10]}…{trader.eoa_address[-4:]}"

    text = (
        "💰 *БАЛАНСЫ*\n\n"
        "🔑 *PROXY \\(USDC\\):*\n"
        f"  `{esc(proxy_s)}`\n"
        f"  USDC: *{esc(usdc_v)}*\n"
        f"  Allowance: *{esc(allow_v)}*\n\n"
        "⛽ *EOA \\(газ\\):*\n"
        f"  `{esc(eoa_s)}`\n"
        f"  MATIC: *{esc(matic_v)}*"
    )

    if usdc >= 0 and matic >= 0:
        if matic < 0.01:
            text += "\n\n🚨 *КРИТИЧЕСКИ мало MATIC\\!*"
        elif matic < 0.05:
            text += "\n\n⚠️ Мало MATIC — пополни кошелёк"
        if usdc < 2.5:
            text += "\n\n⚠️ Мало USDC для сделок"

    if tracker:
        s = tracker.get_stats()
        if s["open"] > 0:
            oa    = esc(f"${s['open_amount']:.2f}")
            text += f"\n\n🟡 *В игре:* `{oa}` \\({s['open']} позиций\\)"

    text += f"\n\n⏰ `{esc(datetime.utcnow().strftime('%H:%M:%S'))} UTC`"
    return text


@require_access
async def balance_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.callback_query:
        await _safe_answer(update.callback_query)
        try:
            msg = await update.callback_query.message.edit_text(
                "🔄 Получаю балансы…", reply_markup=None
            )
        except BadRequest:
            msg = update.callback_query.message
    else:
        msg = await update.message.reply_text("🔄 Получаю балансы…")
    try:
        text = await _render_balance()
        await msg.edit_text(
            text, parse_mode="MarkdownV2",
            reply_markup=_back_refresh_keyboard("balance"),
            disable_web_page_preview=True,
        )
    except Exception as e:
        try:
            await msg.edit_text(f"❌ Ошибка: {str(e)[:200]}", reply_markup=_back_keyboard())
        except Exception:
            pass


# ── /approve, /allowance ──────────────────────────────────────────────────────

@require_access
async def approve_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not trader:
        await update.message.reply_text("❌ Трейдер не инициализирован")
        return
    msg = await update.message.reply_text("🔄 Апрувлю USDC…")
    try:
        tx_hash = trader.approve_neg_risk()
        if tx_hash is None:
            text = "❌ Ошибка апрува\\. Проверь MATIC\\."
        elif tx_hash.hex() == "0x" + "0" * 64:
            text = "✅ Allowance уже достаточен"
        else:
            link = f"https://polygonscan.com/tx/{tx_hash.hex()}"
            text = f"✅ *USDC APPROVED*\n🔗 [TX]({link})"
        await msg.edit_text(
            text, parse_mode="MarkdownV2",
            disable_web_page_preview=True, reply_markup=_back_keyboard()
        )
    except Exception as e:
        await msg.edit_text(f"❌ Ошибка: {str(e)[:200]}", reply_markup=_back_keyboard())


@require_access
async def allowance_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not trader:
        await update.message.reply_text("❌ Трейдер не инициализирован")
        return
    try:
        raw = trader.check_allowance()
        val = raw / 10**6
        if val > 1_000_000:
            text = "✅ *Allowance:* ∞ \\(максимальный\\)"
        else:
            text = f"🔍 *Allowance:* `{esc(f'${val:.2f}')}`"
        text += "\n\nЕсли мал — используй /approve"
        await update.message.reply_text(
            text, parse_mode="MarkdownV2", reply_markup=_back_keyboard()
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {str(e)[:200]}")


# ── /stake ────────────────────────────────────────────────────────────────────

@require_access
async def set_stake(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global stake_amount

    if not context.args:
        cur = stake_amount
        ex1_shares = cur / 0.70
        ex2_shares = cur / 0.80
        await update.message.reply_text(
            f"💵 *СТАВКА*\n\n"
            f"Текущая: `{esc(f'${cur:.2f}')}`\n\n"
            f"Shares рассчитываются автоматически:\n"
            f"`size = ставка / цена` \\(дробные\\)\n\n"
            f"Пример 1: ставка `{esc(f'${cur:.2f}')}`, цена `$0\\.70`\n"
            f"→ `{esc(f'{cur:.2f}')} / 0\\.70 = {esc(f'{ex1_shares:.4f}')} shares`\n\n"
            f"Пример 2: ставка `{esc(f'${cur:.2f}')}`, цена `$0\\.80`\n"
            f"→ `{esc(f'{cur:.2f}')} / 0\\.80 = {esc(f'{ex2_shares:.4f}')} shares`\n\n"
            f"Мин: `{esc(f'${MIN_STAKE}')}` Макс: `{esc(f'${MAX_STAKE}')}`\n\n"
            "Выбери ниже или введи `/stake 5`:",
            parse_mode="MarkdownV2",
            reply_markup=_stake_keyboard(cur),
        )
        return

    try:
        new_stake = float(context.args[0])
    except ValueError:
        msg = await update.message.reply_text(
            "❌ Неверный формат\\. Пример: `/stake 5`", parse_mode="MarkdownV2"
        )
        asyncio.create_task(_auto_delete(msg, 5))
        return

    if new_stake < MIN_STAKE:
        msg = await update.message.reply_text(
            f"❌ Минимум: `{esc(f'${MIN_STAKE}')}`", parse_mode="MarkdownV2"
        )
        asyncio.create_task(_auto_delete(msg, 5))
        return

    if new_stake > MAX_STAKE:
        msg = await update.message.reply_text(
            f"❌ Максимум: `{esc(f'${MAX_STAKE}')}`", parse_mode="MarkdownV2"
        )
        asyncio.create_task(_auto_delete(msg, 5))
        return

    stake_amount = new_stake
    context.user_data["stake"] = new_stake

    import signal_processor as sp
    sp.set_stake(new_stake)

    ex_shares = new_stake / 0.70
    msg = await update.message.reply_text(
        f"✅ *Ставка обновлена*\n\n"
        f"💵 `{esc(f'${stake_amount:.2f}')}` за сделку\n\n"
        f"Пример: `{esc(f'${new_stake:.2f}')} / $0\\.70 = {esc(f'{ex_shares:.4f}')} shares`",
        parse_mode="MarkdownV2", reply_markup=_back_keyboard(),
    )
    asyncio.create_task(_auto_delete(msg, 10))
    if tracker:
        tracker.notify(f"💵 Ставка: ${new_stake:.2f} за сделку")


# ── /status ───────────────────────────────────────────────────────────────────

async def _render_status() -> str:
    import signal_processor as sp

    status  = sp.get_status()
    te      = "✅" if status["trading_enabled"] else "🛑"
    ts      = "Активна" if status["trading_enabled"] else "ОСТАНОВЛЕНА"
    max_p_s = esc(f"${status.get('max_entry_price', 0.99):.2f}")
    stake_v = status["stake_amount"]

    usdc    = trader.get_usdc_balance()  if trader else -1
    matic   = trader.get_matic_balance() if trader else -1
    usdc_s  = esc(f"${usdc:.2f}"  if usdc  >= 0 else "⚠️ RPC error")
    matic_s = esc(f"{matic:.4f}"  if matic >= 0 else "⚠️ RPC error")

    ex_shares = stake_v / 0.70
    formula_s = esc(f"${stake_v:.2f} / $0.70 = {ex_shares:.4f}sh")

    open_info = ""
    pnl_info  = ""
    if tracker:
        s = tracker.get_stats()
        if s["open"] > 0:
            oa        = esc(f"${s['open_amount']:.2f}")
            open_info = f"\n🟡 *В игре:* `{oa}` \\({s['open']} сделок\\)"
        if s["closed"] > 0:
            p        = s["total_pnl"]
            sign     = "\\+" if p >= 0 else ""
            pnl_info = f"\n💹 *Итого PnL:* `{esc(f'{sign}${p:.2f}')}`"

    now_s = esc(datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"))
    return (
        "📈 *СТАТУС POLY\\-LOX*\n\n"
        f"{te} *Торговля:* `{esc(ts)}`\n"
        f"💵 *Ставка:* `{esc(f'${stake_v:.2f}')}`\n"
        f"📐 *Пример:* `{formula_s}`\n"
        f"🔒 *Макс\\. цена:* `{max_p_s}`\n"
        f"💰 *USDC:* `{usdc_s}`\n"
        f"⛽ *MATIC:* `{matic_s}`\n"
        f"📨 *Сигналов:* `{status['processed']}`\n"
        f"📂 *Маркетов:* `{status['traded_markets']}`"
        f"{open_info}"
        f"{pnl_info}\n\n"
        f"⏰ `{now_s}`"
    )


@require_access
async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🛑 СТОП",        callback_data="stop"),
            InlineKeyboardButton("▶️ Старт",        callback_data="resume"),
        ],
        [
            InlineKeyboardButton("🔒 Фильтр цены", callback_data="price_filter"),
            InlineKeyboardButton("🔄 Обновить",     callback_data="status"),
        ],
        [InlineKeyboardButton("⬅️ Назад",          callback_data="main_menu")],
    ])
    if update.callback_query:
        await _safe_answer(update.callback_query)
        text = await _render_status()
        await _safe_edit(update.callback_query, text, reply_markup=kb)
    else:
        text = await _render_status()
        await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=kb)


# ── /docs ─────────────────────────────────────────────────────────────────────

@require_access
async def docs_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # BUG 1 FIX: был голый символ '>' в строке с setprice — Telegram BadRequest.
    # MarkdownV2 требует экранировать '>' как '\>'.
    # Исправлено: '\\>' в строке Python = '\>' в отправляемом тексте.
    text = (
        "📖 *ДОКУМЕНТАЦИЯ POLY\\-LOX*\n\n"
        "━━━━━━━━━━━━━━━━\n"
        "*🏠 ГЛАВНОЕ МЕНЮ*\n"
        "━━━━━━━━━━━━━━━━\n"
        "• 💰 *Баланс* — USDC и MATIC кошельков\n"
        "• 📊 *PnL* — статистика прибыли и убытков\n"
        "• 📈 *Статус* — состояние бота\n"
        "• 💵 *Ставка* — сумма в USDC за сделку\n"
        "• 🛑 *СТОП* — пауза торговли\n"
        "• ▶️ *Старт* — возобновить торговлю\n"
        "• 🔒 *Фильтр цены* — макс\\. цена входа\n\n"
        "━━━━━━━━━━━━━━━━\n"
        "*💵 СТАВКА И РАСЧЁТ SHARES*\n"
        "━━━━━━━━━━━━━━━━\n"
        "Ставка — фиксированная сумма в USDC\\.\n"
        "Shares рассчитываются *автоматически* \\(дробные\\):\n\n"
        "`size = ставка / цена токена`\n\n"
        "Пример 1: ставка `$1`, цена `$0\\.70`\n"
        "→ `1 / 0\\.70 = 1\\.4286 shares`\n\n"
        "Пример 2: ставка `$10`, цена `$0\\.30`\n"
        "→ `10 / 0\\.30 = 33\\.33 shares`\n\n"
        "Тратится *ровно* сумма ставки вне зависимости от цены\\.\n\n"
        "━━━━━━━━━━━━━━━━\n"
        "*🔒 ФИЛЬТР ЦЕНЫ*\n"
        "━━━━━━━━━━━━━━━━\n"
        "Бот входит только если цена *ниже* лимита\\.\n"
        "По умолчанию: `$0\\.99` \\(практически без фильтра\\)\n"
        "  `/setprice 0.70` \\> не входим если цена \\> `$0\\.70`\n\n"  # ← ИСПРАВЛЕНО
        "━━━━━━━━━━━━━━━━\n"
        "*✅ АВТО\\-КЛЕЙМ*\n"
        "━━━━━━━━━━━━━━━━\n"
        "После каждой покупки бот автоматически\n"
        "выставляет лимитный SELL ордер @ `$0\\.99`\\.\n"
        "При выигрыше — ордер исполняется сам\\!"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ Назад", callback_data="main_menu")],
    ])
    if update.callback_query:
        await _safe_answer(update.callback_query)
        await _safe_edit(update.callback_query, text, reply_markup=kb)
    else:
        await update.message.reply_text(
            text, parse_mode="MarkdownV2", reply_markup=kb,
            disable_web_page_preview=True,
        )


# ── /help ─────────────────────────────────────────────────────────────────────

@require_access
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "❓ *ПОМОЩЬ POLY\\-LOX*\n\n"
        "*Основные:*\n"
        "• /start — 🏠 главное меню\n"
        "• /balance — 💰 балансы\n"
        "• /pnl — 📊 статистика\n"
        "• /status — 📈 статус бота\n"
        "• /docs — 📖 документация\n\n"
        "*Управление торговлей:*\n"
        "• /stop — 🛑 остановить\n"
        "• /resume — ▶️ возобновить\n\n"
        "*Ставка:*\n"
        "• /stake \\[сумма\\] — 💵 ставка в \\$\n"
        "  `size = ставка / цена` \\(дробные shares\\)\n\n"
        "*Фильтр цены:*\n"
        "• /price — текущий лимит\n"
        "• /setprice \\[цена\\] — установить\n\n"
        "*Кошелёк:*\n"
        "• /approve — ✅ апрув USDC\n"
        "• /allowance — 🔍 проверить лимит\n\n"
        "✅ *Авто\\-клейм*: после покупки бот\n"
        "ставит SELL @ `$0\\.99` автоматически"
    )
    await update.message.reply_text(
        text, parse_mode="MarkdownV2",
        reply_markup=_back_keyboard(),
        disable_web_page_preview=True,
    )


# ── Callback handler ──────────────────────────────────────────────────────────

@require_access
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global stake_amount

    query = update.callback_query
    data  = query.data

    await _safe_answer(query)

    if data == "main_menu":
        result = await _render_main_menu(query.message, context)
        if result:
            text, kb = result
            await _safe_edit(query, text, reply_markup=kb)

    elif data == "balance":
        try:
            await query.edit_message_text("🔄 Получаю балансы…", reply_markup=None)
        except BadRequest:
            pass
        text = await _render_balance()
        await _safe_edit(query, text, reply_markup=_back_refresh_keyboard("balance"))

    elif data == "pnl":
        if not tracker:
            await _safe_edit(query, "❌ Трекер не инициализирован",
                             reply_markup=_back_keyboard())
            return
        try:
            raw  = tracker.format_stats()
            now  = datetime.utcnow().strftime("%H:%M:%S")
            text = raw + f"\n\n⏰ `{now} UTC`"
            # BUG 2 FIX: parse_mode="Markdown" (v1) — намеренно.
            # format_stats() генерирует Markdown v1 (*bold*, _italic_, `code`).
            await _safe_edit(
                query, text,
                parse_mode="Markdown",
                reply_markup=_back_refresh_keyboard("pnl"),
            )
        except Exception as e:
            await _safe_edit(query, f"❌ Ошибка: {str(e)[:200]}",
                             reply_markup=_back_keyboard())

    elif data == "status":
        text = await _render_status()
        kb   = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🛑 СТОП",        callback_data="stop"),
                InlineKeyboardButton("▶️ Старт",        callback_data="resume"),
            ],
            [
                InlineKeyboardButton("🔒 Фильтр цены", callback_data="price_filter"),
                InlineKeyboardButton("🔄 Обновить",     callback_data="status"),
            ],
            [InlineKeyboardButton("⬅️ Назад",          callback_data="main_menu")],
        ])
        await _safe_edit(query, text, reply_markup=kb)

    elif data == "stop":
        await stop_trading(update, context)

    elif data == "resume":
        await resume_trading(update, context)

    elif data == "price_filter":
        await price_filter_command(update, context, _from_callback=True)

    elif data == "docs":
        await docs_command(update, context)

    elif data.startswith("setprice_"):
        import signal_processor as sp
        try:
            new_price = float(data.split("_")[1])
            sp.set_max_price(new_price)
            if tracker:
                tracker.notify(f"🔒 Фильтр цены: вход при цене < ${new_price:.2f}")
        except (ValueError, IndexError):
            return
        current = sp.get_max_price()
        text    = (
            "🔒 *ФИЛЬТР ЦЕНЫ ОБНОВЛЁН*\n\n"
            f"Входим если цена `< {esc(f'${current:.2f}')}`\n\n"
            "Нажми кнопку чтобы изменить:"
        )
        await _safe_edit(query, text, reply_markup=_price_keyboard(current))

    elif data == "stake_menu":
        ex_shares = stake_amount / 0.70
        text = (
            "💵 *СТАВКА*\n\n"
            f"Текущая: `{esc(f'${stake_amount:.2f}')}`\n\n"
            "Shares рассчитываются *автоматически* \\(дробные\\):\n"
            "`size = ставка / цена`\n\n"
            f"Пример: `{esc(f'${stake_amount:.2f}')} / $0\\.70 = {esc(f'{ex_shares:.4f}')} shares`\n\n"
            "Выбери сумму:"
        )
        await _safe_edit(query, text, reply_markup=_stake_keyboard(stake_amount))

    elif data.startswith("setstake_"):
        import signal_processor as sp
        try:
            new_val = float(data.split("_")[1])
        except (ValueError, IndexError):
            return
        stake_amount = new_val
        sp.set_stake(new_val)
        if tracker:
            tracker.notify(f"💵 Ставка: ${new_val:.2f} за сделку")
        ex_shares = new_val / 0.70
        text = (
            f"✅ *Ставка обновлена*\n\n"
            f"💵 `{esc(f'${new_val:.2f}')}` за сделку\n\n"
            f"Пример: `{esc(f'${new_val:.2f}')} / $0\\.70 = {esc(f'{ex_shares:.4f}')} shares`\n\n"
            "Изменить:"
        )
        await _safe_edit(query, text, reply_markup=_stake_keyboard(new_val))

    elif data == "stake_manual_hint":
        await _safe_answer(query, "Введи: /stake [сумма]  например: /stake 5",
                          show_alert=True)

    else:
        logger.warning(f"⚠️  Неизвестный callback: {data}")
        await _safe_answer(query, "⚠️ Неизвестное действие", show_alert=True)