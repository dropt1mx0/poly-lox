#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
create_api_keys.py — POLY-LOX v2

ИСПРАВЛЕНИЯ:
  ✅ resp может быть объектом ApiCreds (не dict) — парсим оба варианта
  ✅ Слот 1 (400): пробуем nonce=0 и nonce=2 как fallback
"""

import os
import sys
import time
from pathlib import Path
from dotenv import load_dotenv

env_path = Path(__file__).parent / ".env"
load_dotenv(env_path)

TOR_PROXY   = os.getenv("TOR_PROXY", "socks5h://127.0.0.1:9050")
POLYGON_RPC = os.getenv("POLYGON_RPC", "https://polygon.llamarpc.com")

GREEN = "\033[0;32m"
RED   = "\033[0;31m"
YELLW = "\033[1;33m"
RESET = "\033[0m"


def _clean(val: str) -> str:
    val = val.strip()
    for sep in (' #', '\t#'):
        idx = val.find(sep)
        if idx != -1:
            val = val[:idx].strip()
    return val

def _env(key):
    v = os.getenv(key, "").strip()
    return _clean(v) if v else ""


def setup_tor():
    try:
        from httpx_compat import make_httpx_client
        client = make_httpx_client(TOR_PROXY, timeout=30.0, http2=False)
        import py_clob_client.http_helpers.helpers as clob_helpers
        clob_helpers._http_client = client
        r = client.get("https://clob.polymarket.com/ok", timeout=10)
        print(f"  {GREEN}✅ Tor → CLOB: {r.text.strip()}{RESET}")
        return True
    except Exception as e:
        print(f"  {YELLW}⚠️  Tor: {e}{RESET}")
        return False


def _parse_creds(resp):
    """
    Парсит ответ create_api_key.
    Может быть dict ИЛИ объект ApiCreds с атрибутами.
    Возвращает (key, secret, passphrase) или None.
    """
    if resp is None:
        return None

    # Объект ApiCreds
    if hasattr(resp, "api_key"):
        key        = getattr(resp, "api_key", "")
        secret     = getattr(resp, "api_secret", "")
        passphrase = getattr(resp, "api_passphrase", "")
        if key and secret and passphrase:
            return key, secret, passphrase

    # dict
    if isinstance(resp, dict):
        key        = resp.get("key") or resp.get("apiKey") or resp.get("api_key", "")
        secret     = resp.get("secret") or resp.get("apiSecret") or resp.get("api_secret", "")
        passphrase = resp.get("passphrase") or resp.get("apiPassphrase") or resp.get("api_passphrase", "")
        if key and secret and passphrase:
            return key, secret, passphrase

    print(f"  {YELLW}⚠️  Неизвестный формат ответа: {type(resp).__name__} | {resp}{RESET}")
    return None


def _make_client(private_key, funder_cs, sig_type=2):
    from py_clob_client.client import ClobClient
    return ClobClient(
        host           = "https://clob.polymarket.com",
        key            = private_key,
        chain_id       = 137,
        funder         = funder_cs,
        signature_type = sig_type,
    )


def create_keys_for_slot(slot_n):
    pfx         = f"USER_{slot_n}_"
    private_key = _env(f"{pfx}PRIVATE_KEY")
    funder_addr = _env(f"{pfx}FUNDER_ADDR")

    if not private_key or not funder_addr:
        print(f"  {RED}❌ Слот {slot_n}: PRIVATE_KEY или FUNDER_ADDR не заполнены{RESET}")
        return None

    if not private_key.startswith("0x"):
        private_key = "0x" + private_key

    print(f"\n{'─'*60}")
    print(f"  Слот {slot_n} | FUNDER: {funder_addr[:18]}…")
    print(f"{'─'*60}")

    from web3 import Web3
    funder_cs = Web3.to_checksum_address(funder_addr)

    # Все комбинации signature_type × nonce
    attempts = [
        (2, 1, "Safe, nonce=1"),
        (2, 0, "Safe, nonce=0"),
        (2, 2, "Safe, nonce=2"),
        (0, 0, "EOA,  nonce=0"),
        (0, 1, "EOA,  nonce=1"),
    ]

    for sig_type, nonce, label in attempts:
        print(f"  🔄 Пробую {label}…")
        try:
            client = _make_client(private_key, funder_cs, sig_type)
            resp   = client.create_api_key(nonce=nonce)
            print(f"     Ответ тип: {type(resp).__name__}")

            creds = _parse_creds(resp)
            if creds:
                key, secret, passphrase = creds
                print(f"  {GREEN}✅ Ключи получены ({label}):{RESET}")
                print(f"     KEY:  {key}")
                print(f"     SEC:  {secret[:20]}…")
                print(f"     PASS: {passphrase[:20]}…")
                if sig_type == 0:
                    print(f"  {YELLW}  ℹ️  EOA режим — PROXY работает как обычный кошелёк{RESET}")
                return {
                    "slot":           slot_n,
                    "key":            key,
                    "secret":         secret,
                    "passphrase":     passphrase,
                    "signature_type": sig_type,
                }

        except Exception as e:
            err_s = str(e)
            print(f"     {YELLW}⚠️  {err_s[:150]}{RESET}")
            if "401" in err_s:
                print(f"  {RED}❌ 401 — аккаунт не зарегистрирован на Polymarket{RESET}")
                print(f"     Зайди на polymarket.com с кошельком {funder_addr[:18]}…")
                return None

        time.sleep(0.5)

    print(f"  {RED}❌ Все попытки исчерпаны для слота {slot_n}{RESET}")
    return None


def verify_keys(slot_n, key, secret, passphrase, private_key, funder_addr, sig_type=2):
    try:
        from py_clob_client.client import ClobClient
        from py_clob_client.clob_types import ApiCreds
        from web3 import Web3

        if not private_key.startswith("0x"):
            private_key = "0x" + private_key

        creds  = ApiCreds(api_key=key, api_secret=secret, api_passphrase=passphrase)
        client = ClobClient(
            host           = "https://clob.polymarket.com",
            key            = private_key,
            chain_id       = 137,
            creds          = creds,
            funder         = Web3.to_checksum_address(funder_addr),
            signature_type = sig_type,
        )
        orders = client.get_orders()
        count  = len(orders) if isinstance(orders, list) else "?"
        print(f"  {GREEN}✅ Верификация OK — открытых ордеров: {count}{RESET}")
        return True
    except Exception as e:
        print(f"  {RED}❌ Верификация: {e}{RESET}")
        return False


def update_env(results):
    import re
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            content = f.read()

        for r in results:
            n = r["slot"]

            def replace_key(text, env_key, new_val):
                pattern = rf'^({re.escape(env_key)}\s*=\s*).*$'
                result  = re.sub(pattern, rf'\g<1>{new_val}', text, flags=re.MULTILINE)
                if result == text:
                    print(f"  {YELLW}⚠️  {env_key} не найден в .env — добавь вручную{RESET}")
                return result

            content = replace_key(content, f"USER_{n}_POLY_KEY",    r["key"])
            content = replace_key(content, f"USER_{n}_POLY_SECRET", r["secret"])
            content = replace_key(content, f"USER_{n}_POLY_PASS",   r["passphrase"])

        # Резервная копия
        with open(env_path.with_suffix(".env.bak"), "w", encoding="utf-8") as f:
            with open(env_path, "r", encoding="utf-8") as orig:
                f.write(orig.read())

        with open(env_path, "w", encoding="utf-8") as f:
            f.write(content)

        print(f"  {GREEN}✅ .env обновлён{RESET} (резервная копия: .env.bak)")

    except Exception as e:
        print(f"  {RED}❌ Не удалось обновить .env: {e}{RESET}")
        print(f"  Обнови вручную:")
        for r in results:
            n = r["slot"]
            print(f"  USER_{n}_POLY_KEY={r['key']}")
            print(f"  USER_{n}_POLY_SECRET={r['secret']}")
            print(f"  USER_{n}_POLY_PASS={r['passphrase']}")


def main():
    print("\n" + "=" * 60)
    print("  POLY-LOX — СОЗДАНИЕ API КЛЮЧЕЙ v2")
    print("=" * 60)

    args = sys.argv[1:]
    if not args:
        print("Использование:")
        print("  python create_api_keys.py 1        # слот 1")
        print("  python create_api_keys.py 1 2      # слоты 1 и 2")
        print("  python create_api_keys.py --all    # все слоты")
        sys.exit(0)

    slots        = list(range(1, 11)) if "--all" in args else [int(a) for a in args if a.isdigit()]
    active_slots = [n for n in slots if _env(f"USER_{n}_TG_ID")]

    if not active_slots:
        print(f"  {RED}❌ Нет заполненных слотов{RESET}")
        sys.exit(1)

    print(f"\nСлоты: {active_slots}")
    print(f"\n{'─'*60}")
    print("🌐 Tor…")
    setup_tor()

    results = []
    for n in active_slots:
        result = create_keys_for_slot(n)
        if result:
            pfx = f"USER_{n}_"
            print(f"\n  🔍 Верифицирую слот {n}…")
            if verify_keys(
                n,
                result["key"], result["secret"], result["passphrase"],
                _env(f"{pfx}PRIVATE_KEY"), _env(f"{pfx}FUNDER_ADDR"),
                result.get("signature_type", 2),
            ):
                results.append(result)
            else:
                print(f"  {RED}❌ Слот {n}: верификация провалена — .env не обновляем{RESET}")
        time.sleep(1)

    if results:
        print(f"\n{'─'*60}")
        print(f"💾 Обновляю .env — слоты: {[r['slot'] for r in results]}")
        update_env(results)
        print(f"\n{'='*60}")
        print(f"{GREEN}✅ Готово! Запусти:{RESET}")
        print(f"   ./start.sh restart && python diagnose.py")
    else:
        print(f"\n{'='*60}")
        print(f"{RED}❌ Ни один слот не обновлён{RESET}")
        print(f"\nДля слота 1 (400 Could not create api key):")
        print(f"  Аккаунт 0x1B0848… скорее всего не активирован на Polymarket.")
        print(f"  1. Зайди на polymarket.com")
        print(f"  2. Подключи кошелёк 0x1B0848… через MetaMask")
        print(f"  3. Settings → API Keys → создай ключи вручную в браузере")
        print(f"  4. Скопируй KEY/SECRET/PASS в .env")

    print("=" * 60 + "\n")


if __name__ == "__main__":
    main()