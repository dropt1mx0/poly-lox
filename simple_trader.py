#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
simple_trader.py — POLY-LOX

ИСПРАВЛЕНИЯ:
  ✅ RPC: polygon.drpc.org убран из первичного списка — нестабилен (400 Bad Request)
          Добавлен в конец как последний резерв
  ✅ RPC: fallback список расширен надёжными публичными RPC
  ✅ RPC: _reconnect_rpc() пробует ВЕСЬ fallback список, не только primary
  ✅ _get_clob_client() кэширует клиент — не пересоздаёт (сброс Tor-патча)
  ✅ _ensure_tor() перед каждым CLOB запросом
  ✅ _gamma_get() через self.session (Tor), не requests напрямую
  ✅ _make_session() с graceful fallback если PySocks не установлен
  ✅ DEBUG: get_usdc_balance логирует funder_address и raw значение
"""

import logging
import time
import requests
import json
from typing import Optional
from web3 import Web3
from eth_account import Account
from hexbytes import HexBytes

logger = logging.getLogger(__name__)

USDC_ADDRESS     = Web3.to_checksum_address("0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174")
NEG_RISK_ADAPTER = Web3.to_checksum_address("0xd91E80cF2E7be2e162c6513ceD06f1dD0dA35296")
CTF_EXCHANGE     = Web3.to_checksum_address("0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E")

ERC20_ABI = [
    {"inputs": [{"name": "_owner", "type": "address"}], "name": "balanceOf",
     "outputs": [{"name": "", "type": "uint256"}], "stateMutability": "view", "type": "function"},
    {"inputs": [{"name": "_spender", "type": "address"}, {"name": "_value", "type": "uint256"}],
     "name": "approve", "outputs": [{"name": "", "type": "bool"}],
     "stateMutability": "nonpayable", "type": "function"},
    {"inputs": [{"name": "_owner", "type": "address"}, {"name": "_spender", "type": "address"}],
     "name": "allowance", "outputs": [{"name": "", "type": "uint256"}],
     "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "decimals", "outputs": [{"name": "", "type": "uint8"}],
     "stateMutability": "view", "type": "function"},
]

RPC_RETRIES     = 3
RPC_RETRY_DELAY = 2

RPC_FALLBACK_LIST = [
    "https://polygon.llamarpc.com",
    "https://rpc.ankr.com/polygon",
    "https://polygon-rpc.com",
    "https://1rpc.io/matic",
    "https://polygon.meowrpc.com",
    "https://polygon-bor-rpc.publicnode.com",
    "https://endpoints.omniatech.io/v1/matic/mainnet/public",
    # drpc.org — нестабилен, используем только как крайний резерв
    "https://polygon.drpc.org",
]


def _make_session(tor_proxy: str = None) -> requests.Session:
    session = requests.Session()
    if not tor_proxy:
        return session
    try:
        import socks  # noqa
        session.proxies = {"http": tor_proxy, "https": tor_proxy}
        logger.info(f"Tor прокси активен: {tor_proxy}")
    except ImportError:
        logger.warning(
            "PySocks не установлен — Tor прокси отключён!\n"
            "    pip install requests[socks]"
        )
    return session


class SimpleTrader:

    def __init__(
        self,
        private_key: str,
        rpc_url: str,
        funder_address: str,
        clob_api_url: str = "https://clob.polymarket.com",
        api_key: str = None,
        api_secret: str = None,
        api_passphrase: str = None,
        tor_proxy: str = None,
    ):
        print("\n" + "=" * 60)
        print("  ИНИЦИАЛИЗАЦИЯ SIMPLE TRADER")
        print("=" * 60)

        self.clob_api_url       = clob_api_url.rstrip("/")
        self.api_key            = api_key
        self.api_secret         = api_secret
        self.api_passphrase     = api_passphrase
        self.tor_proxy          = tor_proxy
        self.rpc_url            = rpc_url
        self._clob_client_cache = None

        self.session = _make_session(tor_proxy)

        self.w3 = self._connect_rpc(rpc_url)
        if self.w3 is None:
            raise ConnectionError("Нет подключения ни к одному Polygon RPC")
        print(f"Polygon connected. Chain ID: {self.w3.eth.chain_id}")
        print(f"Активный RPC: {self.rpc_url}")

        if not private_key.startswith("0x"):
            private_key = "0x" + private_key

        self.private_key    = private_key
        self.eoa_account    = Account.from_key(private_key)
        self.eoa_address    = self.eoa_account.address
        self.funder_address = Web3.to_checksum_address(funder_address)

        print(f"EOA:   {self.eoa_address}")
        print(f"PROXY: {self.funder_address}")

        # DEBUG: предупреждаем если EOA == PROXY
        if self.eoa_address.lower() == self.funder_address.lower():
            logger.warning(
                f"ВНИМАНИЕ: EOA и PROXY совпадают: {self.eoa_address}. "
                "Это допустимо, но убедись что это намеренно."
            )

        self.usdc = self.w3.eth.contract(address=USDC_ADDRESS, abi=ERC20_ABI)

        try:
            r = self.session.get(f"{self.clob_api_url}/ok", timeout=15)
            print(f"CLOB API: {r.text.strip()}")
        except Exception as e:
            print(f"CLOB API недоступен: {e}")

        try:
            r = self.session.get(
                "https://gamma-api.polymarket.com/markets?limit=1", timeout=15
            )
            print(f"Gamma API: {'OK' if r.status_code == 200 else f'HTTP {r.status_code}'}")
        except Exception as e:
            print(f"Gamma API: {e}")

        print("=" * 60 + "\n")

    # ── Tor ───────────────────────────────────────────────────────────────────

    def _ensure_tor(self):
        if not self.tor_proxy:
            return
        try:
            import py_clob_client.http_helpers.helpers as clob_helpers
            from httpx_compat import make_httpx_client

            current = getattr(clob_helpers, '_http_client', None)
            if current is None or getattr(current, 'is_closed', False):
                logger.info("Пересоздаю httpx клиент для CLOB (Tor)")
                clob_helpers._http_client = make_httpx_client(
                    self.tor_proxy, timeout=30.0, verify=True, http2=False
                )
        except Exception as e:
            logger.warning(f"_ensure_tor: {e}")

    # ── RPC ───────────────────────────────────────────────────────────────────

    def _connect_rpc(self, primary_url: str) -> Optional[Web3]:
        if "drpc.org" not in primary_url:
            try:
                w3 = Web3(Web3.HTTPProvider(primary_url, request_kwargs={"timeout": 15}))
                if w3.is_connected():
                    self.rpc_url = primary_url
                    return w3
            except Exception as e:
                logger.debug(f"Primary RPC {primary_url}: {str(e)[:60]}")

        for url in RPC_FALLBACK_LIST:
            if url == primary_url:
                continue
            try:
                w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 15}))
                if w3.is_connected():
                    if url != primary_url:
                        logger.warning(f"Primary RPC недоступен, используем: {url}")
                    self.rpc_url = url
                    return w3
            except Exception as e:
                logger.debug(f"RPC {url}: {str(e)[:60]}")

        if "drpc.org" in primary_url:
            try:
                w3 = Web3(Web3.HTTPProvider(primary_url, request_kwargs={"timeout": 20}))
                if w3.is_connected():
                    self.rpc_url = primary_url
                    return w3
            except Exception as e:
                logger.debug(f"drpc fallback: {str(e)[:60]}")

        return None

    def _reconnect_rpc(self):
        try:
            for url in RPC_FALLBACK_LIST:
                if "drpc.org" in url:
                    continue
                try:
                    w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 15}))
                    if w3.is_connected():
                        self.w3      = w3
                        self.rpc_url = url
                        self.usdc    = self.w3.eth.contract(address=USDC_ADDRESS, abi=ERC20_ABI)
                        logger.info(f"RPC переподключён: {url}")
                        return True
                except Exception:
                    continue
        except Exception as e:
            logger.error(f"RPC reconnect: {e}")
        return False

    def _rpc_call(self, fn, default=None):
        for attempt in range(1, RPC_RETRIES + 1):
            try:
                return fn()
            except Exception as e:
                err = str(e)
                is_conn = any(kw in err for kw in (
                    "Connection aborted", "RemoteDisconnected",
                    "ConnectionError", "timeout", "400", "Bad Request",
                ))
                if is_conn and attempt < RPC_RETRIES:
                    logger.warning(f"RPC обрыв (попытка {attempt}/{RPC_RETRIES}): {err[:80]}")
                    time.sleep(RPC_RETRY_DELAY)
                    self._reconnect_rpc()
                else:
                    logger.error(f"RPC ошибка: {e}")
                    return default
        return default

    # ── Балансы ───────────────────────────────────────────────────────────────

    def get_usdc_balance(self) -> float:
        logger.info(f"get_usdc_balance: funder_address={self.funder_address}")
        raw = self._rpc_call(
            lambda: self.usdc.functions.balanceOf(self.funder_address).call()
        )
        if raw is None:
            logger.error("get_usdc_balance: RPC вернул None")
            return -1.0
        balance = raw / 10**6
        logger.info(
            f"USDC баланс: funder={self.funder_address[:10]} "
            f"raw={raw} balance=${balance:.2f}"
        )
        return balance

    def get_matic_balance(self) -> float:
        raw = self._rpc_call(lambda: self.w3.eth.get_balance(self.eoa_address))
        if raw is None:
            return -1.0
        balance = raw / 10**18
        logger.info(f"MATIC баланс: eoa={self.eoa_address[:10]} balance={balance:.4f}")
        return balance

    def check_gas(self, min_matic: float = 0.05) -> bool:
        balance = self.get_matic_balance()
        if balance < 0:
            logger.warning("Не удалось проверить MATIC — пропускаю")
            return True
        if balance < min_matic:
            logger.warning(f"Мало MATIC: {balance:.4f} < {min_matic}")
            return False
        return True

    # ── Allowance / Approve ───────────────────────────────────────────────────

    def check_allowance(self, spender: str = NEG_RISK_ADAPTER) -> int:
        try:
            val = self.usdc.functions.allowance(self.funder_address, spender).call()
            logger.info(
                f"Allowance: funder={self.funder_address[:10]} "
                f"spender={spender[:10]} raw={val} usd=${val / 10**6:.2f}"
            )
            return val
        except Exception as e:
            logger.error(f"check_allowance: {e}")
            return 0

    def approve_usdc(
        self, spender: str = NEG_RISK_ADAPTER, amount: Optional[int] = None
    ) -> Optional[HexBytes]:
        try:
            if amount is None:
                amount = 2**256 - 1
            current = self.usdc.functions.allowance(self.funder_address, spender).call()
            if current >= amount:
                logger.info("Allowance уже достаточен")
                return HexBytes(b'\x00' * 32)
            if not self.check_gas():
                return None

            nonce     = self.w3.eth.get_transaction_count(self.eoa_address, "pending")
            gas_price = self._get_gas_price()
            tx = self.usdc.functions.approve(
                Web3.to_checksum_address(spender), amount
            ).build_transaction({
                "from": self.eoa_address, "gas": 100_000,
                "gasPrice": gas_price, "nonce": nonce, "chainId": 137,
            })
            signed  = self.eoa_account.sign_transaction(tx)
            raw     = getattr(signed, "raw_transaction", None) or signed.rawTransaction
            tx_hash = self.w3.eth.send_raw_transaction(raw)
            receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=90)
            if receipt["status"] == 1:
                logger.info(f"Approve OK: {tx_hash.hex()}")
                return tx_hash
            logger.error("Approve revert")
            return None
        except Exception as e:
            logger.error(f"approve_usdc: {e}", exc_info=True)
            return None

    def approve_neg_risk(self) -> Optional[HexBytes]:
        return self.approve_usdc(NEG_RISK_ADAPTER)

    # ── CLOB ──────────────────────────────────────────────────────────────────

    def _get_clob_client(self):
        self._ensure_tor()
        if self._clob_client_cache is not None:
            return self._clob_client_cache
        try:
            from py_clob_client.client import ClobClient
            from py_clob_client.clob_types import ApiCreds

            if not all([self.api_key, self.api_secret, self.api_passphrase]):
                logger.error("POLY_API_KEY/SECRET/PASSPHRASE не заданы")
                return None

            creds = ApiCreds(
                api_key=self.api_key,
                api_secret=self.api_secret,
                api_passphrase=self.api_passphrase,
            )
            client = ClobClient(
                host=self.clob_api_url,
                key=self.private_key,
                chain_id=137,
                creds=creds,
                funder=self.funder_address,
                signature_type=2,
            )
            self._clob_client_cache = client
            logger.info(f"ClobClient создан: funder={self.funder_address[:10]}")
            return client
        except Exception as e:
            logger.error(f"_get_clob_client: {e}", exc_info=True)
            return None

    def invalidate_clob_client(self):
        self._clob_client_cache = None

    # ── Market data ───────────────────────────────────────────────────────────

    def _gamma_get(self, path: str) -> Optional[dict]:
        try:
            r = self.session.get(
                f"https://gamma-api.polymarket.com{path}", timeout=30
            )
            r.raise_for_status()
            return r.json()
        except Exception as e:
            err = str(e)
            if "Connection refused" in err:
                logger.error(f"Gamma {path}: Connection refused — проверь Tor")
            elif "SOCKS" in err:
                logger.error(f"Gamma {path}: SOCKS — pip install requests[socks]")
            else:
                logger.error(f"Gamma {path}: {e}")
            return None

    def get_market_info(self, event_id: str, asset: str = "btc") -> Optional[dict]:
        try:
            slug = f"{asset}-updown-15m-{event_id}"
            logger.info(f"Ищем маркет: {slug}")

            data = self._gamma_get(f"/events?slug={slug}")
            if not data or not isinstance(data, list) or not data:
                return None

            event   = data[0]
            markets = event.get("markets", [])
            if not markets:
                return None

            market    = markets[0]
            closed    = market.get("closed", False)
            accepting = market.get("acceptingOrders") or market.get("accepting_orders")

            if closed:
                logger.warning(f"Маркет закрыт: {slug}")
                return None

            clob_ids  = market.get("clobTokenIds", "[]")
            token_ids = json.loads(clob_ids) if isinstance(clob_ids, str) else clob_ids

            if len(token_ids) < 2 or not token_ids[0]:
                logger.error(f"Нет token_ids: {token_ids}")
                return None

            tick_size = float(market.get("orderPriceMinTickSize") or 0.01)

            outcome_prices_raw = market.get("outcomePrices", '["0.5","0.5"]')
            outcome_prices = (
                json.loads(outcome_prices_raw)
                if isinstance(outcome_prices_raw, str)
                else outcome_prices_raw
            )

            condition_id = market.get("conditionId") or market.get("condition_id", "")

            info = {
                "condition_id":   condition_id,
                "yes_token_id":   str(token_ids[0]),
                "no_token_id":    str(token_ids[1]),
                "tick_size":      tick_size,
                "accepting":      accepting,
                "outcome_prices": outcome_prices,
            }
            logger.info(
                f"Маркет: cid={condition_id[:10]} "
                f"UP={outcome_prices[0]} DOWN={outcome_prices[1]} accepting={accepting}"
            )
            return info
        except Exception as e:
            logger.error(f"get_market_info: {e}", exc_info=True)
            return None

    def _get_gas_price(self) -> int:
        try:
            return int(self.w3.eth.gas_price * 1.1)
        except Exception:
            return Web3.to_wei(100, "gwei")