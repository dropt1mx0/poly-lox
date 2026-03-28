#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
httpx_compat.py — POLY-LOX

Создаёт httpx.Client с Tor SOCKS5 прокси.
Совместим с httpx >= 0.24 включая >= 0.28 (убрали proxies=, добавили mounts=).
"""

import logging

logger = logging.getLogger(__name__)


def _httpx_version() -> tuple:
    try:
        import httpx
        parts = httpx.__version__.split(".")
        return int(parts[0]), int(parts[1])
    except Exception:
        return (0, 0)


def make_httpx_client(
    tor_proxy: str = None,
    timeout: float = 30.0,
    verify: bool = True,
    http2: bool = False,
):
    """
    Создаёт httpx.Client.
    httpx >= 0.28 → mounts=
    httpx < 0.28  → proxies=
    """
    import httpx

    common = dict(timeout=timeout, verify=verify, http2=http2)

    if not tor_proxy:
        return httpx.Client(**common)

    major, minor = _httpx_version()

    if (major, minor) >= (0, 28):
        try:
            transport = httpx.HTTPTransport(proxy=tor_proxy)
            client = httpx.Client(
                mounts={"http://": transport, "https://": transport},
                **common,
            )
            logger.info(f"✅ httpx клиент (mounts=, v{major}.{minor}): {tor_proxy}")
            return client
        except Exception as e:
            logger.warning(f"⚠️  mounts= не сработал: {e}, пробую proxy=")
            client = httpx.Client(proxy=tor_proxy, **common)
            logger.info(f"✅ httpx клиент (proxy=): {tor_proxy}")
            return client
    else:
        try:
            client = httpx.Client(proxies=tor_proxy, **common)
            logger.info(f"✅ httpx клиент (proxies=, v{major}.{minor}): {tor_proxy}")
            return client
        except TypeError:
            transport = httpx.HTTPTransport(proxy=tor_proxy)
            client = httpx.Client(
                mounts={"http://": transport, "https://": transport},
                **common,
            )
            logger.info(f"✅ httpx клиент (mounts= fallback): {tor_proxy}")
            return client