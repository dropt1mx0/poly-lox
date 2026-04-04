#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
user_manager.py — POLY-LOX Multi-User v1.2

ИСПРАВЛЕНИЯ:
  ✅ BUG: _clean_env() — значения вида "2.5  # комментарий" парсились неверно
          dotenv оставляет inline-комментарии в значении, float() падал с ValueError
          Исправлено: strip + разбиение по ' #' перед float()
  ✅ BUG: USER_N_POLY_SECRET содержит '=' в base64 — не обрезать по '='
  ✅ BUG: Пустые слоты (TG_ID не заполнен) теперь молча пропускаются без WARNING
  ✅ Добавлен метод add_pending() / get_pending() для /adminmenu (заявки новых юзеров)

Загружает пользователей из .env слотов USER_1..USER_10.

Каждый слот содержит:
  USER_N_TG_ID              — Telegram user ID
  USER_N_PRIVATE_KEY        — приватный ключ EOA
  USER_N_FUNDER_ADDR        — адрес PROXY кошелька
  USER_N_POLY_KEY           — Polymarket API key
  USER_N_POLY_SECRET        — Polymarket API secret
  USER_N_POLY_PASS          — Polymarket API passphrase
  USER_N_STAKE              — ставка в USDC
  USER_N_MAX_FOK_PRICE      — макс. цена входа
  USER_N_MAX_SLIPPAGE       — макс. slippage
  USER_N_MIN_SHARES_LIMIT   — мин. shares для лимитного SELL
