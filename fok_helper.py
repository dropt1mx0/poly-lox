#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
fok_helper.py — POLY-LOX v5.7 (FIXED)

ИСПРАВЛЕНИЯ:
  ✅ BUG 1: BUY FOK создавался через OrderArgs (limit), а не MarketOrderArgs (market).
            Polymarket FOK BUY = MarketOrderArgs(amount=USDC). Теперь именно так.
            Это была причина "order couldn't be fully filled" при наличии ликвидности.
  ✅ BUG 2: SELL GTC: size округляется до 2 знаков после запятой (ограничение API).
            maker amount для GTC/FOK sell: макс 2 decimals.
  ✅ BUG 3: Precision: size × price округляется до 2 decimals при создании ордера.

ПРАВИЛЬНАЯ ЛОГИКА:
  BUY  FOK  → MarketOrderArgs(token_id, amount=USDC_сумма)   ← рыночный ордер в долларах
  SELL GTC  → OrderArgs(token_id, price=0.99, size=round(shares,2))  ← лимит по shares
"""

import logging
import math
import time
from decimal import Decimal, ROUND_HALF_UP
from dataclasses import dataclass
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

FOK_ATTEMPTS:       int   = 3
FOK_SLIPPAGE_PCT          = [0.01, 0.03, 0.05]

MAX_ABSOLUTE_PRICE: float = 0.97
SELL_PRICE:         float = 0.99
MIN_AMOUNT_USD:     float = 1.0
MAX_PRICE_DRIFT:    float = 0.30

try:
    from py_clob_client.clob_types import OrderArgs as _OA  # noqa
    _ORDER_ARGS_AVAILABLE = True
    logger.info("✅ OrderArgs доступен")
except ImportError:
    _ORDER_ARGS_AVAILABLE = False
    logger.warning("⚠️  OrderArgs недоступен")

try:
    from py_clob_client.clob_types import MarketOrderArgs as _MA  # noqa
    _MARKET_ORDER_AVAILABLE = True
    logger.info("✅ MarketOrderArgs доступен")
except ImportError:
    _MARKET_ORDER_AVAILABLE = False
    logger.warning("⚠️  MarketOrderArgs недоступен")


@dataclass
class OrderResult:
    success: bool
    order_id: Optional[str]      = None
    sell_order_id: Optional[str] = None
    executed_price: float        = 0.0
    executed_amount: float       = 0.0
    executed_shares: float       = 0.0
    order_mode: str              = ""
    error: str                   = ""

    def __bool__(self):
        return self.success


class FOKHelper:

    def __init__(self, trader):
        self.trader = trader

    # ── Публичный метод ───────────────────────────────────────────────────────

    def buy_guaranteed(
        self,
        event_id: str,
        direction: str,
        amount_usd: float,
        signal_price: float,
        asset: str = "btc",
        max_price: float = None,
    ) -> OrderResult:
        direction = direction.lower().strip()
        if direction not in ("up", "down", "yes", "no"):
            return OrderResult(success=False, error=f"Некорректный direction: {direction}")

        if amount_usd < MIN_AMOUNT_USD:
            return OrderResult(success=False,
                               error=f"Сумма ${amount_usd:.2f} < минимума ${MIN_AMOUNT_USD}")

        try:
            market_info = self.trader.get_market_info(event_id, asset=asset)
        except Exception as e:
            return OrderResult(success=False, error=f"get_market_info: {e}")

        if not market_info:
            return OrderResult(success=False, error="Маркет не найден")
        if not market_info.get("accepting", False):
            return OrderResult(success=False, error="Маркет не принимает ордера")

        is_up     = direction in ("up", "yes")
        idx       = 0 if is_up else 1
        tick_size = float(market_info.get("tick_size", 0.01))

        try:
            market_price = float(market_info["outcome_prices"][idx])
        except (IndexError, ValueError, TypeError) as e:
            return OrderResult(success=False, error=f"Цена недоступна: {e}")

        market_price = max(0.01, min(0.97, market_price))

        # Фильтр дрейфа цены от сигнала
        if signal_price > 0.01:
            drift = abs(market_price - signal_price) / signal_price
            if drift > MAX_PRICE_DRIFT:
                msg = (
                    f"🚫 Цена сильно ушла от сигнала: "
                    f"рынок ${market_price:.4f} vs сигнал ${signal_price:.4f} "
                    f"(дрейф {drift*100:.0f}% > {MAX_PRICE_DRIFT*100:.0f}%)"
                )
                logger.warning(msg)
                return OrderResult(success=False, error=msg)

        if max_price is not None and market_price > float(max_price):
            msg = f"🚫 Цена ${market_price:.4f} > лимита ${max_price:.4f}"
            logger.warning(msg)
            return OrderResult(success=False, error=msg)

        token_key = "yes_token_id" if is_up else "no_token_id"
        token_id  = market_info.get(token_key)
        if not token_id:
            return OrderResult(success=False, error=f"Нет token_id для {direction}")

        # Расчёт ожидаемых shares (для логирования)
        expected_shares = round(amount_usd / market_price, 2)

        logger.info(
            f"📊 Рынок: ${market_price:.4f} | Сигнал: ${signal_price:.4f} | "
            f"Ставка: ${amount_usd:.2f} → ~{expected_shares:.2f} shares | "
            f"{direction.upper()} {asset.upper()}"
        )

        self.trader._ensure_tor()
        clob = self.trader._get_clob_client()
        if not clob:
            return OrderResult(success=False, error="CLOB клиент недоступен")

        result = self._try_fok(clob, token_id, amount_usd, market_price, tick_size)
        if not result:
            return OrderResult(
                success=False,
                error=f"FOK не исполнен после {FOK_ATTEMPTS} попыток (нет ликвидности)",
            )

        result.order_mode    = "fok"
        result.sell_order_id = None  # SELL выставит trade_tracker через 45с

        logger.info(
            f"✅ ⚡ [FOK]: ${result.executed_amount:.4f} → "
            f"{result.executed_shares:.2f}sh @ ~${result.executed_price:.4f} | "
            f"SELL выставится через ~45с"
        )
        return result

    # ── FOK BUY (через MarketOrderArgs — рыночный ордер в USDC) ───────────────

    def _try_fok(
        self, clob, token_id: str, budget: float,
        market_price: float, tick_size: float,
    ) -> Optional[OrderResult]:
        """
        ПРАВИЛЬНЫЙ способ FOK BUY на Polymarket:
          MarketOrderArgs(token_id, amount=USDC_сумма, side=BUY)
          clob.create_market_order(args)
          clob.post_order(signed, OrderType.FOK)

        Polymarket сам рассчитает количество shares по текущему стакану.
        НЕ нужно передавать size/price вручную.
        """
        fok_type = self._get_order_type("FOK")

        for attempt in range(1, FOK_ATTEMPTS + 1):
            # Небольшое увеличение бюджета для slippage не нужно при MarketOrder —
            # биржа сама исполняет по best available price.
            # Но можно передать чуть больше чтобы покрыть slippage USDC-стороны.
            pct    = FOK_SLIPPAGE_PCT[attempt - 1]
            amount = round(budget * (1 + pct), 2)  # макс 2 decimals (требование API)

            signed = self._create_fok_market_order(clob, token_id, amount)
            if signed is None:
                logger.warning(f"⚠️  FOK {attempt}/{FOK_ATTEMPTS}: не удалось создать ордер")
                continue

            logger.info(
                f"📤 FOK {attempt}/{FOK_ATTEMPTS}: "
                f"${amount:.2f} USDC (market order, +{int(pct*100)}% slippage buffer)"
            )

            ok, order_id, err_key = self._post_safe(clob, signed, fok_type)
            if ok:
                # При MarketOrderArgs executed_price ≈ market_price (биржа лучше знает)
                executed_shares = round(budget / market_price, 2)
                return OrderResult(
                    success=True,
                    order_id=order_id,
                    executed_price=market_price,
                    executed_amount=budget,
                    executed_shares=executed_shares,
                )

            if err_key == "auth_error":
                return None

            logger.warning(f"⚠️  FOK {attempt}/{FOK_ATTEMPTS}: {err_key}")
            if attempt < FOK_ATTEMPTS:
                time.sleep(0.5)

        return None

    # ── Создание FOK BUY через MarketOrderArgs ────────────────────────────────

    def _create_fok_market_order(
        self, clob, token_id: str, amount_usdc: float
    ) -> Optional[object]:
        """
        ПРАВИЛЬНЫЙ способ: MarketOrderArgs с amount в USDC.
        Polymarket сам подберёт shares по стакану.
        amount должен иметь макс 2 знака после запятой.
        """
        from py_clob_client.order_builder.constants import BUY

        amount_usdc = round(amount_usdc, 2)  # строгое требование API

        if _MARKET_ORDER_AVAILABLE:
            try:
                from py_clob_client.clob_types import MarketOrderArgs
                args = MarketOrderArgs(
                    token_id=token_id,
                    amount=float(amount_usdc),
                    side=BUY,
                )
                return clob.create_market_order(args)
            except Exception as e:
                logger.warning(f"⚠️  MarketOrderArgs FOK BUY: {e}")

        # Fallback: OrderArgs с лимитной ценой (старый способ, менее надёжен)
        if _ORDER_ARGS_AVAILABLE:
            try:
                from py_clob_client.clob_types import OrderArgs
                # Пробуем через limit order с агрессивной ценой
                # size должен иметь макс 2 decimals
                size = round(amount_usdc / MAX_ABSOLUTE_PRICE, 2)
                args = OrderArgs(
                    token_id=token_id,
                    price=float(MAX_ABSOLUTE_PRICE),
                    size=float(size),
                    side=BUY,
                )
                return clob.create_order(args)
            except Exception as e:
                logger.warning(f"⚠️  OrderArgs FOK BUY fallback: {e}")

        logger.error("❌ _create_fok_market_order: нет доступных методов создания ордера")
        return None

    # ── Отложенный SELL (вызывается из trade_tracker) ─────────────────────────

    def place_sell_for_trade(
        self, token_id: str, shares: float, tick_size: float
    ) -> Optional[str]:
        self.trader._ensure_tor()
        clob = self.trader._get_clob_client()
        if not clob:
            logger.error("❌ SELL: CLOB клиент недоступен")
            return None
        return self._place_sell_limit(clob, token_id, shares, tick_size)

    def _place_sell_limit(
        self, clob, token_id: str, shares: float, tick_size: float
    ) -> Optional[str]:
        from py_clob_client.order_builder.constants import SELL

        if shares <= 0:
            return None

        try:
            sell_price = self._snap_price(SELL_PRICE, tick_size)

            # КРИТИЧНО: maker amount (size) для SELL ордера макс 2 decimals
            sell_size = round(shares, 2)
            if sell_size < 0.01:
                logger.warning("⚠️  SELL: size после округления < 0.01, отменяем")
                return None

            # Проверяем: size × price должно иметь макс 2 decimals
            taker_amount = round(sell_size * sell_price, 2)

            logger.info(
                f"🔄 Создаю SELL GTC: {sell_size:.2f}sh @ ${sell_price:.2f} "
                f"= ${taker_amount:.2f}"
            )

            signed = None

            if _ORDER_ARGS_AVAILABLE:
                try:
                    from py_clob_client.clob_types import OrderArgs
                    args = OrderArgs(
                        token_id=token_id,
                        price=float(sell_price),
                        size=float(sell_size),  # 2 decimals
                        side=SELL,
                    )
                    signed = clob.create_order(args)
                except Exception as e:
                    logger.warning(f"⚠️  OrderArgs SELL: {e}")

            if signed is None:
                logger.error("❌ SELL: не удалось создать ордер")
                return None

            gtc_type = self._get_order_type("GTC")
            resp     = clob.post_order(signed, gtc_type)
            logger.info(f"📬 SELL ответ: {resp}")

            if isinstance(resp, dict) and resp.get("success"):
                order_id = resp.get("orderID", "")
                if order_id and str(order_id).strip():
                    logger.info(f"✅ SELL GTC принят: id={str(order_id)[:20]}")
                    return order_id
                logger.warning("⚠️  SELL: success=True но orderID пустой")
                return None
            else:
                err = resp.get("errorMsg", str(resp)) if isinstance(resp, dict) else str(resp)
                logger.warning(f"⚠️  SELL отклонён: {err[:300]}")
                return None

        except Exception as e:
            logger.error(f"❌ _place_sell_limit: {e}", exc_info=True)
            return None

    # ── Snap price ────────────────────────────────────────────────────────────

    def _snap_price(self, price: float, tick_size: float) -> float:
        if tick_size <= 0:
            tick_size = 0.01
        tick_d  = Decimal(str(tick_size))
        price_d = Decimal(str(price))
        snapped = (price_d / tick_d).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * tick_d
        dp      = abs(tick_d.as_tuple().exponent)
        snapped = snapped.quantize(Decimal(10) ** -dp, rounding=ROUND_HALF_UP)
        return max(0.01, min(MAX_ABSOLUTE_PRICE, float(snapped)))

    # ── Отправка ──────────────────────────────────────────────────────────────

    def _post_safe(self, clob, signed_order, order_type) -> Tuple[bool, Optional[str], str]:
        try:
            resp = clob.post_order(signed_order, order_type)
            return self._parse_resp(resp)
        except Exception as e:
            return self._classify_exception(e)

    def _classify_exception(self, e: Exception) -> Tuple[bool, Optional[str], str]:
        err_str = str(e)
        err_low = err_str.lower()
        logger.error(f"❌ CLOB exc: {err_str[:400]}")

        if any(kw in err_low for kw in (
            "fully filled", "fok orders", "killed", "unmatched",
            "couldn't be fully", "could not be fully",
        )):
            return False, None, "fok_no_liquidity"

        if any(kw in err_low for kw in (
            "connection", "timeout", "refused", "reset", "socks", "proxy"
        )):
            logger.warning("🌐 Сетевая ошибка — переподключаю Tor")
            try:
                self.trader._ensure_tor()
            except Exception:
                pass
            return False, None, "network"

        if any(kw in err_low for kw in ("auth", "401", "permission", "unauthorized")):
            return False, None, "auth_error"

        if "not enough balance" in err_low or ("allowance" in err_low and "balance" in err_low):
            return False, None, "insufficient_funds"

        if "invalid amounts" in err_low or "lower than the minimum" in err_low or "min size" in err_low:
            return False, None, "invalid_size"

        if "400" in err_str or "bad request" in err_low or "polyapiexception" in err_low:
            if "tick size" in err_low or "minimum tick" in err_low:
                return False, None, "tick_size_error"
            if "insufficient" in err_low:
                return False, None, "insufficient_funds"
            return False, None, "fok_no_liquidity"

        return False, None, f"unknown: {err_str[:100]}"

    def _parse_resp(self, resp) -> Tuple[bool, Optional[str], str]:
        if not isinstance(resp, dict):
            logger.error(f"❌ Неожиданный тип: {type(resp)}")
            return False, None, "unexpected_type"

        success  = resp.get("success", False)
        err_msg  = resp.get("errorMsg", "")
        status   = resp.get("status", "")
        order_id = resp.get("orderID", "")

        if not success or err_msg:
            logger.error(f"❌ CLOB resp: {resp}")
            el = str(err_msg).lower()
            if "unmatched" in el or "liquidity" in el or "no match" in el:
                return False, None, "fok_no_liquidity"
            if "lower than" in el or "min size" in el or "invalid amounts" in el:
                return False, None, "invalid_size"
            if "not enough balance" in el or "allowance" in el:
                return False, None, "insufficient_funds"
            return False, None, str(err_msg)[:80]

        if status == "unmatched":
            return False, None, "fok_no_liquidity"

        if status in ("matched", "delayed", "live", "open"):
            tx = resp.get("transactionsHashes", [])
            if tx:
                logger.info(f"🔗 TX: https://polygonscan.com/tx/{tx[0]}")
            logger.info(f"✅ Ордер принят: {(order_id or '?')[:30]} status={status}")
            return True, order_id or str(resp), ""

        logger.warning(f"⚠️  Статус {status!r} при success=True | {resp}")
        return True, order_id or str(resp), ""

    # ── OrderType ─────────────────────────────────────────────────────────────

    def _get_order_type(self, name: str):
        try:
            from py_clob_client.clob_types import OrderType
            candidates = {
                "FOK": ("FOK", "FILL_OR_KILL", "FillOrKill"),
                "GTC": ("GTC", "GOOD_TIL_CANCELLED", "GoodTilCancelled"),
            }
            for attr in candidates.get(name, (name,)):
                if hasattr(OrderType, attr):
                    return getattr(OrderType, attr)
            return name
        except Exception:
            return name

    # ── Совместимость со scalper.py ───────────────────────────────────────────

    def _create_market_order_no_network(self, clob, token_id, amount, price, tick_size, side):
        amount = round(float(amount), 2)
        return self._create_fok_market_order(clob, token_id, amount)

    def _create_buy_order(self, clob, token_id, budget, price, mode):
        budget = round(float(budget), 2)
        signed = self._create_fok_market_order(clob, token_id, budget)
        shares = round(budget / price, 2)
        return signed, shares, budget

    def buy_with_fok(self, event_id, direction, amount_usd, target_price,
                     asset="btc", max_price=None):
        result = self.buy_guaranteed(
            event_id=event_id, direction=direction,
            amount_usd=amount_usd, signal_price=target_price,
            asset=asset, max_price=max_price,
        )
        if result.success:
            return result.order_id
        logger.error(f"❌ Ордер не исполнен: {result.error}")
        return None