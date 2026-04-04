#!/bin/bash
# ╔══════════════════════════════════════════════════════════════════╗
# ║           POLY-LOX — СКРИПТ ЗАПУСКА                             ║
# ║  Запускает userbot_relay.py и multi_main.py в screen-сессиях    ║
# ╚══════════════════════════════════════════════════════════════════╝

set -euo pipefail

# ── Настройки ─────────────────────────────────────────────────────────────────
BOT_DIR="$(cd "$(dirname "$0")" && pwd)"   # Директория скрипта
VENV_DIR="$BOT_DIR/.venv"                  # Использование СКРЫТОГО окружения .venv
PYTHON="$VENV_DIR/bin/python"             # Путь к python внутри .venv

SCREEN_RELAY="polylox_relay"              
SCREEN_BOT="polylox_bot"                  

LOG_RELAY="$BOT_DIR/relay.log"
LOG_BOT="$BOT_DIR/poly_lox_multi.log"

# Цвета
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

# ── Функции ───────────────────────────────────────────────────────────────────

info()    { echo -e "${CYAN}[INFO]${NC}  $*"; }
ok()      { echo -e "${GREEN}[OK]${NC}    $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*"; }

check_deps() {
    info "Проверяю зависимости…"

    if ! command -v screen &>/dev/null; then
        error "screen не установлен. Установи: sudo apt install screen"
        exit 1
    fi

    # Проверка существования .venv
    if [ ! -d "$VENV_DIR" ]; then
        warn "Окружение .venv не найдено. Создаю..."
        python3 -m venv "$VENV_DIR"
        ok ".venv успешно создан"
    fi

    if [ ! -f "$PYTHON" ]; then
        error "Бинарный файл Python не найден в $VENV_DIR"
        exit 1
    fi

    if [ ! -f "$BOT_DIR/.env" ]; then
        warn "Файл .env не найден. Убедись, что настройки бота корректны."
    fi

    ok "Окружение настроено: $VENV_DIR"
}

install_deps() {
    info "Обновляю зависимости в .venv…"
    "$VENV_DIR/bin/pip" install --upgrade pip -q
    if [ -f "$BOT_DIR/requirements.txt" ]; then
        "$VENV_DIR/bin/pip" install -r "$BOT_DIR/requirements.txt" -q
        ok "Зависимости из requirements.txt установлены"
    else
        warn "requirements.txt не найден — пропускаю"
    fi
}

is_running() {
    screen -list | grep -q "$1" 2>/dev/null
}

start_relay() {
    if is_running "$SCREEN_RELAY"; then
        warn "userbot_relay уже запущен"
        return 0
    fi
    info "Запускаю relay через .venv..."
    screen -dmS "$SCREEN_RELAY" bash -c "
        cd '$BOT_DIR'
        echo \"\$(date) --- Старт relay ---\" >> '$LOG_RELAY'
        '$PYTHON' userbot_relay.py 2>&1 | tee -a '$LOG_RELAY'
    "
    sleep 2
}

start_bot() {
    if is_running "$SCREEN_BOT"; then
        warn "multi_main уже запущен"
        return 0
    fi
    info "Запускаю бота через .venv..."
    screen -dmS "$SCREEN_BOT" bash -c "
        cd '$BOT_DIR'
        echo \"\$(date) --- Старт bot ---\" >> '$LOG_BOT'
        '$PYTHON' multi_main.py 2>&1 | tee -a '$LOG_BOT'
    "
    sleep 2
}

stop_relay() {
    if is_running "$SCREEN_RELAY"; then
        screen -S "$SCREEN_RELAY" -X quit && ok "Relay остановлен"
    fi
}

stop_bot() {
    if is_running "$SCREEN_BOT"; then
        screen -S "$SCREEN_BOT" -X quit && ok "Бот остановлен"
    fi
}

# ── Точка входа ───────────────────────────────────────────────────────────────

CMD="${1:-start}"

case "$CMD" in
    start)
        check_deps
        start_relay
        start_bot
        ok "Запуск завершен. Используй './start.sh status' для проверки."
        ;;
    stop)
        stop_bot
        stop_relay
        ;;
    restart)
        $0 stop
        sleep 2
        $0 start
        ;;
    status)
        echo "-------------------------------------"
        is_running "$SCREEN_RELAY" && echo -e "Relay: ${GREEN}RUNNING${NC}" || echo -e "Relay: ${RED}STOPPED${NC}"
        is_running "$SCREEN_BOT"   && echo -e "Bot:   ${GREEN}RUNNING${NC}" || echo -e "Bot:   ${RED}STOPPED${NC}"
        echo "-------------------------------------"
        ;;
    install)
        check_deps
        install_deps
        ;;
    logs)
        tail -n 20 "$LOG_RELAY" "$LOG_BOT" 2>/dev/null || echo "Логи пока пусты."
        ;;
    *)
        echo "Использование: $0 {start|stop|restart|status|logs|install}"
        exit 1
        ;;
esac