"""

import logging
import os
from dataclasses import dataclass, field
from typing import Optional, Dict, List
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

MAX_USERS = 10

_DEFAULT_STAKE            = 1.0
_DEFAULT_MAX_FOK_PRICE    = 0.99
_DEFAULT_MAX_SLIPPAGE     = 0.05
_DEFAULT_MIN_SHARES_LIMIT = 1.0


def _clean(val: str) -> str:
    """
    Убирает inline-комментарии dotenv вида:
      '2.5              # ставка в USDC за сделку'  →  '2.5'
      '0x1234abcd  # ключ'                          →  '0x1234abcd'

    ВАЖНО: не обрезаем по '=' чтобы не сломать base64 значения
    (POLY_SECRET заканчивается на '=')
    """
    val = val.strip()
    # Убираем всё после первого ' #' или '\t#' (inline-комментарий)
    for sep in (' #', '\t#'):
        idx = val.find(sep)
        if idx != -1:
            val = val[:idx].strip()
    return val


def _float_env(key: str, default: float) -> float:
    raw = os.getenv(key, "").strip()
    if not raw:
        return default
    val = _clean(raw)
    try:
        return float(val)
    except ValueError:
        logger.warning(f"⚠️  {key}={raw!r} → после очистки {val!r} — не число, используется {default}")
        return default


def _str_env(key: str, default: str = "") -> str:
    raw = os.getenv(key, "").strip()
    if not raw:
        return default
    return _clean(raw)


@dataclass
class UserConfig:
    # Идентификация
    slot:        int
    tg_id:       int

    # Учётные данные
    private_key: str
    funder_addr: str
    poly_key:    str
    poly_secret: str
    poly_pass:   str

    # Индивидуальные торговые параметры
    stake:            float = _DEFAULT_STAKE
    max_fok_price:    float = _DEFAULT_MAX_FOK_PRICE
    max_slippage:     float = _DEFAULT_MAX_SLIPPAGE
    min_shares_limit: float = _DEFAULT_MIN_SHARES_LIMIT

    # Runtime-флаг
    trading_enabled: bool = False

    # Торговые инстанции (заполняются при init_traders)
    trader:     object = field(default=None, repr=False)
    fok_helper: object = field(default=None, repr=False)
    tracker:    object = field(default=None, repr=False)

    @property
    def is_ready(self) -> bool:
        return self.trader is not None and self.fok_helper is not None

    def params_str(self) -> str:
        return (
            f"stake=${self.stake:.2f} "
            f"max_price=${self.max_fok_price:.2f} "
            f"slippage={self.max_slippage*100:.0f}% "
            f"min_shares={self.min_shares_limit:.2f}"
        )


@dataclass
class PendingRequest:
    """Заявка нового пользователя, которого нет в .env."""
    tg_id:      int
    username:   str
    first_name: str
    requested_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def load_users_from_env() -> Dict[int, UserConfig]:
    """
    Читает слоты USER_1..USER_10 из окружения.
    Возвращает dict: tg_id → UserConfig.
    Пустые слоты (без TG_ID) молча пропускаются.
    """
    users: Dict[int, UserConfig] = {}

    for n in range(1, MAX_USERS + 1):
        pfx = f"USER_{n}_"

        tg_raw = _str_env(f"{pfx}TG_ID")
        # Пустой слот — пропускаем молча (не засоряем лог)
        if not tg_raw:
            continue
        if not tg_raw.lstrip("-").isdigit():
            logger.warning(f"⚠️  Слот {n}: TG_ID не число: {tg_raw!r}")
            continue

        try:
            tg_id = int(tg_raw)
        except ValueError:
            logger.warning(f"⚠️  Слот {n}: TG_ID конвертация: {tg_raw!r}")
            continue

        private_key = _str_env(f"{pfx}PRIVATE_KEY")
        funder_addr = _str_env(f"{pfx}FUNDER_ADDR")
        poly_key    = _str_env(f"{pfx}POLY_KEY")
        poly_secret = _str_env(f"{pfx}POLY_SECRET")
        poly_pass   = _str_env(f"{pfx}POLY_PASS")

        missing = [
            k for k, v in {
                "PRIVATE_KEY": private_key,
                "FUNDER_ADDR": funder_addr,
                "POLY_KEY":    poly_key,
                "POLY_SECRET": poly_secret,
                "POLY_PASS":   poly_pass,
            }.items() if not v
        ]
        if missing:
            logger.warning(f"⚠️  Слот {n} tg_id={tg_id}: пропущены поля {missing} — слот пропущен")
            continue

        cfg = UserConfig(
            slot             = n,
            tg_id            = tg_id,
            private_key      = private_key,
            funder_addr      = funder_addr,
            poly_key         = poly_key,
            poly_secret      = poly_secret,
            poly_pass        = poly_pass,
            stake            = _float_env(f"{pfx}STAKE",            _DEFAULT_STAKE),
            max_fok_price    = _float_env(f"{pfx}MAX_FOK_PRICE",    _DEFAULT_MAX_FOK_PRICE),
            max_slippage     = _float_env(f"{pfx}MAX_SLIPPAGE",     _DEFAULT_MAX_SLIPPAGE),
            min_shares_limit = _float_env(f"{pfx}MIN_SHARES_LIMIT", _DEFAULT_MIN_SHARES_LIMIT),
        )
        users[tg_id] = cfg
        logger.info(f"✅ Слот {n}: tg_id={tg_id} {cfg.params_str()}")

    logger.info(f"📋 Загружено: {len(users)}/{MAX_USERS} пользователей")
    return users


class UserManager:

    def __init__(self):
        self._users: Dict[int, UserConfig]     = {}
        self._pending: Dict[int, PendingRequest] = {}  # заявки на доступ

    def load(self) -> "UserManager":
        self._users = load_users_from_env()
        return self

    def init_traders(
        self,
        polygon_rpc:  str,
        clob_api_url: str,
        tor_proxy:    str,
        bot_token:    str,
    ) -> "UserManager":
        from simple_trader import SimpleTrader
        from fok_helper    import FOKHelper
        from trade_tracker import TradeTracker

        for tg_id, cfg in self._users.items():
            logger.info(f"🔄 Слот {cfg.slot} tg_id={tg_id} | {cfg.params_str()}")
            try:
                trader = SimpleTrader(
                    private_key    = cfg.private_key,
                    rpc_url        = polygon_rpc,
                    funder_address = cfg.funder_addr,
                    clob_api_url   = clob_api_url,
                    api_key        = cfg.poly_key,
                    api_secret     = cfg.poly_secret,
                    api_passphrase = cfg.poly_pass,
                    tor_proxy      = tor_proxy,
                )
                fok_helper = FOKHelper(trader)
                tracker    = TradeTracker(
                    trader    = trader,
                    bot_token = bot_token,
                    chat_id   = str(tg_id),
                    tor_proxy = tor_proxy,
                )
                tracker.set_fok_helper(fok_helper)

                cfg.trader     = trader
                cfg.fok_helper = fok_helper
                cfg.tracker    = tracker

                logger.info(
                    f"✅ Слот {cfg.slot}: EOA={trader.eoa_address[:10]}… "
                    f"PROXY={trader.funder_address[:10]}…"
                )
            except Exception as e:
                logger.error(f"❌ Слот {cfg.slot} tg_id={tg_id}: {e}", exc_info=True)

        return self

    # ── Доступ к пользователям ────────────────────────────────────────────────

    def get(self, tg_id: int) -> Optional[UserConfig]:
        return self._users.get(tg_id)

    def is_registered(self, tg_id: int) -> bool:
        return tg_id in self._users

    def all_users(self) -> Dict[int, UserConfig]:
        return dict(self._users)

    def ready_users(self) -> Dict[int, UserConfig]:
        return {tid: cfg for tid, cfg in self._users.items() if cfg.is_ready}

    def count(self) -> int:
        return len(self._users)

    def ready_count(self) -> int:
        return len(self.ready_users())

    # ── Заявки на доступ (для /adminmenu) ────────────────────────────────────

    def add_pending(self, tg_id: int, username: str, first_name: str):
        """Сохраняет заявку пользователя, которого нет в .env."""
        if tg_id not in self._pending and tg_id not in self._users:
            self._pending[tg_id] = PendingRequest(
                tg_id      = tg_id,
                username   = username or "",
                first_name = first_name or "",
            )
            logger.info(f"📋 Новая заявка: tg_id={tg_id} @{username}")

    def get_pending(self) -> Dict[int, PendingRequest]:
        return dict(self._pending)

    def dismiss_pending(self, tg_id: int):
        """Удалить заявку (отклонить или уже добавили в .env)."""
        self._pending.pop(tg_id, None)

    def pending_count(self) -> int:
        return len(self._pending)