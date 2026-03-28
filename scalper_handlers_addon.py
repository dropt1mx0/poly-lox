#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# ╔══════════════════════════════════════════════════════════════════╗
# ║  ДОБАВИТЬ В bot_handlers.py — команды управления скальпером      ║
# ║                                                                  ║
# ║  1. В get_bot_commands() добавить:                               ║
# ║     BotCommand("scalper",      "🎯 Запустить скальпер"),         ║
# ║     BotCommand("scalper_stop", "⏹️ Остановить скальпер"),        ║
# ║                                                                  ║
# ║  2. Добавить эти функции в конец файла                           ║
# ║                                                                  ║
# ║  3. В _main_keyboard() добавить кнопку:                          ║
# ║     [InlineKeyboardButton("🎯 Скальпер", callback_data="scalper_status")],  ║
# ╚══════════════════════════════════════════════════════════════════╝

# ── /scalper — запуск скальпера ───────────────────────────────────────────────

@require_access
async def scalper_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Запускает скальпинг стратегию."""
    import scalper as sc

    if sc.is_running():
        await update.message.reply_text(
            "🎯 *Скальпер уже запущен*\n\n"
            "Используй /scalper\\_stop чтобы остановить",
            parse_mode="MarkdownV2",
            reply_markup=_back_keyboard(),
        )
        return

    if not trader:
        await update.message.reply_text("❌ Трейдер не инициализирован")
        return

    # Параметры из аргументов: /scalper [stake] [entry_max] [tp_percent]
    scalp_stake      = stake_amount
    entry_max        = sc.ENTRY_PRICE_MAX
    tp_mult          = sc.TAKE_PROFIT_MULT

    if context.args:
        try:
            scalp_stake = float(context.args[0])
        except ValueError:
            pass
    if len(context.args) > 1:
        try:
            entry_max = float(context.args[1])
            sc.ENTRY_PRICE_MAX = entry_max
        except ValueError:
            pass
    if len(context.args) > 2:
        try:
            tp_mult = 1 + float(context.args[2]) / 100
            sc.TAKE_PROFIT_MULT = tp_mult
        except ValueError:
            pass

    # Запускаем скальпер в asyncio
    notify_fn = tracker.notify if tracker else None

    async def _run():
        await sc.run_scalper(
            trader    = trader,
            stake     = scalp_stake,
            notify_fn = notify_fn,
        )

    # Создаём задачу в текущем loop
    loop = asyncio.get_event_loop()
    task = loop.create_task(_run())
    context.application.bot_data["scalper_task"] = task

    text = (
        "🎯 *СКАЛЬПЕР ЗАПУЩЕН*\n\n"
        f"💵 Ставка: `{esc(f'${scalp_stake:.2f}')}`\n"
        f"📥 Вход при цене: `< {esc(f'${entry_max:.2f}')}`\n"
        f"🎯 Take\\-profit: `+{esc(f'{(tp_mult-1)*100:.0f}')}%`\n"
        f"⏱️ Сканирование: каждые `{sc.SCAN_INTERVAL}с`\n\n"
        "Используй /scalper\\_stop чтобы остановить\n\n"
        "*Параметры:*\n"
        "`/scalper [ставка] [макс цена] [TP%]`\n"
        "Пример: `/scalper 2.5 0.20 40`"
    )
    await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=_back_keyboard())
    logger.info(f"🎯 Скальпер запущен: stake=${scalp_stake} entry<${entry_max} TP=+{(tp_mult-1)*100:.0f}%")


@require_access
async def scalper_stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Останавливает скальпер."""
    import scalper as sc

    if not sc.is_running():
        await update.message.reply_text(
            "⏹️ Скальпер не запущен",
            reply_markup=_back_keyboard(),
        )
        return

    sc.scalper_running = False

    # Отменяем task если есть
    task = context.application.bot_data.get("scalper_task")
    if task and not task.done():
        task.cancel()

    stats = sc.get_stats()
    text = (
        "⏹️ *СКАЛЬПЕР ОСТАНОВЛЕН*\n\n"
        f"📊 Открытых позиций: `{stats['open']}`\n"
        f"✅ TP сработало: `{stats['won']}`\n"
        f"❌ Проигрышей: `{stats['lost']}`"
    )
    await update.message.reply_text(text, parse_mode="Markdown", reply_markup=_back_keyboard())


async def _render_scalper_status() -> str:
    """Статус скальпера для inline кнопки."""
    import scalper as sc

    running = sc.is_running()
    stats   = sc.get_stats()
    scalps  = sc.get_open_scalps()

    status_e = "✅ Активен" if running else "⏹️ Остановлен"

    lines = [
        "🎯 *СКАЛЬПЕР*\n",
        f"Статус: {status_e}",
        f"Открытых: `{stats['open']}`",
        f"TP сработало: `{stats['won']}`",
        f"Проигрышей: `{stats['lost']}`",
    ]

    if scalps:
        lines.append("\n*Открытые позиции:*")
        for key, s in list(scalps.items())[:3]:
            arrow = "▲" if s["direction"] == "UP" else "▼"
            lines.append(
                f"• `{s['asset']}` {arrow} вход `${s['entry_price']:.3f}` TP `${s['tp_price']:.3f}`"
            )

    if not running:
        lines.append(
            "\nЗапуск: `/scalper [ставка] [макс цена] [TP%]`\n"
            "Пример: `/scalper 2.5 0.20 40`"
        )

    return "\n".join(lines)