#!/usr/bin/env python3
"""
core/net.py — outbound HTTPS with a CA bundle that actually works here.

This machine's default OpenSSL trust file rejects every Let's Encrypt chain
(`certificate has expired`), which made urllib calls to our API fail even though
browsers and curl accepted them. Route every outbound HTTPS request through
`net.urlopen` so verification is real and succeeds.
"""

from __future__ import annotations

import ssl
import urllib.request

_SSL_CONTEXT: ssl.SSLContext | None = None


def ssl_context() -> ssl.SSLContext:
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        try:
            import certifi
            _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
        except Exception:  # pragma: no cover - certifi is optional
            _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


def urlopen(req, timeout: float = 10):
    """urllib.request.urlopen with certificate verification that verifies."""
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())
